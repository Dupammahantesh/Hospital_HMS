from flask import Blueprint, render_template, request, session, redirect, jsonify, make_response
from sqlalchemy import func, case, distinct, and_, or_
from database import get_db
from models import (AuditLog, Appointment, Patient, Doctor, Department,
                    Bill, Payment, MedicalRecord, User, RoomRecord, BedRecord,
                    Room, Bed, SurgeryRecord, StaffShift, Nurse, Helper, Ward)
from config import PAGINATION
import datetime, math, csv, io

auditor_bp = Blueprint("auditor", __name__)

def _guard():
    if session.get("role") not in ("Auditor", "Admin"):
        return redirect("/login")
    return None

@auditor_bp.route("/auditor/dashboard")
def dashboard():
    g = _guard(); return g if g else render_template("auditor/dashboard.html")

@auditor_bp.route("/auditor/reports")
def reports():
    g = _guard(); return g if g else render_template("auditor/view_reports.html")

@auditor_bp.route("/auditor/billing-reports")
def billing_reports():
    g = _guard(); return g if g else render_template("auditor/billing_reports.html")

@auditor_bp.route("/auditor/export")
def export():
    g = _guard(); return g if g else render_template("auditor/export_reports.html")

@auditor_bp.route("/auditor/audit-logs")
def audit_logs():
    g = _guard(); return g if g else render_template("auditor/audit_logs.html")


# ─── DASHBOARD SUMMARY ────────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/dashboard")
def api_dashboard():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()
    month_start = today.replace(day=1)

    total_patients = db.query(func.count(Patient.patient_Id)).scalar() or 0
    total_doctors  = db.query(func.count(Doctor.doct_Id)).scalar() or 0
    total_depts    = db.query(func.count(Department.dept_Id)).scalar() or 0
    total_bills    = db.query(func.count(Bill.bill_id)).scalar() or 0
    pending_bills  = db.query(func.count(Bill.bill_id)).filter(Bill.status.in_(["Pending","Partial"])).scalar() or 0
    total_revenue  = db.query(func.coalesce(func.sum(Payment.amount), 0)).filter(Payment.payment_status == "Completed").scalar() or 0
    revenue_month  = db.query(func.coalesce(func.sum(Bill.amount_paid), 0)).filter(Bill.created_at >= month_start).scalar() or 0
    appts_today    = db.query(func.count(Appointment.appointment_Id)).filter(Appointment.appointment_Date == today).scalar() or 0

    recent_logs = db.query(AuditLog).order_by(AuditLog.timestamp.desc()).limit(10).all()

    thirty_ago = today - datetime.timedelta(days=29)
    trend = db.query(func.date(Payment.paid_at), func.sum(Payment.amount)).filter(
        Payment.paid_at >= thirty_ago, Payment.payment_status == "Completed"
    ).group_by(func.date(Payment.paid_at)).all()
    trend_map = {str(t[0]): float(t[1] or 0) for t in trend}
    trend_labels, trend_data = [], []
    for i in range(30):
        d = thirty_ago + datetime.timedelta(days=i)
        trend_labels.append(d.strftime("%d %b"))
        trend_data.append(trend_map.get(str(d), 0))

    week_ago = today - datetime.timedelta(days=6)
    audit_trend = db.query(func.date(AuditLog.timestamp), func.count(AuditLog.id)).filter(
        AuditLog.timestamp >= week_ago
    ).group_by(func.date(AuditLog.timestamp)).all()
    audit_map = {str(a[0]): int(a[1] or 0) for a in audit_trend}
    audit_labels, audit_counts = [], []
    for i in range(7):
        d = week_ago + datetime.timedelta(days=i)
        audit_labels.append(d.strftime("%d %b"))
        audit_counts.append(audit_map.get(str(d), 0))

    dept_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
        .outerjoin(Doctor, Doctor.dept_Id == Department.dept_Id)\
        .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
        .filter(Appointment.appointment_Date >= month_start)\
        .group_by(Department.dept_Name).all()

    pay_method_rows = db.query(Payment.payment_method, func.count(Payment.payment_id))\
        .filter(Payment.payment_status == "Completed")\
        .group_by(Payment.payment_method).all()

    return jsonify({
        "total_patients": total_patients, "total_doctors": total_doctors,
        "total_depts": total_depts, "total_bills": total_bills,
        "pending_bills": pending_bills, "total_revenue": float(total_revenue),
        "revenue_month": float(revenue_month), "appts_today": appts_today,
        "trend_labels": trend_labels, "trend_data": trend_data,
        "audit_labels": audit_labels, "audit_counts": audit_counts,
        "dept_labels": [r[0] for r in dept_rows],
        "dept_counts": [int(r[1]) for r in dept_rows],
        "pay_method_labels": [r[0] or "Unknown" for r in pay_method_rows],
        "pay_method_counts": [int(r[1]) for r in pay_method_rows],
        "recent_logs": [{
            "timestamp": l.timestamp.strftime("%d %b %Y %H:%M") if l.timestamp else "",
            "user_name": l.user_name or "—", "role": l.role or "—",
            "action": l.action or "—", "entity": l.entity or "—", "detail": l.detail or "—",
        } for l in recent_logs]
    })


@auditor_bp.route("/api/auditor/bills")
def api_bills():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    page     = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 15))
    status_f = request.args.get("status", "").strip()
    patient_f= request.args.get("patient", "").strip().lower()
    date_from= request.args.get("date_from", "")
    date_to  = request.args.get("date_to", "")

    q = db.query(Bill, Patient, User)\
          .outerjoin(Patient, Patient.patient_Id == Bill.patient_Id)\
          .outerjoin(User, User.User_ID == Bill.created_by)
    if status_f:  q = q.filter(Bill.status == status_f)
    if patient_f: q = q.filter(func.lower(Patient.FName + " " + Patient.LName).contains(patient_f))
    if date_from: q = q.filter(Bill.created_at >= date_from)
    if date_to:   q = q.filter(Bill.created_at <= date_to + "T23:59:59")

    total = q.count()
    rows  = q.order_by(Bill.created_at.desc()).offset((page-1)*per_page).limit(per_page).all()
    items = []
    for bill, patient, creator in rows:
        flags = []
        if not bill.appointment_Id: flags.append("No appt ID")
        if bill.status == "Paid" and (bill.balance or 0) > 0: flags.append("Paid w/ balance")
        ta = bill.total_amount or 0; pa = bill.amount_paid or 0; ba = bill.balance or 0
        if abs(ta - pa - ba) > 1: flags.append("Amt mismatch")
        items.append({
            "bill_id": f"BL-{str(bill.bill_id).zfill(4)}",
            "patient": f"{patient.FName} {patient.LName}" if patient else "—",
            "appt_id": f"AP-{str(bill.appointment_Id).zfill(4)}" if bill.appointment_Id else None,
            "total": float(ta), "paid": float(pa), "balance": float(ba),
            "status": bill.status or "—",
            "created_by": creator.Name if creator else "System",
            "created_at": bill.created_at.strftime("%d %b %Y") if hasattr(bill.created_at, "strftime") else str(bill.created_at) if bill.created_at else "—",
            "flags": flags,
        })
    return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})


@auditor_bp.route("/api/auditor/payments")
def api_payments():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    page     = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 15))
    method_f = request.args.get("method", "").strip()
    status_f = request.args.get("status", "").strip()
    date_from= request.args.get("date_from", "")
    date_to  = request.args.get("date_to", "")

    q = db.query(Payment)
    if method_f:  q = q.filter(Payment.payment_method == method_f)
    if status_f:  q = q.filter(Payment.payment_status == status_f)
    if date_from: q = q.filter(Payment.paid_at >= date_from)
    if date_to:   q = q.filter(Payment.paid_at <= date_to + "T23:59:59")

    total = q.count()
    rows  = q.order_by(Payment.paid_at.desc()).offset((page-1)*per_page).limit(per_page).all()
    dup_txns = {r[0] for r in db.query(Payment.transaction_id)
        .filter(Payment.transaction_id.isnot(None))
        .group_by(Payment.transaction_id)
        .having(func.count(Payment.payment_id) > 1).all()}

    items = []
    for p in rows:
        flags = []
        if not p.bill_id: flags.append("No bill ref")
        if p.payment_status not in ("Completed", "Success", "completed"): flags.append("Not completed")
        if p.transaction_id in dup_txns: flags.append("Duplicate TXN")
        items.append({
            "pay_id": f"PY-{str(p.payment_id).zfill(4)}",
            "bill_id": f"BL-{str(p.bill_id).zfill(4)}" if p.bill_id else None,
            "amount": float(p.amount or 0), "method": p.payment_method or "—",
            "txn_id": p.transaction_id or "—", "status": p.payment_status or "—",
            "paid_at": p.paid_at.strftime("%Y-%m-%d") if p.paid_at else "—",
            "flags": flags,
        })
    return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})


