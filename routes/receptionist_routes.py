import uuid

from flask import Blueprint, app, render_template, request, session, redirect, jsonify, current_app
from sqlalchemy import func, text, and_
from database import get_db
from models import BillItem, FeeMaster, Patient, Appointment, Doctor, Department, Bill, Payment, User, AuditLog, TreatmentCatalogue, DoctorLeave
from config import PAGINATION
import math
from datetime import date, datetime
from werkzeug.security import generate_password_hash
from flask_mail import Message
from config import mail
import razorpay


# ── Auto-generate a unique, human-readable transaction ID ────────────────────
# Format: <METHOD>-<YYYYMMDD>-<8 random HEX chars>
# Examples: CASH-20260511-3A7F92BC  |  UPI-20260511-9D4E10A2
# This is called by every payment endpoint so no TXN ID is ever entered manually.
def generate_txn_id(method: str) -> str:
    prefix = {
        "Cash":      "CASH",
        "UPI":       "UPI",
        "Card":      "CARD",
        "Insurance": "INS",
    }.get(method, (method or "PAY").upper()[:4])
    datestamp = datetime.now().strftime("%Y%m%d")
    rand_part = uuid.uuid4().hex[:8].upper()
    return f"{prefix}-{datestamp}-{rand_part}"


receptionist_bp = Blueprint("receptionist", __name__, url_prefix="/receptionist")

def send_email(subject, recipients, body):
    """Send email. Silently catches errors so mail failure never crashes a request."""
    try:
        msg = Message(subject, recipients=recipients, sender=("INDIRA HOSPITAL", mail.username if hasattr(mail, 'username') else "dupammaha@gmail.com"))
        msg.body = body
        mail.send(msg)
        print(f"[MAIL] Sent '{subject}' to {recipients}")
        return True
    except Exception as e:
        print(f"[MAIL ERROR] Could not send '{subject}' to {recipients}: {e}")
        return False

# ── Auth guard ────────────────────────────────────────────────────────────────

def _guard():
    if session.get("role") not in ("Receptionist", "Admin"):
        return redirect("/login")
    return None

def _log(db, action, entity=None, detail=None):
    db.add(AuditLog(
        user_id=session.get("user_id"), user_name=session.get("user_name",""),
        role=session.get("role",""), action=action, entity=entity, detail=detail,
        timestamp=datetime.now()
    ))
    db.commit()

# ── Page routes ───────────────────────────────────────────────────────────────

@receptionist_bp.route("/dashboard")
def dashboard():
    g = _guard()
    if g: return g
    return render_template("receptionist/dashboard.html")

@receptionist_bp.route("/register-patient")
def register_patient():
    g = _guard()
    if g: return g
    return render_template("receptionist/register_patient.html")

@receptionist_bp.route("/book-appointment")
def book_appointment():
    g = _guard()
    if g: return g
    return render_template("receptionist/book_appointment.html")

@receptionist_bp.route("/check-in")
def check_in():
    g = _guard()
    if g: return g
    return render_template("receptionist/check_in.html")

@receptionist_bp.route("/generate-bill")
def generate_bill_page():
    g = _guard()
    if g: return g
    return render_template("receptionist/generate_bill.html")

@receptionist_bp.route("/record-payment")
def record_payment():
    g = _guard()
    if g: return g
    return render_template("receptionist/record_payment.html")

@receptionist_bp.route("/audit-logs")
def audit_logs():
    g = _guard()
    if g: return g
    return render_template("receptionist/audit_logs.html")

# ══════════════════════════════════════════════════════════════════════════════
#  API — Dashboard stats
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/dashboard-stats")
def api_dashboard_stats():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403

    db    = next(get_db())
    today = datetime.now().date()
    appts_today = db.query(func.count(Appointment.appointment_Id))\
        .filter(Appointment.appointment_Date == today).scalar() or 0

    checked_in = db.query(func.count(Appointment.appointment_Id))\
        .filter(
            Appointment.appointment_Date == today,
            Appointment.appointment_status == "Checked-In"
        ).scalar() or 0

    pending_checkin = db.query(func.count(Appointment.appointment_Id))\
        .filter(
            Appointment.appointment_Date == today,
            Appointment.appointment_status == "Scheduled"
        ).scalar() or 0

    bills_pending = db.query(func.count(Bill.bill_id))\
        .filter(Bill.status.in_(["Pending", "Partial"]),
                Bill.appointment_Id.isnot(None)).scalar() or 0

    return jsonify({
        "appts_today": appts_today,
        "checked_in": checked_in,
        "pending_checkin": pending_checkin,
        "bills_pending": bills_pending,
    })

