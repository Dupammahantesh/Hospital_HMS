from flask import Blueprint, render_template, request, session, redirect, jsonify
from database import get_db
from models import Patient, Appointment, Bill, MedicalRecord, Doctor, Department, AuditLog, DoctorLeave
import datetime

patient_bp = Blueprint("patient", __name__, url_prefix="/patient")

# ── Auth guard ─────────────────────────
def _guard():
    if session.get("role") != "Patient":
        return redirect("/login")
    return None

def _patient_id():
    pid = session.get("entity_id")
    print("PATIENT ID:", pid)   # 👈 ADD THIS
    return pid

# ── Pages ─────────────────────────

@patient_bp.route("/profile")
def profile():
    g = _guard()
    if g: return g
    return render_template("patient/profile.html")


@patient_bp.route("/appointments")
def appointments():
    g = _guard()
    if g: return g
    return render_template("patient/my_appointments.html")


@patient_bp.route("/bills")
def bills():
    g = _guard()
    if g: return g
    return render_template("patient/my_bills.html")


@patient_bp.route("/treatments")
def treatments():
    g = _guard()
    if g: return g
    return render_template("patient/view_treatments.html")


# ── API PROFILE ─────────────────────────

@patient_bp.route("/api/profile")
def api_profile():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())
    p = db.query(Patient).filter(Patient.patient_Id == _patient_id()).first()

    if not p:
        return jsonify({"detail": "Not found"}), 404

    return jsonify({
        "FName": p.FName,
        "LName": p.LName,
        "contact_No": p.contact_No,
        "Date_Of_Birth": p.Date_Of_Birth.strftime("%Y-%m-%d") if p.Date_Of_Birth else None,
        "Address": p.pt_Address,
        "Gender": p.Gender
    })

@patient_bp.route("/api/profile", methods=["PUT"])
def update_profile():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    data = request.get_json()
    db = next(get_db())

    p = db.query(Patient).filter(
        Patient.patient_Id == _patient_id()
    ).first()

    if not p:
        return jsonify({"detail": "Not found"}), 404

    # ✅ Update fields
    p.FName = data.get("fname", p.FName)
    p.LName = data.get("lname", p.LName)
    p.contact_No = data.get("phone", p.contact_No)
    p.pt_Address = data.get("address", p.pt_Address)
    p.Gender = data.get("gender", p.Gender)

    if data.get("dob"):
        p.Date_Of_Birth = datetime.datetime.strptime(
            data.get("dob"), "%Y-%m-%d"
        ).date()

    db.commit()

    return jsonify({"ok": True})

# ── API APPOINTMENTS ─────────────────────────

@patient_bp.route("/api/appointments")
def api_appointments():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())
    tab = request.args.get("tab", "All")

    today = datetime.date.today()

    appts = db.query(Appointment).filter(
        Appointment.patient_Id == _patient_id()
    ).all()

    data = []

    for a in appts:
        date = a.appointment_Date
        status = (a.appointment_status or "").strip().lower()

        print("Checking:", date, status, "TAB:", tab)

        if tab == "Upcoming":
            if not (date and date >= today and status == "scheduled"):
                continue

        elif tab == "Past":
            if not (date and date < today):
                continue

        elif tab == "Cancelled":
            if status != "cancelled":
                continue

        print("REQUEST DATA:", data)

        data.append({
            "appointment_id": a.appointment_Id,
            "date": date.strftime("%Y-%m-%d") if date else None,
            "status": status,
            "reason": a.reason
    })

    return jsonify(data)

@patient_bp.route("/api/appointments", methods=["POST"])
def create_appointment():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    data = request.get_json()
    db = next(get_db())
    print("REQUEST DATA:", data)
    new_appt = Appointment(
        patient_Id=_patient_id(),
        doct_Id=int(data.get("doct_id")),   # ✅ FIX

        reason=data.get("reason"),
        appointment_Date=datetime.datetime.strptime(
            data.get("appointment_date"), "%Y-%m-%d"
        ).date(),

        slot_time = datetime.datetime.strptime(
            data.get("appointment_time"), "%H:%M"
        ).time(),

        appointment_status="Scheduled",
        mode_of_appointment=data.get("mode_of_appointment")
    )

    db.add(new_appt)
    db.commit()

    return jsonify({"message": "Appointment booked successfully"})


@patient_bp.route("/api/departments")
def api_departments():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    depts = db.query(Department).all()

    return jsonify([
        {"dept_Id": d.dept_Id, "dept_Name": d.dept_Name}
        for d in depts
    ])

@patient_bp.route("/api/doctors/<int:dept_id>")
def api_doctors(dept_id):
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    # Accept optional date param to flag doctors on approved leave
    date_str = request.args.get("date", "")
    selected_date = None
    if date_str:
        try:
            selected_date = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            pass

    doctors = db.query(Doctor).filter(Doctor.dept_Id == dept_id).all()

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
        } for d in doctors
    ])

@patient_bp.route("/api/slots")
def api_slots():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    doctor_id = int(request.args.get("doctor_id"))
    date = datetime.datetime.strptime(
        request.args.get("date"), "%Y-%m-%d"
    ).date()

    db = next(get_db())

    all_slots = [
        f"{h:02d}:{m:02d}"
        for h in range(10, 18) if h != 13          # skip 1 pm–2 pm lunch break
        for m in range(0, 60, 20)                   # every 20 minutes
    ]

    booked = db.query(Appointment).filter(
        Appointment.doct_Id == doctor_id,
        Appointment.appointment_Date == date
    ).all()

    booked_times = [
        a.slot_time.strftime("%H:%M")
        for a in booked if a.slot_time
    ]

    return jsonify({
        "slots": [
            {"time": s, "taken": s in booked_times}
            for s in all_slots
        ]
    })

# ── API BILLS ─────────────────────────

@patient_bp.route("/api/bills")
def api_bills():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    bills = db.query(Bill).filter(
        Bill.patient_Id == _patient_id()
    ).all()

    data = []
    for b in bills:
        data.append({
            "bill_id": b.bill_id,
            "type": b.bill_type,
            "total": b.total_amount,
            "paid": b.amount_paid,
            "balance": b.balance,
            "status": b.status,
            "date": b.created_at.strftime("%Y-%m-%d") if b.created_at else None
        })

    return jsonify(data)


# ── API TREATMENTS ─────────────────────────

@patient_bp.route("/api/treatments")
def api_treatments():
    g = _guard()
    if g: return jsonify({"detail": "Forbidden"}), 403

    db = next(get_db())

    records = db.query(MedicalRecord).filter(
        MedicalRecord.patient_Id == _patient_id()
    ).all()

    data = []
    for r in records:
        data.append({
            "date": r.visit_Date.strftime("%Y-%m-%d") if r.visit_Date else None,
            "diagnosis": r.diagnosis,
            "treatment": r.treatment,
            "prescription": r.prescription
        })

    return jsonify(data)