@auditor_bp.route("/api/auditor/appointments/crosscheck")
def api_appt_crosscheck():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    per_page = 10
    page_a = int(request.args.get("page_a", 1))
    page_b = int(request.args.get("page_b", 1))

    billed_ids = db.query(Bill.appointment_Id).filter(Bill.appointment_Id.isnot(None)).subquery()
    base_a = db.query(Appointment, Patient, Doctor)\
        .join(Patient, Patient.patient_Id == Appointment.patient_Id)\
        .join(Doctor, Doctor.doct_Id == Appointment.doct_Id)\
        .filter(~Appointment.appointment_Id.in_(db.query(billed_ids.c.appointment_Id)))\
        .filter(Appointment.appointment_status == "Completed")\
        .order_by(Appointment.appointment_Date.desc())
    total_a = base_a.count()
    appts_no_bill = base_a.offset((page_a - 1) * per_page).limit(per_page).all()

    base_b = db.query(Bill, Patient)\
        .outerjoin(Patient, Patient.patient_Id == Bill.patient_Id)\
        .filter(Bill.appointment_Id.is_(None))\
        .order_by(Bill.created_at.desc())
    total_b = base_b.count()
    bills_no_appt = base_b.offset((page_b - 1) * per_page).limit(per_page).all()

    return jsonify({
        "appts_no_bill": [{
            "appt_id": f"AP-{str(a.appointment_Id).zfill(4)}",
            "patient": f"{p.FName} {p.LName}" if p else "—",
            "doctor": f"Dr. {d.FName} {d.LName}" if d else "—",
            "date": str(a.appointment_Date), "status": a.appointment_status,
            "amount": float(a.consultation_fee or a.payment_amount or 0),
        } for a, p, d in appts_no_bill],
        "bills_no_appt": [{
            "bill_id": f"BL-{str(b.bill_id).zfill(4)}",
            "patient": f"{p.FName} {p.LName}" if p else "—",
            "total": float(b.total_amount or 0), "status": b.status or "—",
            "created_at": b.created_at.strftime("%Y-%m-%d") if b.created_at else "—",
        } for b, p in bills_no_appt],
        "total_a": total_a, "total_pages_a": math.ceil(total_a / per_page) or 1,
        "total_b": total_b, "total_pages_b": math.ceil(total_b / per_page) or 1,
    })


@auditor_bp.route("/api/auditor/doctors")
def api_doctors():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    dept_f    = request.args.get("dept", "").strip()
    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")

    q = db.query(
        Doctor, Department,
        func.count(Appointment.appointment_Id).label("total"),
        func.count(case((Appointment.appointment_status == "Completed", 1))).label("completed"),
        func.coalesce(func.sum(case((Payment.payment_status == "Completed", Payment.amount), else_=0)), 0).label("revenue")
    ).outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
     .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
     .outerjoin(Bill, Bill.appointment_Id == Appointment.appointment_Id)\
     .outerjoin(Payment, Payment.bill_id == Bill.bill_id)
    if dept_f:    q = q.filter(Department.dept_Name == dept_f)
    if date_from: q = q.filter(Appointment.appointment_Date >= date_from)
    if date_to:   q = q.filter(Appointment.appointment_Date <= date_to)
    per_page = 10
    page = int(request.args.get("page", 1))
    base_q = q.group_by(Doctor.doct_Id, Department.dept_Id).order_by(func.count(Appointment.appointment_Id).desc())
    total = base_q.count()
    rows = base_q.offset((page - 1) * per_page).limit(per_page).all()

    return jsonify({"doctors": [{
        "name": f"Dr. {r.Doctor.FName} {r.Doctor.LName}",
        "dept": r.Department.dept_Name if r.Department else "—",
        "total": r.total, "completed": r.completed, "revenue": float(r.revenue),
        "pct": round(r.completed / r.total * 100) if r.total else 0,
        "avg": round(float(r.revenue) / r.total) if r.total else 0,
    } for r in rows], "total": total, "total_pages": math.ceil(total / per_page) or 1})


@auditor_bp.route("/api/auditor/rooms")
def api_rooms():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    results = []
    per_page = 10
    page = int(request.args.get("page", 1))
    room_rows = db.query(RoomRecord, Patient)\
        .outerjoin(Patient, Patient.patient_Id == RoomRecord.patient_Id)\
        .order_by(RoomRecord.admission_Date.desc()).all()
    for rr, pt in room_rows:
        charge = float(rr.amount or 0)
        bill = db.query(Bill).filter(Bill.patient_Id == rr.patient_Id, Bill.bill_type == "Room").order_by(Bill.created_at.desc()).first()
        bill_amt = float(bill.total_amount or 0) if bill else 0
        results.append({
            "patient": f"{pt.FName} {pt.LName}" if pt else "—", "type": "Room",
            "no": rr.room_no,
            "admission": str(rr.admission_Date) if rr.admission_Date else "—",
            "discharge": str(rr.discharge_Date) if rr.discharge_Date else "MISSING",
            "charge_amt": charge, "bill_amt": bill_amt,
            "mismatch": bill is not None and abs(charge - bill_amt) > 100,
            "missing_discharge": rr.discharge_Date is None,
        })
    bed_rows = db.query(BedRecord, Patient)\
        .outerjoin(Patient, Patient.patient_Id == BedRecord.patient_Id)\
        .order_by(BedRecord.admission_Date.desc()).all()
    for br, pt in bed_rows:
        charge = float(br.amount or 0)
        bill = db.query(Bill).filter(Bill.patient_Id == br.patient_Id, Bill.bill_type == "Bed").order_by(Bill.created_at.desc()).first()
        bill_amt = float(bill.total_amount or 0) if bill else 0
        results.append({
            "patient": f"{pt.FName} {pt.LName}" if pt else "—", "type": "Bed",
            "no": br.bed_No,
            "admission": str(br.admission_Date) if br.admission_Date else "—",
            "discharge": str(br.discharge_Date) if br.discharge_Date else "MISSING",
            "charge_amt": charge, "bill_amt": bill_amt,
            "mismatch": bill is not None and abs(charge - bill_amt) > 100,
            "missing_discharge": br.discharge_Date is None,
        })
    total_rooms = db.query(func.count(Room.room_No)).scalar() or 0
    total_beds  = db.query(func.count(Bed.bed_No)).scalar() or 0
    occupied_rooms = db.query(func.count(distinct(RoomRecord.room_no)))        .filter(RoomRecord.discharge_Date.is_(None)).scalar() or 0
    occupied_beds  = db.query(func.count(distinct(BedRecord.bed_No)))        .filter(BedRecord.discharge_Date.is_(None)).scalar() or 0
    missing_discharge_rooms = db.query(func.count(RoomRecord.admisson_ID))        .filter(RoomRecord.discharge_Date.is_(None)).scalar() or 0
    missing_discharge_beds  = db.query(func.count(BedRecord.admission_Id))        .filter(BedRecord.discharge_Date.is_(None)).scalar() or 0
    total_records = len(results)
    results_page = results[(page-1)*per_page : page*per_page]
    return jsonify({
        "rooms": results_page,
        "total": total_records, "total_pages": math.ceil(total_records / per_page) or 1,
        "total_rooms": total_rooms, "total_beds": total_beds,
        "occupied_rooms": occupied_rooms, "occupied_beds": occupied_beds,
        "room_occupancy_pct": round(occupied_rooms / total_rooms * 100) if total_rooms else 0,
        "bed_occupancy_pct": round(occupied_beds / total_beds * 100) if total_beds else 0,
        "missing_discharge_rooms": missing_discharge_rooms,
        "missing_discharge_beds": missing_discharge_beds,
    })