# ══════════════════════════════════════════════════════════════════════════════
#  API — Today's queue (paginated)
# ══════════════════════════════════════════════════════════════════════════════
# ── NEW: Receptionist chart — appointments per day (last 7 days) ────────
@receptionist_bp.route("/api/appt-trend")
def api_recept_appt_trend():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    db    = next(get_db())
    today = dt.date.today()

    labels, values = [], []
    for i in range(6, -1, -1):
        d = today - dt.timedelta(days=i)
        cnt = db.query(func.count(Appointment.appointment_Id))\
            .filter(Appointment.appointment_Date == d).scalar() or 0
        labels.append(d.strftime("%a %d"))
        values.append(cnt)

    return jsonify({"labels": labels, "values": values})


# ── NEW: Receptionist chart — appointment status breakdown (last 30 days)
@receptionist_bp.route("/api/appt-status-dist")
def api_recept_appt_status():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    db    = next(get_db())
    today = dt.date.today()
    thirty_ago = today - dt.timedelta(days=29)

    rows = db.query(
        Appointment.appointment_status,
        func.count(Appointment.appointment_Id)
    ).filter(
        Appointment.appointment_Date >= thirty_ago
    ).group_by(
        Appointment.appointment_status
    ).all()

    if not rows:
        return jsonify({"labels": [], "values": []})

    return jsonify({
        "labels": [r[0] or "Unknown" for r in rows],
        "values": [r[1] for r in rows]
    })


@receptionist_bp.route("/api/today-queue")
def api_today_queue():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403

    page     = int(request.args.get("page", 1))
    per_page = PAGINATION["appointments"]
    db       = next(get_db())
    today = datetime.now().date()

    q = db.query(Appointment, Patient, Doctor, Department)\
          .join(Patient,    Patient.patient_Id == Appointment.patient_Id)\
          .join(Doctor,     Doctor.doct_Id     == Appointment.doct_Id)\
          .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
          .filter(Appointment.appointment_Date == today)\
          .order_by(Appointment.appointment_Date)

    total = q.count()
    rows  = q.offset((page-1)*per_page).limit(per_page).all()

    items = [{
        "appointment_Id"    : a.appointment_Id,
        "patient_name"      : f"{p.FName} {p.LName}",
        "doctor_name"       : f"Dr. {d.FName} {d.LName}",
        "dept_name"         : dept.dept_Name if dept else "—",
        "appointment_time"  : f"{a.appointment_Date} {a.slot_time}" if a.slot_time else str(a.appointment_Date),
        "appointment_status": a.appointment_status,
    } for a, p, d, dept in rows]

    return jsonify({"items": items, "total": total,
                    "total_pages": math.ceil(total/per_page) or 1})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Register patient
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/register-patient", methods=["POST"])
def api_register_patient():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403

    body = request.get_json() or {}
    db   = next(get_db())

    try:
        # Use date.fromisoformat (not datetime.date) — datetime imported at top
        dob_str  = body.get("dob", "")
        dob_date = date.fromisoformat(dob_str) if dob_str else None
    except ValueError:
        return jsonify({"detail": "Invalid date of birth format (YYYY-MM-DD)"}), 400

    # Create patient
    patient = Patient(
        FName=body.get("fname",""),
        LName=body.get("lname",""),
        Gender=body.get("gender",""),
        Date_Of_Birth=dob_date,
        contact_No=body.get("phone",""),
        pt_Address=body.get("address",""),
        blood_group = body.get("blood_group"),
        email = body.get("email","").strip()  # Patient model uses lowercase `email`
    )
    db.add(patient)
    db.flush()

    email    = body.get("email","").strip()
    password = body.get("password","")
    print("➡ Sending email to:", email)
    # Create user
    if email and password:

        if db.query(User).filter(User.Email == email).first():
            db.rollback()
            return jsonify({"detail": "Email already in use"}), 400

        user = User(
            Email=email,
            Password=generate_password_hash(password),
            Name=f"{body.get('fname','')} {body.get('lname','')}",
            Role_ID=5,
            Linked_Entity_ID=patient.patient_Id,
            is_active=True,
        )

        db.add(user)
        db.flush()
        patient.User_ID = user.User_ID

        # SEND EMAIL 
        try:
            print("➡ Inside email block")
            send_email(
                "Patient Account Created",
                [email],
                f"""
                    Dear {body.get('fname')} {body.get('lname')},

                    Welcome to HMS.

                    Login Email : {email}
                    Password : {password}

                    Regards,
                    HMS Team
                    """
                                )
        except Exception as e:
            print("MAIL ERROR:", e)

    db.commit()

    _log(db, "REGISTER_PATIENT",
         entity=f"PT-{str(patient.patient_Id).zfill(4)}",
         detail=f"New patient: {patient.FName} {patient.LName}")

    return jsonify({"ok": True, "patient_id": patient.patient_Id})

@receptionist_bp.route("/test-mail")
def test_mail():
    try:
        send_email(
            "Test Mail",
            [patient_email],
            "This is a test email"
        )
        return "Mail Sent"
    except Exception as e:
        return str(e)
# ══════════════════════════════════════════════════════════════════════════════
#  API — Book appointment
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/book-appointment", methods=["POST"])
def api_book_appointment():
    g = _guard()
    if g:
        return jsonify({"detail": "Forbidden"}), 403

    body = request.get_json() or {}
    db = next(get_db())

    try:
        appt_date = datetime.fromisoformat(body.get("appointment_date")).date()
        slot_time = datetime.strptime(body.get("appointment_time"), "%H:%M").time()
    except Exception:
        return jsonify({"detail": "Invalid date or time"}), 400

    doctor_id = body.get("doct_id")

    # ✅ CHECK SLOT PROPERLY (IMPORTANT FIX)
    existing = db.query(Appointment).filter(
        Appointment.doct_Id == doctor_id,
        Appointment.appointment_Date == appt_date,
        Appointment.slot_time == slot_time,
        Appointment.appointment_status.notin_(["Cancelled"])
    ).first()

    if existing:
        return jsonify({"detail": "Slot already taken"}), 400

    # ✅ SET CONSULTATION FEE (SIMPLE LOGIC)
    consultation_fee = 500  # you can improve later

    # ✅ CREATE APPOINTMENT (ALL FIELDS FILLED)
    appt = Appointment(
        patient_Id = body.get("patient_id"),
        doct_Id = doctor_id,
        reason = body.get("reason", ""),
        appointment_Date = appt_date,
        slot_time = slot_time,                     
        consultation_fee = consultation_fee,      
        payment_status = "Pending",               
        mode_of_appointment = body.get("mode_of_appointment", "In-Person"),
        appointment_status = "Scheduled"
    )

    db.add(appt)
    db.commit()

    #  LOGGING
    _log(
        db,
        "BOOK_APPT",
        entity=f"APT-{str(appt.appointment_Id).zfill(4)}",
        detail=f"Patient {body.get('patient_id')} → Dr. {doctor_id} on {appt_date} at {slot_time}"
    )

    return jsonify({
        "ok": True,
        "appointment_id": appt.appointment_Id
    })

# ══════════════════════════════════════════════════════════════════════════════
#  API — Available slots
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/slots")
def api_slots():
    doctor_id = request.args.get("doctor_id")
    date_str  = request.args.get("date","")
    db        = next(get_db())

    try:
        appt_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"slots": []})

    booked = db.query(Appointment).filter(
        Appointment.doct_Id == int(doctor_id),
        Appointment.appointment_Date == appt_date,
        Appointment.appointment_status.notin_(["Cancelled"]),
    ).all()

    booked_times = set()
    for a in booked:
        if a.slot_time:
            # slot_time is a datetime.time — format as HH:MM
            booked_times.add(a.slot_time.strftime("%H:%M"))

    all_slots = [
        f"{h:02d}:{m:02d}"
        for h in range(10, 18) if h != 13          # skip 1 pm–2 pm lunch break
        for m in range(0, 60, 20)                   # every 20 minutes
    ]
    slots = [{"time": s, "taken": s in booked_times} for s in all_slots]
    return jsonify({"slots": slots})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Pending check-in list
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/pending-checkin")
def api_pending_checkin():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403

    page     = int(request.args.get("page", 1))
    per_page = PAGINATION["appointments"]
    search   = request.args.get("search","").strip()
    db       = next(get_db())
    today    = datetime.now().date()

    from datetime import timedelta
    tomorrow = today + timedelta(days=1)
    q = db.query(Appointment, Patient, Doctor, Department)\
          .join(Patient,    Patient.patient_Id == Appointment.patient_Id)\
          .join(Doctor,     Doctor.doct_Id     == Appointment.doct_Id)\
          .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
          .filter(
              Appointment.appointment_Date.between(today, tomorrow),
              Appointment.appointment_status == "Scheduled"
          )

    if search:
        q = q.filter((Patient.FName.ilike(f"%{search}%")) |
                     (Patient.LName.ilike(f"%{search}%")))

    total = q.count()
    rows  = q.order_by(Appointment.appointment_Date).offset((page-1)*per_page).limit(per_page).all()

    items = [{
        "appointment_Id"    : a.appointment_Id,
        "patient_name"      : f"{p.FName} {p.LName}",
        "doctor_name"       : f"Dr. {d.FName} {d.LName}",
        "dept_name"         : dept.dept_Name if dept else "—",
        "appointment_time": f"{a.appointment_Date} {a.slot_time}" if a.slot_time else str(a.appointment_Date),
        "appointment_status": a.appointment_status,
    } for a, p, d, dept in rows]

    return jsonify({"items": items, "total": total,
                    "total_pages": math.ceil(total/per_page) or 1})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Check-in action
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/check-in/<int:aid>", methods=["POST"])
def api_check_in(aid):
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403

    db   = next(get_db())
    appt = db.query(Appointment).filter(Appointment.appointment_Id == aid).first()
    if not appt:
        return jsonify({"detail": "Appointment not found"}), 404
    if appt.appointment_status != "Scheduled":
        return jsonify({"detail": f"Cannot check-in: status is {appt.appointment_status}"}), 400

    appt.appointment_status = "Checked-In"
    db.commit()
    _log(db, "CHECK_IN",
         entity=f"APT-{str(aid).zfill(4)}",
         detail=f"Status: Scheduled → Checked-In")
    return jsonify({"ok": True})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Patients list (for dropdowns)
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/patients-list")
def api_patients_list():
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403
    db     = next(get_db())
    search = request.args.get("search", "").strip()
    billing_only = request.args.get("billing_only", "false").lower() == "true"

    if billing_only:
        # For generate-bill: only patients who have Completed appointments
        subq = db.query(Appointment.patient_Id).filter(
            Appointment.appointment_status == "Completed"
        ).distinct().subquery()
        q = db.query(Patient).filter(Patient.patient_Id.in_(subq)).order_by(Patient.FName)
    else:
        q = db.query(Patient).order_by(Patient.FName)

    if search:
        q = q.filter(
            (Patient.FName.ilike(f"%{search}%")) |
            (Patient.LName.ilike(f"%{search}%")) |
            (Patient.contact_No.ilike(f"%{search}%"))
        )
    pts = q.limit(30).all()
    return jsonify([{
        "patient_Id":  p.patient_Id,
        "FName":       p.FName,
        "LName":       p.LName,
        "contact_No":  p.contact_No or "",
        "blood_group": p.blood_group or ""
    } for p in pts])