@auditor_bp.route("/api/auditor/alerts")
def api_alerts():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    alerts = []
    today = datetime.date.today()
    week_ago = today - datetime.timedelta(days=7)

    # Bills with completed payments but non-Paid status
    mismatched = db.query(Bill)\
        .join(Payment, Payment.bill_id == Bill.bill_id)\
        .filter(Payment.payment_status == "Completed", Bill.status != "Paid").limit(5).all()
    for b in mismatched:
        alerts.append({"type": "critical", "icon": "🚨",
            "title": "Bill status mismatch after payment",
            "desc": f"Bill BL-{str(b.bill_id).zfill(4)} has completed payment but status is '{b.status}'.",
            "meta": f"bills · BL-{str(b.bill_id).zfill(4)}"})

    # Duplicate transactions
    dup_txns = db.query(Payment.transaction_id, func.count(Payment.payment_id).label("cnt"))\
        .filter(Payment.transaction_id.isnot(None))\
        .group_by(Payment.transaction_id).having(func.count(Payment.payment_id) > 1).all()
    for txn, cnt in dup_txns[:3]:
        alerts.append({"type": "critical", "icon": "🚨",
            "title": "Duplicate transaction IDs",
            "desc": f"Transaction {txn} appears {cnt} times across payment records.",
            "meta": f"payments · {txn}"})

    # Completed appts without bills
    billed_ids = db.query(Bill.appointment_Id).filter(Bill.appointment_Id.isnot(None)).subquery()
    unbilled = db.query(func.count(Appointment.appointment_Id))\
        .filter(Appointment.appointment_status == "Completed")\
        .filter(Appointment.appointment_Date >= week_ago)\
        .filter(~Appointment.appointment_Id.in_(db.query(billed_ids.c.appointment_Id))).scalar() or 0
    if unbilled > 0:
        alerts.append({"type": "warning", "icon": "⚠️",
            "title": "Completed appointments without bills",
            "desc": f"{unbilled} completed appointments in last 7 days have no billing record.",
            "meta": f"appointment · Count: {unbilled}"})

    # Orphan bills
    orphans = db.query(func.count(Bill.bill_id)).filter(Bill.appointment_Id.is_(None)).scalar() or 0
    if orphans > 0:
        alerts.append({"type": "info", "icon": "ℹ️",
            "title": "Bills without appointment reference",
            "desc": f"{orphans} billing records have no linked appointment.",
            "meta": f"bills · Count: {orphans}"})

    # High outstanding balance patients
    high_bal = db.query(Patient, func.sum(Bill.balance).label("bal"))\
        .join(Bill, Bill.patient_Id == Patient.patient_Id).filter(Bill.balance > 0)\
        .group_by(Patient.patient_Id).having(func.sum(Bill.balance) > 10000)\
        .order_by(func.sum(Bill.balance).desc()).limit(3).all()
    for pt, bal in high_bal:
        alerts.append({"type": "warning", "icon": "⚠️",
            "title": "High outstanding balance",
            "desc": f"{pt.FName} {pt.LName} has ₹{int(bal):,} outstanding.",
            "meta": f"bills · {pt.FName} {pt.LName}"})

    # High edit activity
    day_ago = datetime.datetime.now() - datetime.timedelta(hours=24)
    high_act = db.query(AuditLog.user_name, func.count(AuditLog.id).label("cnt"))\
        .filter(AuditLog.action.in_(["UPDATE","DELETE"]), AuditLog.timestamp >= day_ago)\
        .group_by(AuditLog.user_name).having(func.count(AuditLog.id) > 10).all()
    for uname, cnt in high_act:
        alerts.append({"type": "warning", "icon": "⚠️",
            "title": "High edit activity detected",
            "desc": f"{uname} performed {cnt} UPDATE/DELETE actions in last 24 hours.",
            "meta": f"audit_logs · {uname}"})

    return jsonify({"alerts": alerts, "total": len(alerts)})


@auditor_bp.route("/api/auditor/user-activity")
def api_user_activity():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    week_ago = datetime.datetime.now() - datetime.timedelta(days=7)

    activity = db.query(
        AuditLog.user_name, AuditLog.role,
        func.count(case((AuditLog.action == "CREATE", 1))).label("creates"),
        func.count(case((AuditLog.action.in_(["UPDATE","DELETE"]), 1))).label("edits"),
        func.count(AuditLog.id).label("total"),
    ).filter(AuditLog.timestamp >= week_ago)\
     .group_by(AuditLog.user_name, AuditLog.role)\
     .order_by(func.count(AuditLog.id).desc()).all()

    bill_creators = db.query(
        AuditLog.user_name, AuditLog.role,
        func.count(case((AuditLog.action == "CREATE", 1))).label("creates"),
        func.count(case((AuditLog.action == "UPDATE", 1))).label("edits"),
        func.max(AuditLog.timestamp).label("last_action"),
    ).filter(AuditLog.entity == "bills")\
     .group_by(AuditLog.user_name, AuditLog.role)\
     .order_by(func.count(AuditLog.id).desc()).all()

    return jsonify({
        "activity": [{
            "user": r.user_name or "—", "role": r.role or "—",
            "creates": r.creates, "edits": r.edits, "total": r.total,
            "risk": "High" if r.edits > 20 else "Medium" if r.edits > 5 else "Low",
        } for r in activity],
        "bill_creators": [{
            "user": r.user_name or "—", "role": r.role or "—",
            "creates": r.creates, "edits": r.edits,
            "last_action": r.last_action.strftime("%Y-%m-%d") if r.last_action else "—",
            "risk": "High" if r.edits > 20 else "Medium" if r.edits > 5 else "Low",
        } for r in bill_creators],
        "chart_labels":  [r.user_name.split()[-1] if r.user_name else "?" for r in activity[:8]],
        "chart_creates": [r.creates for r in activity[:8]],
        "chart_edits":   [r.edits for r in activity[:8]],
    })


@auditor_bp.route("/api/auditor/analytics")
def api_analytics():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()

    thirty_ago = today - datetime.timedelta(days=29)
    trend = db.query(func.date(Payment.paid_at), func.sum(Payment.amount))\
              .filter(Payment.paid_at >= thirty_ago, Payment.payment_status == "Completed")\
              .group_by(func.date(Payment.paid_at)).all()
    trend_map = {str(t[0]): float(t[1] or 0) for t in trend}
    rev_labels, rev_data = [], []
    for i in range(30):
        d = thirty_ago + datetime.timedelta(days=i)
        rev_labels.append(d.strftime("%d %b"))
        rev_data.append(trend_map.get(str(d), 0))

    status_rows = db.query(Bill.status, func.count(Bill.bill_id)).group_by(Bill.status).all()

    doc_rev = db.query(Doctor.FName, Doctor.LName,
        func.coalesce(func.sum(Payment.amount), 0).label("rev"))\
        .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
        .outerjoin(Bill, Bill.appointment_Id == Appointment.appointment_Id)\
        .outerjoin(Payment, Payment.bill_id == Bill.bill_id)\
        .filter(Payment.payment_status == "Completed")\
        .group_by(Doctor.doct_Id)\
        .order_by(func.coalesce(func.sum(Payment.amount), 0).desc()).limit(8).all()

    fourteen_ago = today - datetime.timedelta(days=13)
    audit_rows = db.query(func.date(AuditLog.timestamp), AuditLog.action, func.count(AuditLog.id))\
        .filter(AuditLog.timestamp >= fourteen_ago)\
        .filter(AuditLog.action.in_(["CREATE","UPDATE","DELETE"]))\
        .group_by(func.date(AuditLog.timestamp), AuditLog.action).all()
    audit_date_map = {}
    for d, action, cnt in audit_rows:
        ds = str(d)
        if ds not in audit_date_map: audit_date_map[ds] = {"CREATE":0,"UPDATE":0,"DELETE":0}
        audit_date_map[ds][action] = cnt
    audit_labels, audit_create, audit_update, audit_delete = [], [], [], []
    for i in range(14):
        d = fourteen_ago + datetime.timedelta(days=i)
        ds = str(d)
        audit_labels.append(d.strftime("%d %b"))
        data = audit_date_map.get(ds, {"CREATE":0,"UPDATE":0,"DELETE":0})
        audit_create.append(data["CREATE"]); audit_update.append(data["UPDATE"]); audit_delete.append(data["DELETE"])

    six_months_ago = today - datetime.timedelta(days=180)
    pay_trend = db.query(
            func.date_trunc('month', Payment.paid_at).label("month"),
            Payment.payment_method,
            func.count(Payment.payment_id)
        ).filter(Payment.paid_at >= six_months_ago, Payment.payment_status == "Completed")\
        .group_by(func.date_trunc('month', Payment.paid_at),
            Payment.payment_method).all()
    
    months_set = sorted(set(r[0] for r in pay_trend if r[0]))[-6:]
    methods = ["Cash","Card","UPI","Insurance"]
    pay_map = {}
    for month, method, cnt in pay_trend:
        if month not in pay_map: pay_map[month] = {}
        pay_map[month][method] = cnt
    pay_trend_labels = [m.strftime("%b") for m in months_set]
    pay_trend_data = {m: [pay_map.get(mo, {}).get(m, 0) for mo in months_set] for m in methods}

    return jsonify({
        "rev_labels": rev_labels, "rev_data": rev_data,
        "status_labels": [r[0] for r in status_rows],
        "status_counts": [r[1] for r in status_rows],
        "doc_labels": [f"{r.FName} {r.LName}" for r in doc_rev],
        "doc_rev": [float(r.rev) for r in doc_rev],
        "audit_labels": audit_labels,
        "audit_create": audit_create, "audit_update": audit_update, "audit_delete": audit_delete,
        "pay_trend_labels": pay_trend_labels, "pay_trend_data": pay_trend_data,
    })



@auditor_bp.route("/api/auditor/dashboard-charts")
def api_dashboard_charts():
    """Extended chart data for auditor dashboard — 15 distinct visualizations."""
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    import calendar

    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")
    today = datetime.date.today()

    if date_from and date_to:
        try:
            d_from = datetime.datetime.strptime(date_from, "%Y-%m-%d").date()
            d_to   = datetime.datetime.strptime(date_to,   "%Y-%m-%d").date()
        except Exception:
            d_from = today - datetime.timedelta(days=29)
            d_to   = today
    else:
        d_from = today - datetime.timedelta(days=29)
        d_to   = today

    # 1. Daily Revenue Trend (line)
    thirty_ago = today - datetime.timedelta(days=29)
    trend = db.query(func.date(Payment.paid_at), func.sum(Payment.amount)).filter(
        Payment.paid_at >= d_from, Payment.paid_at <= d_to
    ).group_by(func.date(Payment.paid_at)).all()
    trend_map = {str(t[0]): float(t[1] or 0) for t in trend}
    rev_labels, rev_data = [], []
    days_diff = (d_to - d_from).days + 1
    for i in range(days_diff):
        d = d_from + datetime.timedelta(days=i)
        rev_labels.append(d.strftime("%d %b"))
        rev_data.append(trend_map.get(str(d), 0))

    # 2. Bill Status Distribution (doughnut)
    status_rows = db.query(Bill.status, func.count(Bill.bill_id)).group_by(Bill.status).all()
    bill_status_labels = [r[0] or "Unknown" for r in status_rows]
    bill_status_counts = [r[1] for r in status_rows]

    # 3. Payment Method Distribution (pie)
    pay_method_rows = db.query(Payment.payment_method, func.count(Payment.payment_id))        .filter(Payment.paid_at >= d_from, Payment.paid_at <= d_to)        .group_by(Payment.payment_method).all()
    pay_labels = [r[0] or "Unknown" for r in pay_method_rows]
    pay_counts = [r[1] for r in pay_method_rows]

    # 4. Appointment Status (bar)
    appt_status_rows = db.query(Appointment.appointment_status, func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_Date.between(d_from, d_to))        .group_by(Appointment.appointment_status).all()
    appt_status_labels = [r[0] or "Unknown" for r in appt_status_rows]
    appt_status_counts = [r[1] for r in appt_status_rows]

    # 5. Department Appointments (horizontal bar)
    dept_appt_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))        .join(Doctor, Doctor.dept_Id == Department.dept_Id)        .join(Appointment, Appointment.doct_Id == Doctor.doct_Id)        .filter(Appointment.appointment_Date.between(d_from, d_to))        .group_by(Department.dept_Name).all()
    dept_labels = [r[0] for r in dept_appt_rows]
    dept_counts = [r[1] for r in dept_appt_rows]

    # 6. Monthly Revenue Billed vs Paid (grouped bar, last 6 months)
    rev_billed_labels, rev_billed_data, rev_paid_data = [], [], []
    for i in range(5, -1, -1):
        year = today.year; month = today.month - i
        while month <= 0: month += 12; year -= 1
        m_start = datetime.date(year, month, 1)
        m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
        billed = db.query(func.coalesce(func.sum(Bill.total_amount), 0))            .filter(func.date(Bill.created_at) >= m_start, func.date(Bill.created_at) <= m_end).scalar() or 0
        paid = db.query(func.coalesce(func.sum(Payment.amount), 0))            .filter(Payment.paid_at != None, func.date(Payment.paid_at) >= m_start,
                    func.date(Payment.paid_at) <= m_end).scalar() or 0
        rev_billed_labels.append(m_start.strftime("%b %Y"))
        rev_billed_data.append(float(billed))
        rev_paid_data.append(float(paid))

    # 7. Top 8 Doctors by Appointments (horizontal bar)
    doc_appt_rows = db.query(
        (Doctor.FName + " " + Doctor.LName).label("name"),
        func.count(Appointment.appointment_Id).label("cnt")
    ).join(Appointment, Appointment.doct_Id == Doctor.doct_Id)     .filter(Appointment.appointment_Date.between(d_from, d_to))     .group_by(Doctor.doct_Id, Doctor.FName, Doctor.LName)     .order_by(func.count(Appointment.appointment_Id).desc()).limit(8).all()
    doc_appt_labels = ["Dr. " + r[0] for r in doc_appt_rows]
    doc_appt_counts = [r[1] for r in doc_appt_rows]

    # 8. Audit Log Activity - last 14 days (stacked bar: CREATE/UPDATE/DELETE)
    fourteen_ago = today - datetime.timedelta(days=13)
    audit_rows = db.query(func.date(AuditLog.timestamp), AuditLog.action, func.count(AuditLog.id))        .filter(AuditLog.timestamp >= fourteen_ago).group_by(func.date(AuditLog.timestamp), AuditLog.action).all()
    audit_date_map = {}
    for d, action, cnt in audit_rows:
        ds = str(d)
        if ds not in audit_date_map: audit_date_map[ds] = {}
        audit_date_map[ds][action] = cnt
    audit_labels, audit_data = [], {}
    for i in range(14):
        d = fourteen_ago + datetime.timedelta(days=i)
        audit_labels.append(d.strftime("%d %b"))
        for action in ["BOOK_APPT", "PAYMENT_RECORDED", "DELETE_USER", "CANCEL_APPT"]:
            if action not in audit_data: audit_data[action] = []
            audit_data[action].append(audit_date_map.get(str(d), {}).get(action, 0))

    # 9. Patient Age Group Distribution (bar)
    age_groups = {"0-18": 0, "19-35": 0, "36-50": 0, "51-65": 0, "65+": 0}
    patients = db.query(Patient.Date_Of_Birth).filter(Patient.Date_Of_Birth != None).all()
    for (dob,) in patients:
        if dob:
            age = (today - dob).days // 365
            if age <= 18:   age_groups["0-18"] += 1
            elif age <= 35: age_groups["19-35"] += 1
            elif age <= 50: age_groups["36-50"] += 1
            elif age <= 65: age_groups["51-65"] += 1
            else:           age_groups["65+"] += 1

    # 10. Top 8 Doctors by Revenue (horizontal bar)
    doc_rev_rows = db.query(
        (Doctor.FName + " " + Doctor.LName).label("name"),
        func.coalesce(func.sum(Payment.amount), 0).label("rev")
    ).join(Appointment, Appointment.doct_Id == Doctor.doct_Id)     .join(Bill, Bill.appointment_Id == Appointment.appointment_Id)     .join(Payment, Payment.bill_id == Bill.bill_id)     .filter(Payment.paid_at != None, Payment.paid_at >= d_from, Payment.paid_at <= d_to)     .group_by(Doctor.doct_Id, Doctor.FName, Doctor.LName)     .order_by(func.sum(Payment.amount).desc()).limit(8).all()
    doc_rev_labels = ["Dr. " + r[0] for r in doc_rev_rows]
    doc_rev_data   = [float(r[1]) for r in doc_rev_rows]

    # 11. Pending vs Paid Bills count (simple grouped bar, for financial summary)
    total_bills  = db.query(func.count(Bill.bill_id)).scalar() or 0
    paid_bills   = db.query(func.count(Bill.bill_id)).filter(Bill.status == "Paid").scalar() or 0
    pending_bills = db.query(func.count(Bill.bill_id)).filter(Bill.status.in_(["Pending","Partial"])).scalar() or 0

    # 12. Monthly new patients (bar)
    monthly_pat_labels, monthly_pat_counts = [], []
    for i in range(5, -1, -1):
        year = today.year; month = today.month - i
        while month <= 0: month += 12; year -= 1
        m_start = datetime.date(year, month, 1)
        m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
        cnt = db.query(func.count(Patient.patient_Id))            .filter(func.date(Patient.registration_date) >= m_start,
                    func.date(Patient.registration_date) <= m_end).scalar() or 0
        monthly_pat_labels.append(m_start.strftime("%b %Y"))
        monthly_pat_counts.append(cnt)

    return jsonify({
        # 1. Daily revenue trend (line)
        "rev_labels": rev_labels, "rev_data": rev_data,
        # 2. Bill status (doughnut)
        "bill_status_labels": bill_status_labels, "bill_status_counts": bill_status_counts,
        # 3. Payment method (pie)
        "pay_labels": pay_labels, "pay_counts": pay_counts,
        # 4. Appointment status (bar)
        "appt_status_labels": appt_status_labels, "appt_status_counts": appt_status_counts,
        # 5. Dept appointments (h-bar)
        "dept_labels": dept_labels, "dept_counts": dept_counts,
        # 6. Billed vs Paid (grouped bar)
        "rev_billed_labels": rev_billed_labels,
        "rev_billed_data": rev_billed_data, "rev_paid_data": rev_paid_data,
        # 7. Doctor appointments (h-bar)
        "doc_appt_labels": doc_appt_labels, "doc_appt_counts": doc_appt_counts,
        # 8. Audit activity (stacked bar)
        "audit_labels": audit_labels, "audit_data": audit_data,
        # 9. Patient age groups (bar)
        "age_labels": list(age_groups.keys()), "age_counts": list(age_groups.values()),
        # 10. Doctor revenue (h-bar)
        "doc_rev_labels": doc_rev_labels, "doc_rev_data": doc_rev_data,
        # 11. Bills summary
        "total_bills": total_bills, "paid_bills": paid_bills, "pending_bills": pending_bills,
        # 12. Monthly patients
        "monthly_pat_labels": monthly_pat_labels, "monthly_pat_counts": monthly_pat_counts,
    })