# ── Patient detail (for bill autofill) ───────────────────────────────────────
@receptionist_bp.route("/api/patient-detail/<int:pid>")
def api_patient_detail(pid):
    # Returns full patient info + their completed appointments for bill autofill
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403
    db = next(get_db())
    p  = db.query(Patient).filter(Patient.patient_Id == pid).first()
    if not p:
        return jsonify({"detail": "Not found"}), 404

    # Only show Completed appointments (doctor has examined & treated)
    # Checked-In = still waiting; must be Completed before billing
    appts = db.query(Appointment, Doctor)        .join(Doctor, Doctor.doct_Id == Appointment.doct_Id)        .filter(
            Appointment.patient_Id == pid,
            Appointment.appointment_status == "Completed"
        )        .order_by(Appointment.appointment_Date.desc())        .limit(20).all()

    return jsonify({
        "patient_Id":  p.patient_Id,
        "name":        f"{p.FName} {p.LName}",
        "FName":       p.FName,
        "LName":       p.LName,
        "contact_No":  p.contact_No or "",
        "blood_group": p.blood_group or "",
        "email":       p.email or "",
        "appointments": [{
            "appointment_Id":   a.appointment_Id,
            "label":            f"APT-{str(a.appointment_Id).zfill(4)} | {a.appointment_Date} | Dr. {d.FName} {d.LName} | {a.appointment_status}",
            "appointment_Date": str(a.appointment_Date),
            "doctor_name":      f"Dr. {d.FName} {d.LName}",
            "status":           a.appointment_status,
        } for a, d in appts]
    })


# ── Dashboard extra stats for receptionist charts ────────────────────────────
@receptionist_bp.route("/api/dashboard-extra")
def api_dashboard_extra():
    # Returns: dept-wise appointment counts, hourly distribution, weekly revenue
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    db    = next(get_db())
    today = dt.date.today()
    week_start = today - dt.timedelta(days=today.weekday())

    # Appointments by department (last 30 days)
    thirty_ago = today - dt.timedelta(days=29)
    dept_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))        .outerjoin(Doctor,      Doctor.dept_Id      == Department.dept_Id)        .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)        .filter(Appointment.appointment_Date >= thirty_ago)        .group_by(Department.dept_Name)        .order_by(func.count(Appointment.appointment_Id).desc())        .all()

    # Weekly appointments (Mon–today)
    weekly_labels, weekly_data = [], []
    for i in range(7):
        d   = week_start + dt.timedelta(days=i)
        cnt = db.query(func.count(Appointment.appointment_Id))                .filter(Appointment.appointment_Date == d).scalar() or 0
        weekly_labels.append(d.strftime("%a"))
        weekly_data.append(cnt)

    # Today's check-in by hour (for timeline chart)
    hour_data = [0] * 24
    checked_today = db.query(Appointment)        .filter(Appointment.appointment_Date == today,
                Appointment.slot_time != None).all()
    for a in checked_today:
        if a.slot_time:
            h = a.slot_time.hour if hasattr(a.slot_time, 'hour') else int(str(a.slot_time).split(':')[0])
            if 0 <= h < 24:
                hour_data[h] += 1

    # Bills collected this week
    bills_this_week = db.query(func.coalesce(func.sum(Bill.amount_paid), 0))        .filter(Bill.created_at >= week_start).scalar() or 0

    return jsonify({
        "dept_labels":    [r[0] for r in dept_rows],
        "dept_counts":    [r[1] for r in dept_rows],
        "weekly_labels":  weekly_labels,
        "weekly_data":    weekly_data,
        "hour_labels":    [f"{h}:00" for h in range(8, 20)],
        "hour_data":      hour_data[8:20],
        "bills_week":     float(bills_this_week),
    })