@auditor_bp.route("/api/auditor/reports")
def api_reports():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403
    date_from = request.args.get("date_from",""); date_to = request.args.get("date_to","")
    db = next(get_db())
    ap_q = db.query(func.count(Appointment.appointment_Id))
    if date_from: ap_q = ap_q.filter(Appointment.appointment_Date >= date_from)
    if date_to:   ap_q = ap_q.filter(Appointment.appointment_Date <= date_to)
    dept_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
                  .outerjoin(Doctor, Doctor.dept_Id == Department.dept_Id)\
                  .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)
    if date_from: dept_rows = dept_rows.filter(Appointment.appointment_Date >= date_from)
    if date_to:   dept_rows = dept_rows.filter(Appointment.appointment_Date <= date_to)
    dept_rows = dept_rows.group_by(Department.dept_Name).all()
    doc_rows = db.query(Doctor, Department,
        func.count(Appointment.appointment_Id).label("total"),
        func.count(case((Appointment.appointment_status == "Completed", 1))).label("completed"))\
        .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
        .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
        .group_by(Doctor.doct_Id, Department.dept_Id)\
        .order_by(func.count(Appointment.appointment_Id).desc()).limit(10).all()
    return jsonify({
        "total_patients": db.query(func.count(Patient.patient_Id)).scalar() or 0,
        "appointments": ap_q.scalar() or 0,
        "active_doctors": db.query(func.count(Doctor.doct_Id)).scalar() or 0,
        "departments": db.query(func.count(Department.dept_Id)).scalar() or 0,
        "dept_labels": [r[0] for r in dept_rows], "dept_counts": [r[1] for r in dept_rows],
        "doctor_perf": [{"name": f"Dr. {r.Doctor.FName} {r.Doctor.LName}",
            "dept": r.Department.dept_Name if r.Department else "—",
            "total": r.total, "completed": r.completed} for r in doc_rows],
    })


@auditor_bp.route("/api/auditor/billing-reports")
def api_billing_reports():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403
    db = next(get_db())
    total_rev   = db.query(func.coalesce(func.sum(Bill.total_amount),0)).scalar() or 0
    collected   = db.query(func.coalesce(func.sum(Bill.amount_paid),0)).scalar() or 0
    pending_amt = db.query(func.coalesce(func.sum(Bill.balance),0)).filter(Bill.status=="Pending").scalar() or 0
    partial_amt = db.query(func.coalesce(func.sum(Bill.balance),0)).filter(Bill.status=="Partial").scalar() or 0
    def fmt(v): return f"{v/100000:.1f}L" if v >= 100000 else f"{int(v):,}"
    status_rows = db.query(Bill.status, func.count(Bill.bill_id)).group_by(Bill.status).all()
    dept_rows = db.query(Department.dept_Name, func.count(Bill.bill_id).label("bills"),
        func.coalesce(func.sum(Bill.total_amount),0).label("rev"))\
        .outerjoin(Doctor, Doctor.dept_Id == Department.dept_Id)\
        .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
        .outerjoin(Bill, Bill.appointment_Id == Appointment.appointment_Id)\
        .group_by(Department.dept_Name)\
        .order_by(func.coalesce(func.sum(Bill.total_amount),0).desc()).all()
    return jsonify({
        "total_revenue": fmt(total_rev), "collected": fmt(collected),
        "pending": fmt(pending_amt), "partial": fmt(partial_amt),
        "status_labels": [r[0] for r in status_rows],
        "status_counts": [r[1] for r in status_rows],
        "dept_revenue": [{"dept": r[0], "bills": r[1], "revenue": fmt(r[2])} for r in dept_rows],
    })


@auditor_bp.route("/api/auditor/export")
def api_export():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403
    report_type = request.args.get("type","appointments")
    date_from   = request.args.get("date_from",""); date_to = request.args.get("date_to","")
    dept_f      = request.args.get("dept","")
    db = next(get_db())
    output = io.StringIO(); writer = csv.writer(output)
    if report_type == "appointments":
        writer.writerow(["ID","Patient","Doctor","Department","Date","Status","Reason"])
        q = db.query(Appointment, Patient, Doctor, Department)\
              .join(Patient, Patient.patient_Id == Appointment.patient_Id)\
              .join(Doctor, Doctor.doct_Id == Appointment.doct_Id)\
              .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)
        if date_from: q = q.filter(Appointment.appointment_Date >= date_from)
        if date_to:   q = q.filter(Appointment.appointment_Date <= date_to)
        if dept_f:    q = q.filter(Doctor.dept_Id == int(dept_f))
        for a,p,d,dept in q.all():
            writer.writerow([a.appointment_Id, f"{p.FName} {p.LName}", f"Dr. {d.FName} {d.LName}",
                dept.dept_Name if dept else "—", a.appointment_Date, a.appointment_status, a.reason])
    elif report_type == "billing":
        writer.writerow(["Bill#","Patient","Total","Paid","Balance","Status","Date"])
        q = db.query(Bill, Patient).join(Patient, Patient.patient_Id == Bill.patient_Id)
        if date_from: q = q.filter(Bill.created_at >= date_from)
        if date_to:   q = q.filter(Bill.created_at <= date_to)
        for b,p in q.all():
            writer.writerow([f"BL-{str(b.bill_id).zfill(4)}", f"{p.FName} {p.LName}",
                b.total_amount, b.amount_paid, b.balance, b.status, b.created_at])
    elif report_type == "patients":
        writer.writerow(["ID","First Name","Last Name","Gender","DOB","Phone","Address"])
        for p in db.query(Patient).all():
            writer.writerow([f"PT-{str(p.patient_Id).zfill(4)}", p.FName, p.LName,
                p.Gender, p.Date_Of_Birth, p.contact_No, p.pt_Address])
    elif report_type == "doctor_performance":
        writer.writerow(["Doctor","Department","Total Appts","Completed"])
        rows = db.query(Doctor, Department,
            func.count(Appointment.appointment_Id).label("total"),
            func.count(case((Appointment.appointment_status=="Completed",1))).label("done"))\
            .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
            .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
            .group_by(Doctor.doct_Id, Department.dept_Id).all()
        for d,dept,total,done in rows:
            writer.writerow([f"Dr. {d.FName} {d.LName}", dept.dept_Name if dept else "—", total, done])
    elif report_type == "audit_log":
        writer.writerow(["Timestamp","User","Role","Action","Entity","Detail"])
        q = db.query(AuditLog)
        if date_from: q = q.filter(AuditLog.timestamp >= date_from)
        if date_to:   q = q.filter(AuditLog.timestamp <= date_to)
        for l in q.order_by(AuditLog.timestamp.desc()).all():
            writer.writerow([l.timestamp, l.user_name, l.role, l.action, l.entity, l.detail])
    db.add(AuditLog(user_id=session.get("user_id"), user_name=session.get("user_name",""),
        role=session.get("role",""), action="EXPORT_REPORT", entity=report_type,
        detail=f"date_from={date_from} date_to={date_to}", timestamp=datetime.datetime.now()))
    db.commit()
    resp = make_response(output.getvalue())
    resp.headers["Content-Type"] = "text/csv"
    resp.headers["Content-Disposition"] = f'attachment; filename="HMS_{report_type}.csv"'
    return resp


@auditor_bp.route("/api/audit-logs")
def api_audit_logs():
    role = session.get("role","")
    if role not in ("Admin","Auditor","Receptionist"): return jsonify({"detail":"Forbidden"}), 403
    db = next(get_db())
    page     = int(request.args.get("page",1))
    per_page = PAGINATION.get("audit_logs",15)
    user_f   = request.args.get("user","").strip(); role_f = request.args.get("role","").strip()
    action_f = request.args.get("action","").strip()
    date_from= request.args.get("date_from",""); date_to = request.args.get("date_to","")
    q = db.query(AuditLog)
    if role == "Receptionist": q = q.filter(AuditLog.user_id == session.get("user_id"))
    if user_f:   q = q.filter(AuditLog.user_name.ilike(f"%{user_f}%"))
    if role_f:   q = q.filter(AuditLog.role == role_f)
    if action_f: q = q.filter(AuditLog.action == action_f)
    if date_from:
        try: q = q.filter(AuditLog.timestamp >= datetime.datetime.fromisoformat(date_from))
        except ValueError: pass
    if date_to:
        try: q = q.filter(AuditLog.timestamp <= datetime.datetime.fromisoformat(date_to+"T23:59:59"))
        except ValueError: pass
    total = q.count()
    rows  = q.order_by(AuditLog.timestamp.desc()).offset((page-1)*per_page).limit(per_page).all()
    return jsonify({"items": [{
        "log_Id": l.id, "timestamp": l.timestamp.strftime("%d %b %Y  %H:%M") if l.timestamp else "—",
        "user_name": l.user_name or "—", "role": l.role or "—",
        "action": l.action or "—", "entity": l.entity or "—", "detail": l.detail or "—",
    } for l in rows], "total": total, "total_pages": math.ceil(total/per_page) or 1})


@auditor_bp.route("/api/audit-logs/export")
def api_audit_logs_export():
    role = session.get("role","")
    if role not in ("Admin","Auditor","Receptionist"): return jsonify({"detail":"Forbidden"}), 403
    db = next(get_db()); q = db.query(AuditLog)
    if role == "Receptionist": q = q.filter(AuditLog.user_id == session.get("user_id"))
    output = io.StringIO(); writer = csv.writer(output)
    writer.writerow(["Timestamp","User","Role","Action","Entity","Detail"])
    for l in q.order_by(AuditLog.timestamp.desc()).all():
        writer.writerow([l.timestamp, l.user_name, l.role, l.action, l.entity, l.detail])
    resp = make_response(output.getvalue())
    resp.headers["Content-Type"] = "text/csv"
    resp.headers["Content-Disposition"] = 'attachment; filename="HMS_AuditLog.csv"'
    return resp


@auditor_bp.route("/api/admin/departments", methods=["GET"])
def get_departments():
    db = next(get_db())
    return jsonify([{"dept_Id": d.dept_Id, "dept_Name": d.dept_Name} for d in db.query(Department).all()])



# ─── FINANCIAL SUMMARY ────────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/financial-summary")
def api_financial_summary():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()
    month_start = today.replace(day=1)

    total_revenue = db.query(func.coalesce(func.sum(Payment.amount), 0))        .filter(Payment.payment_status.in_(["Completed", "Success", "completed"])).scalar() or 0
    pending_balance = db.query(func.coalesce(func.sum(Bill.balance), 0))        .filter(Bill.status.in_(["Pending","Partial"])).scalar() or 0
    revenue_month = db.query(func.coalesce(func.sum(Payment.amount), 0))        .filter(Payment.payment_status.in_(["Completed","Success","completed"]),
                Payment.paid_at >= month_start).scalar() or 0
    overpayments = db.query(func.count(Bill.bill_id))        .filter(Bill.amount_paid > Bill.total_amount).scalar() or 0
    inconsistencies = db.query(func.count(Bill.bill_id))        .filter(func.abs(Bill.total_amount - Bill.amount_paid - Bill.balance) > 1).scalar() or 0

    six_ago = today - datetime.timedelta(days=180)
    monthly = db.query(
            func.date_trunc('month', Payment.paid_at).label("month"),
            func.sum(Payment.amount).label("total")
        ).filter(
            Payment.payment_status == "Completed",
            Payment.paid_at >= six_ago
        ).group_by(
            func.date_trunc('month', Payment.paid_at)
        ).order_by(
            func.date_trunc('month', Payment.paid_at)
        ).all()
    
    status_rows = db.query(Bill.status, func.count(Bill.bill_id)).group_by(Bill.status).all()

    return jsonify({
        "total_revenue": float(total_revenue),
        "pending_balance": float(pending_balance),
        "revenue_month": float(revenue_month),
        "overpayments": overpayments,
        "inconsistencies": inconsistencies,
        "monthly_labels": [r[0].strftime("%b %Y") if hasattr(r[0], "strftime") else str(r[0]) for r in monthly],
        "monthly_data": [float(r[1] or 0) for r in monthly],
        "status_labels": [r[0] or "Unknown" for r in status_rows],
        "status_counts": [int(r[1]) for r in status_rows],
    })


# ─── APPOINTMENT AUDIT ────────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/appointment-audit")
def api_appointment_audit():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()
    month_start = today.replace(day=1)

    total_appts = db.query(func.count(Appointment.appointment_Id)).scalar() or 0
    completed   = db.query(func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_status == "Completed").scalar() or 0
    cancelled   = db.query(func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_status == "Cancelled").scalar() or 0
    scheduled   = db.query(func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_status == "Scheduled").scalar() or 0
    no_show     = db.query(func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_status == "No-Show").scalar() or 0

    per_page = 10
    page_w = int(request.args.get("page_w", 1))
    workload_q = db.query(
        Doctor.FName, Doctor.LName,
        func.count(Appointment.appointment_Id).label("total"),
        func.count(case((Appointment.appointment_status == "Completed", 1))).label("completed"),
        func.count(case((Appointment.appointment_status == "No-Show", 1))).label("no_show"),
    ).outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)     .filter(Appointment.appointment_Date >= month_start)     .group_by(Doctor.doct_Id)     .order_by(func.count(Appointment.appointment_Id).desc())
    total_w = workload_q.count()
    workload = workload_q.offset((page_w - 1) * per_page).limit(per_page).all()

    status_rows = db.query(Appointment.appointment_status, func.count(Appointment.appointment_Id))        .group_by(Appointment.appointment_status).all()

    fourteen_ago = today - datetime.timedelta(days=13)
    daily = db.query(func.date(Appointment.appointment_Date), func.count(Appointment.appointment_Id))        .filter(Appointment.appointment_Date >= fourteen_ago)        .group_by(func.date(Appointment.appointment_Date)).all()
    daily_map = {str(r[0]): int(r[1]) for r in daily}
    daily_labels, daily_data = [], []
    for i in range(14):
        d = fourteen_ago + datetime.timedelta(days=i)
        daily_labels.append(d.strftime("%d %b"))
        daily_data.append(daily_map.get(str(d), 0))

    return jsonify({
        "total": total_appts, "completed": completed,
        "cancelled": cancelled, "scheduled": scheduled, "no_show": no_show,
        "status_labels": [r[0] or "Unknown" for r in status_rows],
        "status_counts": [int(r[1]) for r in status_rows],
        "daily_labels": daily_labels, "daily_data": daily_data,
        "workload": [{
            "name": f"Dr. {r.FName} {r.LName}",
            "total": r.total, "completed": r.completed, "no_show": r.no_show,
            "completion_pct": round(r.completed / r.total * 100) if r.total else 0,
        } for r in workload],
        "total_w": total_w, "total_pages_w": math.ceil(total_w / per_page) or 1,
    })


# ─── MEDICAL COMPLIANCE ───────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/medical-compliance")
def api_medical_compliance():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())

    total_records = db.query(func.count(MedicalRecord.record_Id)).scalar() or 0
    missing_diagnosis = db.query(func.count(MedicalRecord.record_Id))        .filter(or_(MedicalRecord.diagnosis.is_(None), MedicalRecord.diagnosis == "")).scalar() or 0
    missing_prescription = db.query(func.count(MedicalRecord.record_Id))        .filter(or_(MedicalRecord.prescription.is_(None), MedicalRecord.prescription == "")).scalar() or 0
    missing_treatment = db.query(func.count(MedicalRecord.record_Id))        .filter(or_(MedicalRecord.treatment.is_(None), MedicalRecord.treatment == "")).scalar() or 0
    followup_due = db.query(func.count(MedicalRecord.record_Id))        .filter(MedicalRecord.followup_required == True,
                MedicalRecord.next_Visit < datetime.date.today()).scalar() or 0

    per_page = 10
    page = int(request.args.get("page", 1))
    incomplete_q = db.query(MedicalRecord, Patient, Doctor)        .outerjoin(Patient, Patient.patient_Id == MedicalRecord.patient_Id)        .outerjoin(Doctor, Doctor.doct_Id == MedicalRecord.doct_Id)        .filter(or_(
            or_(MedicalRecord.diagnosis.is_(None), MedicalRecord.diagnosis == ""),
            or_(MedicalRecord.prescription.is_(None), MedicalRecord.prescription == ""),
        ))        .order_by(MedicalRecord.visit_Date.desc())
    total_inc = incomplete_q.count()
    incomplete = incomplete_q.offset((page - 1) * per_page).limit(per_page).all()

    return jsonify({
        "total_records": total_records,
        "missing_diagnosis": missing_diagnosis,
        "missing_prescription": missing_prescription,
        "missing_treatment": missing_treatment,
        "followup_due": followup_due,
        "total_inc": total_inc, "total_pages_inc": math.ceil(total_inc / per_page) or 1,
        "incomplete_records": [{
            "record_id": f"MR-{str(r.record_Id).zfill(4)}",
            "patient": f"{p.FName} {p.LName}" if p else "—",
            "doctor": f"Dr. {d.FName} {d.LName}" if d else "—",
            "visit_date": str(r.visit_Date) if r.visit_Date else "—",
            "missing": (["Diagnosis"] if not r.diagnosis else []) +
                       (["Prescription"] if not r.prescription else []) +
                       (["Treatment"] if not r.treatment else []),
            "followup": r.followup_required or False,
            "next_visit": str(r.next_Visit) if r.next_Visit else "—",
        } for r, p, d in incomplete],
    })