# ══════════════════════════════════════════════════════════════════════════════
#  API — Appointments by patient (for bill dropdown)
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/appointments-by-patient/<int:pid>")
def api_appts_by_patient(pid):
    g = _guard()
    if g: return jsonify({"detail":"Forbidden"}), 403
    db    = next(get_db())
    appts = db.query(Appointment)\
              .filter(Appointment.patient_Id == pid,
                      Appointment.appointment_status == "Completed")\
              .order_by(Appointment.appointment_Date.desc()).limit(20).all()
    return jsonify([{
        "appointment_Id"  : a.appointment_Id,
        "appointment_date": str(a.appointment_Date),
        "appointment_status": a.appointment_status,
    } for a in appts])

# ══════════════════════════════════════════════════════════════════════════════
#  API — Generate bill (receptionist)
# ══════════════════════════════════════════════════════════════════════════════
@receptionist_bp.route("/api/generate-bill", methods=["POST"])
def generate_bill():
    db = next(get_db())

    data = request.get_json()

    patient_id = data.get("patient_id")
    appointment_id = data.get("appointment_id")
    items = data.get("items", [])

    if not appointment_id:
        return jsonify({"error": "OPID is required"}), 400

    appt = db.query(Appointment).filter(
        Appointment.appointment_Id == appointment_id,
        Appointment.patient_Id == patient_id
    ).first()

    if not appt:
        return jsonify({"error": "Invalid OPID for selected patient"}), 400

    # ── Duplicate bill guard: block if bill already exists for this OPID ──────
    existing_bill = db.query(Bill).filter(Bill.appointment_Id == appointment_id).first()
    if existing_bill:
        already_paid = existing_bill.status == "Paid"
        return jsonify({
            "error": "DUPLICATE_BILL",
            "message": f"A bill (BL-{str(existing_bill.bill_id).zfill(4)}) already exists for this appointment — status: {existing_bill.status}.",
            "bill_id": existing_bill.bill_id,
            "bill_status": existing_bill.status,
            "already_paid": already_paid
        }), 409

    total_amount = 0
    bill_items_to_add = []

    # ================= PROCESS ITEMS =================
    for item in items:

        name = item.get("name")
        treatment_id = item.get("treatment_id")
        input_cost = float(item.get("cost", 0))

        # Skip invalid rows
        if not treatment_id and (not name or name.lower() == "select treatment"):
            continue

        # Force integer or null
        try:
            treatment_id = int(treatment_id) if treatment_id else None
        except Exception:
            treatment_id = None

        # CASE: CONSULTATION
        if name and "consult" in name.lower():

            if appt:
                # doctor-specific fee
                fee = db.query(FeeMaster).filter(
                    FeeMaster.fee_type == "consultation",
                    FeeMaster.doct_Id == appt.doct_Id,
                    FeeMaster.is_active == True
                ).first()

                # fallback default
                if not fee:
                    fee = db.query(FeeMaster).filter(
                        FeeMaster.fee_type == "consultation",
                        FeeMaster.doct_Id == None,
                        FeeMaster.is_active == True
                    ).first()

                actual_cost = fee.amount if fee else input_cost
            else:
                actual_cost = input_cost

        # 🔥 CASE 3: CUSTOM ITEM (medicine/manual)
        else:
            actual_cost = input_cost

        total_amount += actual_cost

        bill_items_to_add.append({
            "name": name,
            "treatment_id": treatment_id,
            "amount": actual_cost
        })

    # ================= CREATE BILL =================
    bill = Bill(
        patient_Id=patient_id,
        appointment_Id=appointment_id,
        total_amount=total_amount,
        amount_paid=0,
        balance=total_amount,
        status="Pending",
        created_by=session.get("user_id"),
        created_at=datetime.now()
    )

    db.add(bill)
    db.flush()  # get bill_id before commit

    # ================= SAVE BILL ITEMS =================
    for item in bill_items_to_add:
        db.add(BillItem(
            bill_id=bill.bill_id,
            item_name=item["name"],
            treatment_id=item["treatment_id"],
            amount=item["amount"]
        ))

    db.commit()

    return jsonify({
        "message": "Bill generated successfully",
        "bill_id": bill.bill_id,
        "total_amount": float(total_amount)
    })

@receptionist_bp.route("/api/doctors-by-dept/<int:dept_id>")
def api_doctors_by_dept(dept_id):
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    # Optional date param — flag doctors on approved leave for that date
    date_str = request.args.get("date", "")
    selected_date = None
    if date_str:
        try:
            selected_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            pass

    doctors = db.query(Doctor)\
        .filter(Doctor.dept_Id == dept_id)\
        .order_by(Doctor.FName).all()

    on_leave_ids = set()
    if selected_date:
        leaves = db.query(DoctorLeave).filter(
            DoctorLeave.leave_date == selected_date,
            DoctorLeave.status == "Approved"
        ).all()
        on_leave_ids = {lv.doctor_id for lv in leaves}

    return jsonify([
        {
            "doct_Id": d.doct_Id,
            "FName": d.FName,
            "LName": d.LName,
            "on_leave": d.doct_Id in on_leave_ids
        }
        for d in doctors
    ])

    

@receptionist_bp.route("/billing")
def billing_page():
    g = _guard()
    if g: return g
    return render_template("receptionist/billing.html")

# ══════════════════════════════════════════════════════════════════════════════
#  API — Treatment-linked bills (OPID tracked, from doctor completions)
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/treatment-bills")
def api_treatment_bills():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    page     = int(request.args.get("page", 1))
    per_page = PAGINATION["billing"]
    search   = request.args.get("search", "").strip()
    status   = request.args.get("status", "").strip()
    db       = next(get_db())

    q = db.query(Bill, Patient, Appointment)\
          .join(Patient, Patient.patient_Id == Bill.patient_Id)\
          .outerjoin(Appointment, Appointment.appointment_Id == Bill.appointment_Id)

    if search:
        q = q.filter(
            (Patient.FName.ilike(f"%{search}%")) |
            (Patient.LName.ilike(f"%{search}%"))
        )
    if status:
        q = q.filter(Bill.status == status)

    total = q.count()
    rows  = q.order_by(Bill.created_at.desc()).offset((page-1)*per_page).limit(per_page).all()

    items = [{
        "bill_id"        : b.bill_id,
        "opid"           : f"APT-{str(a.appointment_Id).zfill(4)}" if a else "—",
        "appointment_id" : a.appointment_Id if a else None,
        "patient_name"   : f"{p.FName} {p.LName}",
        "patient_id"     : p.patient_Id,
        "treatment"      : b.description or "—",
        "total_amount"   : b.total_amount or 0,
        "amount_paid"    : b.amount_paid or 0,
        "balance"        : b.balance or 0,
        "status"         : b.status,
        "appt_date"      : str(a.appointment_Date) if a and a.appointment_Date else "—",
        "created_at"     : str(b.created_at),
    } for b, p, a in rows]

    return jsonify({"items": items, "total": total,
                    "total_pages": math.ceil(total / per_page) or 1})


# ══════════════════════════════════════════════════════════════════════════════
#  API — Record payment against a treatment bill
# ══════════════════════════════════════════════════════════════════════════════

@receptionist_bp.route("/api/treatment-bills/<int:bid>/pay", methods=["POST"])
def api_pay_treatment_bill(bid):
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    body   = request.get_json() or {}
    db     = next(get_db())
    bill   = db.query(Bill).filter(Bill.bill_id == bid).first()
    if not bill:
        return jsonify({"detail": "Bill not found"}), 404

    amount = float(body.get("amount", 0))
    if amount <= 0:
        return jsonify({"detail": "Invalid amount"}), 400

    method = body.get("payment_method", "Cash")

    bill.amount_paid = (bill.amount_paid or 0) + amount
    bill.balance     = max(0, (bill.total_amount or 0) - bill.amount_paid)
    bill.status      = "Paid" if bill.balance <= 0 else "Partial"
    bill.notes = body.get("prescription")

    # Always create a Payment record with an auto-generated unique TXN ID
    payment = Payment(
        bill_id=bill.bill_id,
        amount=amount,
        payment_method=method,
        transaction_id=generate_txn_id(method),
        payment_status="Completed",
        paid_at=datetime.now()
    )
    db.add(payment)
    db.commit()

    _log(db, "PAYMENT_RECORDED",
         entity=f"BL-{str(bid).zfill(4)}",
         detail=f"₹{amount} paid via {method} — balance ₹{bill.balance}")
    return jsonify({"ok": True, "new_status": bill.status, "balance": bill.balance})