# ─── STAFF ACTIVITY ───────────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/staff-activity")
def api_staff_activity():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()
    week_ago_dt = datetime.datetime.now() - datetime.timedelta(days=7)
    week_ago_d  = today - datetime.timedelta(days=7)

    activity = db.query(
        AuditLog.user_name, AuditLog.role,
        func.count(case((AuditLog.action == "CREATE", 1))).label("creates"),
        func.count(case((AuditLog.action.in_(["UPDATE","DELETE"]), 1))).label("edits"),
        func.count(AuditLog.id).label("total"),
        func.max(AuditLog.timestamp).label("last_seen"),
    ).filter(AuditLog.timestamp >= week_ago_dt)     .group_by(AuditLog.user_name, AuditLog.role)     .order_by(func.count(AuditLog.id).desc()).all()

    active_users = {r.user_name for r in activity}
    all_users = db.query(User).filter(User.is_active == True).all()
    inactive = [u for u in all_users if u.Name not in active_users]

    shifts_today = db.query(func.count(StaffShift.shift_Id)).filter(StaffShift.shift_Date == today).scalar() or 0
    shifts_week = db.query(
        StaffShift.shift_Date, func.count(StaffShift.shift_Id).label("cnt")
    ).filter(StaffShift.shift_Date >= week_ago_d)     .group_by(StaffShift.shift_Date).all()
    shift_map = {str(s[0]): int(s[1]) for s in shifts_week}
    shift_labels, shift_data = [], []
    for i in range(7):
        d = week_ago_d + datetime.timedelta(days=i)
        shift_labels.append(d.strftime("%d %b"))
        shift_data.append(shift_map.get(str(d), 0))

    role_rows = db.query(AuditLog.role, func.count(AuditLog.id))        .filter(AuditLog.timestamp >= week_ago_dt)        .group_by(AuditLog.role).all()

    per_page_s = 10
    page_s = int(request.args.get("page", 1))
    total_staff = len(activity)
    activity_page = activity[(page_s - 1) * per_page_s : page_s * per_page_s]
    return jsonify({
        "activity_total": total_staff,
        "total_pages_staff": math.ceil(total_staff / per_page_s) or 1,
        "activity": [{
            "user": r.user_name or "—", "role": r.role or "—",
            "creates": r.creates, "edits": r.edits, "total": r.total,
            "last_seen": r.last_seen.strftime("%d %b %H:%M") if r.last_seen else "—",
            "risk": "High" if r.edits > 20 else "Medium" if r.edits > 5 else "Low",
        } for r in activity_page],
        "inactive_count": len(inactive),
        "inactive_users": [{"name": u.Name or "—"} for u in inactive[:10]],
        "shifts_today": shifts_today,
        "shift_labels": shift_labels, "shift_data": shift_data,
        "role_labels": [r[0] or "Unknown" for r in role_rows],
        "role_counts": [int(r[1]) for r in role_rows],
        "chart_labels":  [r.user_name.split()[-1] if r.user_name else "?" for r in activity[:8]],
        "chart_creates": [r.creates for r in activity[:8]],
        "chart_edits":   [r.edits for r in activity[:8]],
    })


# ─── SURGERY AUDIT ────────────────────────────────────────────────────────────
@auditor_bp.route("/api/auditor/surgery-audit")
def api_surgery_audit():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    today = datetime.date.today()

    total_surgeries = db.query(func.count(SurgeryRecord.surgery_Id)).scalar() or 0
    completed_surg  = db.query(func.count(SurgeryRecord.surgery_Id))        .filter(SurgeryRecord.status == "Completed").scalar() or 0
    missing_cost    = db.query(func.count(SurgeryRecord.surgery_Id))        .filter(or_(SurgeryRecord.cost.is_(None), SurgeryRecord.cost == 0)).scalar() or 0
    missing_nurse   = db.query(func.count(SurgeryRecord.surgery_Id))        .filter(SurgeryRecord.nurse_Id.is_(None)).scalar() or 0
    missing_helper  = db.query(func.count(SurgeryRecord.surgery_Id))        .filter(SurgeryRecord.helper_Id.is_(None)).scalar() or 0

    per_page = 10
    page = int(request.args.get("page", 1))
    surg_q = db.query(SurgeryRecord, Patient, Doctor)        .outerjoin(Patient, Patient.patient_Id == SurgeryRecord.patient_Id)        .outerjoin(Doctor, Doctor.doct_Id == SurgeryRecord.surgeon_Id)        .order_by(SurgeryRecord.surgery_Date.desc())
    total_surg = surg_q.count()
    surgeries = surg_q.offset((page - 1) * per_page).limit(per_page).all()

    rows = []
    for s, pt, doc in surgeries:
        flags = []
        if not s.cost or s.cost == 0: flags.append("No Cost")
        if not s.nurse_Id: flags.append("No Nurse")
        if not s.helper_Id: flags.append("No Helper")
        duration = None
        if s.start_Time and s.end_Time:
            try:
                start = datetime.datetime.combine(datetime.date.today(), s.start_Time)
                end   = datetime.datetime.combine(datetime.date.today(), s.end_Time)
                duration = int((end - start).total_seconds() / 60)
            except Exception:
                pass
        rows.append({
            "surgery_id": f"SR-{str(s.surgery_Id).zfill(4)}",
            "patient": f"{pt.FName} {pt.LName}" if pt else "—",
            "surgeon": f"Dr. {doc.FName} {doc.LName}" if doc else "—",
            "type": s.surgery_Type or "—",
            "date": str(s.surgery_Date) if s.surgery_Date else "—",
            "status": s.status or "—",
            "cost": float(s.cost or 0),
            "duration_min": duration,
            "flags": flags,
        })

    type_rows = db.query(SurgeryRecord.surgery_Type, func.count(SurgeryRecord.surgery_Id))        .filter(SurgeryRecord.surgery_Type.isnot(None))        .group_by(SurgeryRecord.surgery_Type).all()

    six_ago = today - datetime.timedelta(days=180)
    monthly = db.query(
        func.date_trunc('month', SurgeryRecord.surgery_Date).label("month"),
        func.count(SurgeryRecord.surgery_Id).label("cnt")
    ).filter(SurgeryRecord.surgery_Date >= six_ago).group_by(func.date_trunc('month', SurgeryRecord.surgery_Date)).order_by(func.date_trunc('month', SurgeryRecord.surgery_Date)).all()

    return jsonify({
        "total": total_surgeries, "completed": completed_surg,
        "missing_cost": missing_cost, "missing_nurse": missing_nurse, "missing_helper": missing_helper,
        "surgeries": rows,
        "total_surg": total_surg, "total_pages_surg": math.ceil(total_surg / per_page) or 1,
        "type_labels": [r[0] or "Unknown" for r in type_rows],
        "type_counts": [int(r[1]) for r in type_rows],
        "monthly_labels": [r[0] for r in monthly],
        "monthly_data": [int(r[1]) for r in monthly],
    })

# ═══════════════════════════════════════════════════════════════════
#  ENHANCED ANALYTICS  — 13 best charts from Hospital analytics spec
# ═══════════════════════════════════════════════════════════════════
from models import TreatmentCatalogue, BillItem

@auditor_bp.route("/api/auditor/enhanced-analytics")
def api_enhanced_analytics():
    """
    Returns data for 13 best analytics charts selected from the spec:
    1.  Patient Age Distribution (bar)
    2.  Patient Gender Distribution (pie)
    3.  New Patient Registrations per month (line)
    4.  Blood Group Distribution (pie)
    5.  Doctor Workload — appointments per doctor (h-bar)
    6.  Doctor Experience Distribution (histogram-style bar)
    7.  Appointments per Department (bar)
    8.  Appointment Status Breakdown (pie)
    9.  Appointment Time-Slot Distribution (bar) morning/afternoon/evening/night
    10. Total Revenue by Month (line)
    11. Payment Method Share (pie)
    12. Billed vs Collected (grouped bar, 6 months)
    13. Treatment Category Usage (bar)
    """
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    import calendar

    today = datetime.date.today()

    # ── 1. Patient Age Distribution ──────────────────────────────────
    age_groups = {"0-18": 0, "19-35": 0, "36-50": 0, "51-65": 0, "65+": 0}
    patients_dob = db.query(Patient.Date_Of_Birth).filter(Patient.Date_Of_Birth != None).all()
    for (dob,) in patients_dob:
        if dob:
            age = (today - dob).days // 365
            if age <= 18:   age_groups["0-18"] += 1
            elif age <= 35: age_groups["19-35"] += 1
            elif age <= 50: age_groups["36-50"] += 1
            elif age <= 65: age_groups["51-65"] += 1
            else:           age_groups["65+"] += 1

    # ── 2. Patient Gender Distribution ───────────────────────────────
    gender_rows = db.query(Patient.Gender, func.count(Patient.patient_Id))\
        .filter(Patient.Gender != None).group_by(Patient.Gender).all()
    gender_labels = [r[0] or "Unknown" for r in gender_rows]
    gender_counts = [r[1] for r in gender_rows]

    # ── 3. New Patient Registrations per Month (last 6 months) ───────
    monthly_reg_labels, monthly_reg_counts = [], []
    for i in range(5, -1, -1):
        year = today.year; month = today.month - i
        while month <= 0: month += 12; year -= 1
        m_start = datetime.date(year, month, 1)
        m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
        cnt = db.query(func.count(Patient.patient_Id))\
            .filter(func.date(Patient.registration_date) >= m_start,
                    func.date(Patient.registration_date) <= m_end).scalar() or 0
        monthly_reg_labels.append(m_start.strftime("%b %Y"))
        monthly_reg_counts.append(cnt)

    # ── 4. Blood Group Distribution ───────────────────────────────────
    bg_rows = db.query(Patient.blood_group, func.count(Patient.patient_Id))\
        .filter(Patient.blood_group != None, Patient.blood_group != "")\
        .group_by(Patient.blood_group).all()
    bg_labels = [r[0] for r in bg_rows]
    bg_counts  = [r[1] for r in bg_rows]

    # ── 5. Doctor Workload (appointments per doctor, top 10) ──────────
    workload_rows = db.query(
        (Doctor.FName + " " + Doctor.LName).label("name"),
        func.count(Appointment.appointment_Id).label("cnt")
    ).join(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
     .group_by(Doctor.doct_Id, Doctor.FName, Doctor.LName)\
     .order_by(func.count(Appointment.appointment_Id).desc()).limit(10).all()
    workload_labels = ["Dr. " + r[0] for r in workload_rows]
    workload_counts = [r[1] for r in workload_rows]

    # ── 6. Doctor Experience Distribution ────────────────────────────
    exp_buckets = {"0-2 yrs": 0, "3-5 yrs": 0, "6-10 yrs": 0, "11-15 yrs": 0, "15+ yrs": 0}
    exp_rows = db.query(Doctor.experience_years).filter(Doctor.experience_years != None).all()
    for (exp,) in exp_rows:
        if exp is not None:
            if exp <= 2:    exp_buckets["0-2 yrs"] += 1
            elif exp <= 5:  exp_buckets["3-5 yrs"] += 1
            elif exp <= 10: exp_buckets["6-10 yrs"] += 1
            elif exp <= 15: exp_buckets["11-15 yrs"] += 1
            else:           exp_buckets["15+ yrs"] += 1

    # ── 7. Appointments per Department ────────────────────────────────
    dept_appt_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
        .join(Doctor, Doctor.dept_Id == Department.dept_Id)\
        .join(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
        .group_by(Department.dept_Name)\
        .order_by(func.count(Appointment.appointment_Id).desc()).all()
    dept_appt_labels = [r[0] for r in dept_appt_rows]
    dept_appt_counts = [r[1] for r in dept_appt_rows]

    # ── 8. Appointment Status Distribution ───────────────────────────
    appt_status_rows = db.query(Appointment.appointment_status, func.count(Appointment.appointment_Id))\
        .group_by(Appointment.appointment_status).all()
    appt_status_labels = [r[0] or "Unknown" for r in appt_status_rows]
    appt_status_counts = [r[1] for r in appt_status_rows]

    # ── 9. Appointment Time Slot Distribution ─────────────────────────
    # slot_time is a time column; classify by hour
    slot_buckets = {"Morning (6-12)": 0, "Afternoon (12-17)": 0, "Evening (17-21)": 0, "Night (21-6)": 0}
    slot_rows = db.query(Appointment.slot_time).filter(Appointment.slot_time != None).all()
    for (slot,) in slot_rows:
        if slot is not None:
            # slot_time may be a time object or a string "HH:MM:SS"
            try:
                if hasattr(slot, 'hour'):
                    h = slot.hour
                else:
                    h = int(str(slot).split(":")[0])
                if 6 <= h < 12:   slot_buckets["Morning (6-12)"] += 1
                elif 12 <= h < 17: slot_buckets["Afternoon (12-17)"] += 1
                elif 17 <= h < 21: slot_buckets["Evening (17-21)"] += 1
                else:              slot_buckets["Night (21-6)"] += 1
            except Exception:
                pass

    # ── 10. Total Revenue by Month (last 6 months) ───────────────────
    rev_monthly_labels, rev_monthly_data = [], []
    for i in range(5, -1, -1):
        year = today.year; month = today.month - i
        while month <= 0: month += 12; year -= 1
        m_start = datetime.date(year, month, 1)
        m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
        rev = db.query(func.coalesce(func.sum(Payment.amount), 0))\
            .filter(Payment.payment_status == "Completed",
                    func.date(Payment.paid_at) >= m_start,
                    func.date(Payment.paid_at) <= m_end).scalar() or 0
        rev_monthly_labels.append(m_start.strftime("%b %Y"))
        rev_monthly_data.append(float(rev))

    # ── 11. Payment Method Share ──────────────────────────────────────
    pay_method_rows = db.query(Payment.payment_method, func.count(Payment.payment_id))\
        .filter(Payment.payment_status == "Completed")\
        .group_by(Payment.payment_method).all()
    pay_method_labels = [r[0] or "Unknown" for r in pay_method_rows]
    pay_method_counts = [r[1] for r in pay_method_rows]

    # ── 12. Billed vs Collected (last 6 months, grouped bar) ─────────
    billed_vs_collected_labels, billed_data, collected_data = [], [], []
    for i in range(5, -1, -1):
        year = today.year; month = today.month - i
        while month <= 0: month += 12; year -= 1
        m_start = datetime.date(year, month, 1)
        m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
        billed = db.query(func.coalesce(func.sum(Bill.total_amount), 0))\
            .filter(func.date(Bill.created_at) >= m_start,
                    func.date(Bill.created_at) <= m_end).scalar() or 0
        collected = db.query(func.coalesce(func.sum(Payment.amount), 0))\
            .filter(Payment.payment_status == "Completed",
                    func.date(Payment.paid_at) >= m_start,
                    func.date(Payment.paid_at) <= m_end).scalar() or 0
        billed_vs_collected_labels.append(m_start.strftime("%b %Y"))
        billed_data.append(float(billed))
        collected_data.append(float(collected))

    # ── 13. Treatment Category Usage ──────────────────────────────────
    try:
        treat_cat_rows = db.query(TreatmentCatalogue.category, func.count(BillItem.item_id))\
            .join(BillItem, BillItem.treatment_id == TreatmentCatalogue.treatment_id)\
            .filter(TreatmentCatalogue.category != None)\
            .group_by(TreatmentCatalogue.category)\
            .order_by(func.count(BillItem.item_id).desc()).all()
        if not treat_cat_rows:
            # fallback: count treatments by category ignoring bill items
            treat_cat_rows = db.query(TreatmentCatalogue.category, func.count(TreatmentCatalogue.treatment_id))\
                .filter(TreatmentCatalogue.category != None)\
                .group_by(TreatmentCatalogue.category).all()
        treat_cat_labels = [r[0] for r in treat_cat_rows]
        treat_cat_counts = [r[1] for r in treat_cat_rows]
    except Exception:
        treat_cat_labels, treat_cat_counts = [], []

    # ── KPI scalars ───────────────────────────────────────────────────
    total_patients  = db.query(func.count(Patient.patient_Id)).scalar() or 0
    total_doctors   = db.query(func.count(Doctor.doct_Id)).scalar() or 0
    total_appts     = db.query(func.count(Appointment.appointment_Id)).scalar() or 0
    total_revenue   = float(db.query(func.coalesce(func.sum(Payment.amount), 0))
                        .filter(Payment.payment_status == "Completed").scalar() or 0)
    pending_bills   = db.query(func.count(Bill.bill_id))\
                        .filter(Bill.status.in_(["Pending", "Partial"])).scalar() or 0

    return jsonify({
        # 1. Age groups
        "age_labels":  list(age_groups.keys()),
        "age_counts":  list(age_groups.values()),
        # 2. Gender
        "gender_labels": gender_labels,
        "gender_counts": gender_counts,
        # 3. Monthly registrations
        "monthly_reg_labels": monthly_reg_labels,
        "monthly_reg_counts": monthly_reg_counts,
        # 4. Blood groups
        "bg_labels": bg_labels,
        "bg_counts":  bg_counts,
        # 5. Doctor workload
        "workload_labels": workload_labels,
        "workload_counts": workload_counts,
        # 6. Doctor experience
        "exp_labels": list(exp_buckets.keys()),
        "exp_counts":  list(exp_buckets.values()),
        # 7. Dept appointments
        "dept_appt_labels": dept_appt_labels,
        "dept_appt_counts": dept_appt_counts,
        # 8. Appointment status
        "appt_status_labels": appt_status_labels,
        "appt_status_counts": appt_status_counts,
        # 9. Time slots
        "slot_labels": list(slot_buckets.keys()),
        "slot_counts":  list(slot_buckets.values()),
        # 10. Monthly revenue
        "rev_monthly_labels": rev_monthly_labels,
        "rev_monthly_data":   rev_monthly_data,
        # 11. Payment method share
        "pay_method_labels": pay_method_labels,
        "pay_method_counts": pay_method_counts,
        # 12. Billed vs collected
        "bvc_labels":    billed_vs_collected_labels,
        "bvc_billed":    billed_data,
        "bvc_collected": collected_data,
        # 13. Treatment categories
        "treat_cat_labels": treat_cat_labels,
        "treat_cat_counts": treat_cat_counts,
        # KPIs
        "kpi_patients": total_patients,
        "kpi_doctors":  total_doctors,
        "kpi_appts":    total_appts,
        "kpi_revenue":  total_revenue,
        "kpi_pending_bills": pending_bills,
    })