@receptionist_bp.route("/api/billing")
def api_billing():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    page   = int(request.args.get("page", 1))
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "").strip()
    per_page = PAGINATION["billing"]

    db = next(get_db())

    q = db.query(Bill, Patient)\
          .join(Patient, Patient.patient_Id == Bill.patient_Id)

    if search:
        q = q.filter(
            (Patient.FName.ilike(f"%{search}%")) |
            (Patient.LName.ilike(f"%{search}%"))
        )

    if status:
        q = q.filter(Bill.status == status)

    total = q.count()
    rows  = q.order_by(Bill.created_at.desc())\
             .offset((page-1)*per_page)\
             .limit(per_page).all()

    items = [{
        "bill_id": b.bill_id,
        "patient_name": f"{p.FName} {p.LName}",
        "total_amount": b.total_amount or 0,
        "amount_paid": b.amount_paid or 0,
        "balance": b.balance or 0,
        "status": b.status,
        "created_at": str(b.created_at),
    } for b, p in rows]

    return jsonify({
        "items": items,
        "total": total,
        "total_pages": math.ceil(total / per_page) or 1
    })


@receptionist_bp.route("/api/billing/<int:bid>")
def api_get_bill(bid):
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db   = next(get_db())
    bill = db.query(Bill, Patient)\
             .join(Patient, Patient.patient_Id == Bill.patient_Id)\
             .filter(Bill.bill_id == bid).first()

    if not bill:
        return jsonify({"detail": "Bill not found"}), 404

    b, p = bill

    return jsonify({
        "bill_id": b.bill_id,
        "patient_name": f"{p.FName} {p.LName}",
        "total_amount": b.total_amount or 0,
        "amount_paid": b.amount_paid or 0,
        "balance": b.balance or 0,
        "status": b.status,
        "created_at": str(b.created_at),
    })

@receptionist_bp.route("/api/treatment-bills/<int:bid>")
def get_treatment_bill(bid):
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    result = db.query(Bill, Patient)\
        .join(Patient, Patient.patient_Id == Bill.patient_Id)\
        .filter(Bill.bill_id == bid).first()

    if not result:
        return jsonify({"detail": "Bill not found"}), 404

    b, p = result

    return jsonify({
        "bill_id": b.bill_id,
        "patient_name": f"{p.FName} {p.LName}",
        "treatment": b.description,
        "total_amount": b.total_amount or 0,
        "amount_paid": b.amount_paid or 0,
        "balance": b.balance or 0,
        "status": b.status,
        "created_at": str(b.created_at),
    })

@receptionist_bp.route('/api/treatments-by-opid/<int:opid>')
def get_treatments_by_opid(opid):
    try:
        db = next(get_db())

        bills = db.execute(text("""
            SELECT 
                b.description AS name,
                b.total_amount AS cost,
                b.status
            FROM bills b
            WHERE b."appointment_Id" = :opid
              AND b.status IN ('Pending','Partial')
        """), {"opid": opid}).fetchall()

        return jsonify([dict(row._mapping) for row in bills])

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@receptionist_bp.route("/api/get-appointment/<int:opid>")
def get_appointment_by_opid(opid):
    db = next(get_db())

    result = db.query(Appointment, Patient)\
        .join(Patient)\
        .filter(Appointment.appointment_Id == opid)\
        .first()

    if not result:
        return jsonify({"error": "Invalid OPID"}), 404

    a, p = result

    return jsonify({
        "appointment_Id": a.appointment_Id,
        "patient_Id": p.patient_Id,
        "patient_name": f"{p.FName} {p.LName}"
    })



@receptionist_bp.route("/api/create-order", methods=["POST"])
def create_order():
    """Create a Razorpay order for UPI/online payment.
    Falls back to a simulated order if Razorpay keys are not configured."""
    try:
       
        amount = int(float(request.json.get("amount", 0)) * 100)
        if amount <= 0:
            return jsonify({"error": "Invalid amount"}), 400
        client = razorpay.Client(auth=("rzp_test_Sm5eHG74DOqk8c", "n1Umlm6ZC1zfAISSF6g0E4h0"))
        order = client.order.create({"amount": amount, "currency": "INR", "payment_capture": 1})
        return jsonify(order)
    except Exception as e:
        # Fallback: return a simulated order so the UI doesn't crash
        print(f"[Razorpay WARNING] {e} — using simulated order")
        amount = int(float(request.json.get("amount", 0)) * 100)
        return jsonify({
            "id": "order_sim_" + uuid.uuid4().hex[:12],
            "amount": amount,
            "currency": "INR",
            "status": "created",
            "_simulated": True
        })

@receptionist_bp.route("/api/verify-payment", methods=["POST"])
def verify_payment():
    data = request.get_json()

    bill_id = data.get("bill_id")
    payment_id = data.get("razorpay_payment_id")

    db = next(get_db())

    bill = db.query(Bill).filter(Bill.bill_id == bill_id).first()

    if not bill:
        return jsonify({"error": "Bill not found"}), 404

    # ── Duplicate payment guard ───────────────────────────────────────
    if bill.status == "Paid":
        return jsonify({"error": "ALREADY_PAID", "message": "This bill has already been paid."}), 409

    existing_payment = db.query(Payment).filter(Payment.bill_id == bill_id).first()
    if existing_payment:
        return jsonify({"error": "ALREADY_PAID", "message": "A payment record already exists for this bill."}), 409

    # Update bill
    bill.status = "Paid"
    bill.amount_paid = bill.total_amount
    bill.balance = 0

    # INSERT PAYMENT RECORD — use razorpay payment_id as transaction_id
    txn_prefix = payment_id if payment_id and len(payment_id) > 5 else generate_txn_id("UPI")
    payment = Payment(
        bill_id=bill_id,
        amount=bill.total_amount,
        payment_method="UPI",
        transaction_id=txn_prefix,
        payment_status="Completed",
        paid_at=datetime.now()
    )

    db.add(payment)
    db.commit()

    return jsonify({"status": "Payment Verified", "transaction_id": txn_prefix})


@receptionist_bp.route("/api/complete-cash-payment", methods=["POST"])
def complete_cash_payment():
    data = request.get_json()

    bill_id = data.get("bill_id")
    amount = data.get("amount")

    db = next(get_db())

    bill = db.query(Bill).filter(Bill.bill_id == bill_id).first()

    if not bill:
        return jsonify({"error": "Bill not found"}), 404

    # ── Duplicate payment guard ───────────────────────────────────────
    if bill.status == "Paid":
        return jsonify({"error": "ALREADY_PAID", "message": "This bill has already been paid."}), 409

    existing_payment = db.query(Payment).filter(Payment.bill_id == bill_id).first()
    if existing_payment:
        return jsonify({"error": "ALREADY_PAID", "message": "A payment record already exists for this bill."}), 409

    # Update bill
    bill.status = "Paid"
    bill.amount_paid = amount
    bill.balance = 0

    # INSERT PAYMENT RECORD
    payment = Payment(
        bill_id=bill_id,
        amount=amount,
        payment_method="Cash",
        transaction_id=generate_txn_id("Cash"),
        payment_status="Completed",
        paid_at=datetime.now()
    )

    db.add(payment)

    db.commit()

    return jsonify({"status": "Cash Payment Successful"})

@receptionist_bp.route("/api/completed-opds")
def completed_opds():
    db = next(get_db())

    rows = db.query(Appointment, Patient)\
        .join(Patient)\
        .filter(Appointment.appointment_status == "Completed")\
        .all()

    return jsonify([{
        "patient_Id": p.patient_Id,
        "patient_name": f"{p.FName} {p.LName}"
    } for a,p in rows])

@receptionist_bp.route("/api/opds-by-patient/<int:pid>")
def opds_by_patient(pid):
    db = next(get_db())

    appts = db.query(Appointment)\
        .filter(Appointment.patient_Id == pid,
                Appointment.appointment_status=="Completed")\
        .all()

    return jsonify([{
        "appointment_Id": a.appointment_Id
    } for a in appts])


@receptionist_bp.route("/api/consultation/<int:opid>")
def consultation(opid):
    db = next(get_db())

    appt = db.query(Appointment)\
        .filter(Appointment.appointment_Id == opid)\
        .first()

    if not appt:
        return jsonify({"error": "Appointment not found"}), 404

    # 🔥 FIRST try doctor-specific fee
    fee = db.query(FeeMaster).filter(
        FeeMaster.fee_type == "consultation",
        FeeMaster.doct_Id == appt.doct_Id,
        FeeMaster.is_active == True
    ).first()

    # 🔥 fallback to default consultation fee
    if not fee:
        fee = db.query(FeeMaster).filter(
            FeeMaster.fee_type == "consultation",
            FeeMaster.doct_Id == None,
            FeeMaster.is_active == True
        ).first()

    return jsonify({
        "name": "Consultation",
        "cost": fee.amount if fee else 0
    })

@receptionist_bp.route("/api/all-treatments")
def get_all_treatments():
    g = _guard()
    if g: return jsonify([]), 403
    db = next(get_db())
    try:
        treatments = db.query(TreatmentCatalogue).order_by(TreatmentCatalogue.treatment_name).all()
        return jsonify([
            {
                "name": t.treatment_name,
                "cost": float(t.default_cost) if t.default_cost else 0,
                "treatment_id": t.treatment_id,
                "category": t.category or ""
            }
            for t in treatments
        ])
    except Exception as e:
        print(f"[all-treatments ERROR] {e}")
        return jsonify([]), 500