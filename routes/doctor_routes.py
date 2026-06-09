from flask import Blueprint, render_template, request, session, redirect, jsonify
from database import get_db
from models import Doctor, User, Department, Appointment, Patient, MedicalRecord, TreatmentCatalogue, Bill, AuditLog, DoctorLeave
from datetime import date, datetime, timedelta
from sqlalchemy import func

doctor_bp = Blueprint("doctor", __name__, url_prefix="")

# ── Auth guard ─────────────────────────────────────────────────────────────────
def _guard():
    if session.get("role", "").lower() != "doctor":
        return jsonify({"detail": "Unauthorized"}), 401
    return None


# ══════════════════════════════════════════════════════════════════════════════
# PAGES
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/doctor/appointments")
def appointments_page():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    return render_template("doctor/appointments.html")


@doctor_bp.route("/doctor/calendar")
def doctor_calendar():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    return render_template("doctor/calendar.html")


@doctor_bp.route("/doctor/patient-history")
def patient_history():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    return render_template("doctor/patient_history.html")


@doctor_bp.route("/doctor/add-treatment")
def add_treatment():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    return render_template("doctor/add_treatment.html")


@doctor_bp.route("/doctor/profile")
def doctor_profile():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    print("PROFILE SESSION:", dict(session))
    return render_template("doctor/profile.html")

@doctor_bp.route("/api/doctor/profile", methods=["GET", "PUT"])
def api_doctor_profile():
    g = _guard()
    if g:
        return g

    db = next(get_db())
    did = session.get("entity_id")

    # ─────── UPDATE PROFILE ───────
    if request.method == "PUT":
        body = request.get_json()

        doc = db.query(Doctor).filter(Doctor.doct_Id == did).first()

        if not doc:
            return jsonify({"error": "Doctor not found"}), 404

        # UPDATE FIELDS
        doc.FName = body.get("fname", doc.FName)
        doc.LName = body.get("lname", doc.LName)
        doc.contact_No = body.get("contact_no", doc.contact_No)
        doc.office_No = body.get("office_no", doc.office_No)

        db.commit()

        return jsonify({"message": "Profile updated successfully"})

    # ─────── GET PROFILE ───────
    result = db.query(Doctor, Department, User)\
        .join(Department, Doctor.dept_Id == Department.dept_Id)\
        .join(User, Doctor.User_ID == User.User_ID)\
        .filter(Doctor.doct_Id == did)\
        .first()

    if not result:
        return jsonify({"error": "Doctor not found"}), 404

    doc, dept, user = result

    return jsonify({
        "doctor_id": doc.doct_Id,
        "first_name": doc.FName,
        "last_name": doc.LName,
        "gender": doc.Gender,
        "contact": doc.contact_No,
        "email": user.Email,
        "department": dept.dept_Name,
        "office_no": doc.office_No,
        "experience": doc.experience_years
    })

# ══════════════════════════════════════════════════════════════════════════════
# API ── APPOINTMENTS
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/api/doctor/appointments")
def api_doctor_appointments():
    g = _guard()
    if g:
        return g

    db  = next(get_db())
    did = session.get("entity_id")

    tab      = request.args.get("tab",    "today").strip().lower()
    search   = request.args.get("search", "").strip().lower()
    date_str = request.args.get("date")
    today    = datetime.today().date()

    query = (
        db.query(Appointment, Patient)
          .outerjoin(Patient, Patient.patient_Id == Appointment.patient_Id)
          .filter(Appointment.doct_Id == did)
    )

    if tab == "today":
        query = query.filter(
            Appointment.appointment_Date == today,
            Appointment.appointment_status == "Checked-In"   # 🔥 IMPORTANT
        )
    elif tab == "upcoming":
        query = query.filter(Appointment.appointment_Date > today)
    elif tab == "past":
        query = query.filter(Appointment.appointment_Date < today)
    elif tab == "checked_in":
        query = query.filter(Appointment.appointment_status == "Checked-In")

    if date_str:
        try:
            selected_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            query = query.filter(Appointment.appointment_Date == selected_date)
        except Exception:
            pass

    appointments = query.order_by(Appointment.appointment_Date.desc()).all()

    data = []
    for appt, patient in appointments:
        patient_name = (
            f"{patient.FName} {patient.LName}" if patient else "Unknown"
        )
        if search and search not in patient_name.lower():
            continue
        data.append({
            "appointment_Id":     appt.appointment_Id,
            "patient_Id":         appt.patient_Id,
            "patient_name":       patient_name,
            "appointment_date":   str(appt.appointment_Date),
            "appointment_time":   getattr(appt, "appointment_Time", ""),
            "appointment_status": appt.appointment_status,
            "reason":             appt.reason,
        })

    return jsonify({"items": data, "total": len(data), "total_pages": 1})

# ── NEW: Doctor chart — appointments per day (last 7 days) ─────────────
@doctor_bp.route("/api/doctor/appt-trend")
def api_doctor_appt_trend():
    g = _guard()
    if g: return g

    import datetime as dt
    db  = next(get_db())
    did = session.get("entity_id")
    today = dt.date.today()

    labels, values = [], []
    for i in range(6, -1, -1):
        d = today - dt.timedelta(days=i)
        cnt = db.query(func.count(Appointment.appointment_Id))\
            .filter(
                Appointment.doct_Id == did,
                Appointment.appointment_Date == d
            ).scalar() or 0
        labels.append(d.strftime("%a %d"))
        values.append(cnt)

    return jsonify({"labels": labels, "values": values})


# ── NEW: Doctor chart — treatment distribution ──────────────────────────
@doctor_bp.route("/api/doctor/treatment-dist")
def api_doctor_treatment_dist():
    g = _guard()
    if g: return g

    db  = next(get_db())
    did = session.get("entity_id")

    from models import TreatmentCatalogue, MedicalRecord
    rows = db.query(
        TreatmentCatalogue.category,
        func.count(TreatmentCatalogue.treatment_id)
    ).join(
        MedicalRecord,
        func.lower(MedicalRecord.treatment).contains(
            func.lower(TreatmentCatalogue.treatment_name)
        )
    ).filter(
        MedicalRecord.doct_Id == did
    ).group_by(TreatmentCatalogue.category).all()

    # Fallback: count from treatment_catalogue for this doctor's dept
    if not rows:
        from models import Doctor as DoctorModel
        doc = db.query(DoctorModel).filter(DoctorModel.doct_Id == did).first()
        if doc:
            rows = db.query(
                TreatmentCatalogue.category,
                func.count(TreatmentCatalogue.treatment_id)
            ).filter(
                TreatmentCatalogue.dept_id == doc.dept_Id
            ).group_by(TreatmentCatalogue.category).all()

    if not rows:
        return jsonify({"labels": [], "values": []})

    return jsonify({
        "labels": [r[0] or "General" for r in rows],
        "values": [r[1] for r in rows]
    })

# ── Single appointment detail ──────────────────────────────────────────────────

@doctor_bp.route("/api/doctor/appointment/<int:appt_id>")
def get_appointment_detail(appt_id):
    g = _guard()
    if g:
        return g

    db = next(get_db())

    result = (
        db.query(Appointment, Patient)
          .outerjoin(Patient, Patient.patient_Id == Appointment.patient_Id)
          .filter(
              Appointment.appointment_Id == appt_id,
              Appointment.doct_Id == session.get("entity_id"),
          )
          .first()
    )

    if not result:
        return jsonify({"error": "Appointment not found"}), 404

    appt, patient = result
    patient_name  = (
        f"{patient.FName} {patient.LName}" if patient else "Unknown"
    )

    return jsonify({
        "appointment_Id": appt.appointment_Id,
        "patient_id":     appt.patient_Id,
        "patient_name":   patient_name,
        "date":           str(appt.appointment_Date),
        "time":           getattr(appt, "appointment_Time", ""),
        "reason":         appt.reason,
        "status":         appt.appointment_status,
        "token_no":       appt.token_no,
    })

@doctor_bp.route("/api/doctor/patient-history/<int:patient_id>")
def api_patient_history(patient_id):
    g = _guard()
    if g:
        return g

    db = next(get_db())
    did = session.get("entity_id")

    page = int(request.args.get("page", 1))
    per_page = 5

    query = (
        db.query(MedicalRecord, Doctor)
        .join(Doctor, MedicalRecord.doct_Id == Doctor.doct_Id)
        .filter(
            MedicalRecord.patient_Id == patient_id,
            MedicalRecord.doct_Id == did
        )
    )

    total = query.count()

    records = (
        query.order_by(MedicalRecord.visit_Date.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    data = []

    for r, d in records:
        data.append({
            "visit_Date": r.visit_Date.strftime("%Y-%m-%d") if r.visit_Date else None,
            "doctor_name": f"{d.FName} {d.LName}",
            "diagnosis": r.diagnosis,
            "treatment": r.treatment
        })

    return jsonify({
        "total": total,
        "total_pages": (total + per_page - 1) // per_page,
        "items": data
    })
# ══ ADD TREATMENT TO CATALOGUE ══
@doctor_bp.route("/api/doctor/treatments/add", methods=["POST"])
def add_treatment_catalogue():
    g = _guard()
    if g:
        return g

    db   = next(get_db())
    body = request.get_json(silent=True) or {}

    name = (body.get("treatment_name") or "").strip()
    if not name:
        return jsonify({"error": "treatment_name is required"}), 400

    # Check for duplicate
    existing = db.query(TreatmentCatalogue).filter(
        TreatmentCatalogue.treatment_name.ilike(name)
    ).first()
    if existing:
        return jsonify({"error": f'Treatment "{name}" already exists', "treatment_id": existing.treatment_id}), 409

    # Get doctor's dept_id to associate
    from models import Doctor
    did = session.get("entity_id")
    doc = db.query(Doctor).filter(Doctor.doct_Id == did).first()

    new_t = TreatmentCatalogue(
        treatment_name = name,
        category       = (body.get("category") or "").strip() or None,
        default_cost   = _float(body.get("default_cost")),
        dept_id        = doc.dept_Id if doc else None,
    )
    db.add(new_t)
    db.commit()
    db.refresh(new_t)

    return jsonify({
        "message":      "Treatment added to catalogue",
        "treatment_id": new_t.treatment_id,
        "treatment_name": new_t.treatment_name,
    }), 201


# ══ MARK NO-SHOW — called by scheduler or manually ══
@doctor_bp.route("/api/doctor/mark-no-shows", methods=["POST"])
def mark_no_shows():
    """
    Mark appointments as No-Show if:
    - appointment_Date < today  AND  status == 'Scheduled'
    OR
    - appointment is today, appointment_Time <= now - 15 min, status == 'Scheduled'
    """
    

    # Allow scheduler (no session) or doctor
    role = session.get("role", "").lower()
    if role not in ("doctor", "admin", ""):
        return jsonify({"detail": "Unauthorized"}), 401

    db    = next(get_db())
    today = date.today()
    now   = datetime.now()
    cutoff_time = now - timedelta(minutes=15)

    updated = 0

    # 1. Past-date appointments still Scheduled → No-Show
    past_appts = (
        db.query(Appointment)
          .filter(
              Appointment.appointment_Date < today,
              Appointment.appointment_status == "Scheduled"
          )
          .all()
    )
    for appt in past_appts:
        appt.appointment_status = "No-Show"
        updated += 1

    # 2. Today's appointments past 15-min window still Scheduled → No-Show
    today_appts = (
        db.query(Appointment)
          .filter(
              Appointment.appointment_Date == today,
              Appointment.appointment_status == "Scheduled"
          )
          .all()
    )
    for appt in today_appts:
        appt_time = getattr(appt, "appointment_Time", None)
        if appt_time:
            try:
                scheduled_dt = datetime.combine(today, appt_time)
                if scheduled_dt <= cutoff_time:
                    appt.appointment_status = "No-Show"
                    updated += 1
            except Exception:
                pass  # No time stored — skip today's

    db.commit()
    return jsonify({"updated": updated, "message": f"{updated} appointment(s) marked as No-Show"})
# ══════════════════════════════════════════════════════════════════════════════
# API ── PATIENT SEARCH  (used by manual picker in add-treatment)
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/api/doctor/search-patients")
def search_patients():
    g = _guard()
    if g:
        return g

    q  = request.args.get("q", "").strip()
    db = next(get_db())

    if not q:
        return jsonify([])

    # Search by name or numeric patient ID
    query = db.query(Patient)
    if q.isdigit():
        query = query.filter(Patient.patient_Id == int(q))
    else:
        like = f"%{q}%"
        query = query.filter(
            (Patient.FName + " " + Patient.LName).ilike(like)
        )

    patients = query.limit(10).all()

    return jsonify([
        {
            "patient_Id":  p.patient_Id,
            "FName":       p.FName,
            "LName":       p.LName,
            "Gender":      p.Gender     or "",
            "contact_No":  p.contact_No or "",
        }
        for p in patients
    ])


# ══════════════════════════════════════════════════════════════════════════════
# API ── TREATMENT CATALOGUE  (populates the Treatment <select>)
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/api/doctor/treatments")
def get_treatments():
    g = _guard()
    if g:
        return g

    db   = next(get_db())
    cats = db.query(TreatmentCatalogue).order_by(TreatmentCatalogue.treatment_name).all()

    return jsonify([
            {
                "treatment_id":   t.treatment_id,
                "treatment_name": t.treatment_name,
                "category":       t.category,
                "cost":           t.default_cost,
            }
            for t in cats
        ])


# ══════════════════════════════════════════════════════════════════════════════
# API ── ADD TREATMENT  (POST — saves MedicalRecord + marks appointment Done)
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/api/doctor/add-treatment", methods=["POST"])
def api_add_treatment():
    g = _guard()
    if g:
        return g

    db   = next(get_db())
    did  = session.get("entity_id")
    body = request.get_json(silent=True) or {}

    patient_id     = body.get("patient_id")
    appointment_id = body.get("appointment_id")
    diagnosis      = (body.get("diagnosis") or "").strip()

    # ── Validation ────────────────────────────────────────────────────────────
    if not patient_id:
        return jsonify({"error": "patient_id is required"}), 400
    if not diagnosis:
        return jsonify({"error": "diagnosis is required"}), 400

    # Verify patient exists
    patient = db.query(Patient).filter(Patient.patient_Id == patient_id).first()
    if not patient:
        return jsonify({"error": "Patient not found"}), 404

    # If appointment_id provided, verify it belongs to this doctor
    if appointment_id:
        appt = (
            db.query(Appointment)
              .filter(
                  Appointment.appointment_Id == appointment_id,
                  Appointment.doct_Id == did,
              )
              .first()
        )
        if not appt:
            return jsonify({"error": "Appointment not found or access denied"}), 404
    else:
        appt = None

    # ── Parse visit date ──────────────────────────────────────────────────────
    visit_date_str = body.get("visit_date")
    try:
        visit_date = (
            datetime.strptime(visit_date_str, "%Y-%m-%d").date()
            if visit_date_str
            else datetime.today().date()
        )
    except ValueError:
        visit_date = datetime.today().date()

    # ── Parse next-visit date ─────────────────────────────────────────────────
    next_visit_str = body.get("next_visit")
    next_visit = None
    if next_visit_str:
        try:
            next_visit = datetime.strptime(next_visit_str, "%Y-%m-%d").date()
        except ValueError:
            next_visit = None

    # ── Build treatment text (name from catalogue) ────────────────────────────
    treatment_text = body.get("treatment_name") or None

    # ── Save MedicalRecord ────────────────────────────────────────────────────
    record = MedicalRecord(
        doct_Id            = did,
        patient_Id         = patient_id,
        visit_Date         = visit_date,
        curr_Weight        = _float(body.get("curr_weight")),
        curr_height        = _float(body.get("curr_height")),
        curr_Blood_Pressure= body.get("curr_blood_pressure") or None,
        curr_Temp_F        = _float(body.get("curr_temp_f")),
        chief_complaint    = body.get("chief_complaint")  or None,
        diagnosis          = diagnosis,
        treatment          = treatment_text,
        prescription       = body.get("prescription")     or None,
        followup_required  = bool(body.get("followup_required", False)),
        next_Visit         = next_visit,
    )
    db.add(record)

    # ── Update appointment status → Completed ─────────────────────────────────
    if appt and appt.appointment_status not in ("Completed", "Cancelled"):
        appt.appointment_status = "Completed"
        appt.completed_at       = datetime.now()

    db.commit()
    db.refresh(record)

    # ── Auto-create Bill linked to this appointment (OPID tracking) ───────────
    treatment_cost = _float(body.get("cost")) or 0

    if treatment_cost > 0:

        treatment_name = body.get("treatment_name") or "General Treatment"

        auto_bill = Bill(
            patient_Id     = patient_id,
            appointment_Id = appointment_id if appointment_id else None,
            bill_type      = "Treatment",
            description    = treatment_name,
            notes          = f"Auto-generated from treatment by Dr. {did}. Diagnosis: {diagnosis[:120]}",
            total_amount   = treatment_cost,
            amount_paid    = 0,
            balance        = treatment_cost,
            status         = "Pending",
            created_by     = session.get("user_id"),
        )

        db.add(auto_bill)
        db.commit()
        # audit log
        db.add(AuditLog(
            user_id   = session.get("user_id"),
            user_name = session.get("user_name", ""),
            role      = session.get("role", ""),
            action    = "AUTO_BILL_CREATED",
            entity    = f"APT-{str(appointment_id).zfill(4)}",
            detail    = f"Bill ₹{treatment_cost} created for patient {patient_id}",
            timestamp = datetime.now(),
        ))
        db.commit()

    return jsonify({
        "message":   "Treatment saved successfully",
        "record_id": record.record_Id,
    }), 201


# ══════════════════════════════════════════════════════════════════════════════
# API ── CALENDAR STATS
# ══════════════════════════════════════════════════════════════════════════════

@doctor_bp.route("/api/doctor/calendar-stats")
def calendar_stats():
    g = _guard()
    if g:
        return g

    db    = next(get_db())
    did   = session.get("entity_id")
    today = datetime.today().date()

    base = db.query(Appointment).filter(Appointment.doct_Id == did)

    return jsonify({
        "total":       base.count(),
        "today":       base.filter(Appointment.appointment_Date == today).count(),
        "scheduled":   base.filter(Appointment.appointment_status == "Scheduled").count(),
        "completed":   base.filter(Appointment.appointment_status == "Completed").count(),
        "cancelled":   base.filter(Appointment.appointment_status == "Cancelled").count(),
        "no_show":     base.filter(Appointment.appointment_status == "No-Show").count(),
        "in_progress": 0,
        "checked_in":  0,
    })


# ══════════════════════════════════════════════════════════════════════════════
# Utility
# ══════════════════════════════════════════════════════════════════════════════

def _float(val):
    """Safely convert a value to float, returning None on failure."""
    try:
        return float(val) if val not in (None, "", "null") else None
    except (TypeError, ValueError):
        return None

# ─────────────────────────────────────────────────────────────
# API ── GET PATIENT DETAILS (FIXED)
# ─────────────────────────────────────────────────────────────

@doctor_bp.route("/api/doctor/patient/<int:patient_id>")
def get_patient_detail(patient_id):
    g = _guard()
    if g:
        return g

    db = next(get_db())
    p = db.query(Patient).filter(Patient.patient_Id == patient_id).first()

    if not p:
        return jsonify({"error": "Patient not found"}), 404

    return jsonify({
        "patient_Id": p.patient_Id,
        "FName": p.FName,
        "LName": p.LName,
        "Gender": p.Gender,
        "contact_No": p.contact_No,
        "pt_Address": p.pt_Address,   # ✅ FIXED
        "Date_Of_Birth": p.Date_Of_Birth.strftime("%Y-%m-%d") if p.Date_Of_Birth else None  # ✅ FIXED
    })


# ─────────────────────────────────────────────────────────────
# API ── PATIENT HISTORY (FILTERED BY DOCTOR + PATIENT)
# ─────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────
# API ── ALL HISTORY (ONLY CURRENT DOCTOR)
# ─────────────────────────────────────────────────────────────

@doctor_bp.route("/api/doctor/all-history")
def all_history():
    g = _guard()
    if g:
        return g

    db = next(get_db())
    did = session.get("entity_id")  # ✅ current doctor

    records = (
        db.query(MedicalRecord, Doctor, Patient)
        .join(Doctor, MedicalRecord.doct_Id == Doctor.doct_Id)
        .join(Patient, MedicalRecord.patient_Id == Patient.patient_Id)
        .filter(MedicalRecord.doct_Id == did)   # ✅ FIXED
        .order_by(MedicalRecord.visit_Date.desc())
        .all()
    )

    data = []

    for r, d, p in records:
        data.append({
            "visit_Date": r.visit_Date.strftime("%Y-%m-%d") if r.visit_Date else None,
            "doctor_name": f"{d.FName} {d.LName}",
            "patient_name": f"{p.FName} {p.LName}",
            "diagnosis": r.diagnosis,
            "treatment": r.treatment
        })

    return jsonify(data)

# ══════════════════════════════════════════════════════════════════════════════
#  Leave Management Routes
# ══════════════════════════════════════════════════════════════════════════════

def _guard():
    if session.get("role", "").lower() != "doctor":
        return jsonify({"detail": "Unauthorized"}), 401
    return None


@doctor_bp.route("/doctor/leave")
def doctor_leave_page():
    if session.get("role", "").lower() != "doctor":
        return redirect("/login")
    today = date.today().isoformat()
    return render_template("doctor/leave.html", today=today)


@doctor_bp.route("/api/doctor/leave", methods=["GET"])
def api_get_leaves():
    g = _guard()
    if g: return g
    db  = next(get_db())
    did = session.get("entity_id")
    leaves = db.query(DoctorLeave).filter(
        DoctorLeave.doctor_id == did
    ).order_by(DoctorLeave.leave_date.desc()).all()

    return jsonify({"items": [
        {
            "leave_Id":   l.leave_Id,
            "leave_date": str(l.leave_date),
            "reason":     l.reason,
            "status":     l.status or "Pending",
            "admin_note": l.admin_note or "",
            "created_at": l.created_at.strftime("%Y-%m-%d") if l.created_at else "",
        } for l in leaves
    ]})


@doctor_bp.route("/api/doctor/leave", methods=["POST"])
def api_submit_leave():
    g = _guard()
    if g: return g

    db   = next(get_db())
    did  = session.get("entity_id")
    body = request.get_json(silent=True) or {}

    leave_date_str = (body.get("leave_date") or "").strip()
    reason         = (body.get("reason") or "").strip()

    if not leave_date_str:
        return jsonify({"error": "leave_date is required"}), 400
    if not reason:
        return jsonify({"error": "reason is required"}), 400

    try:
        leave_date = datetime.strptime(leave_date_str, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "Invalid date format"}), 400

    if leave_date < date.today():
        return jsonify({"error": "Cannot request leave for a past date"}), 400

    existing = db.query(DoctorLeave).filter(
        DoctorLeave.doctor_id == did,
        DoctorLeave.leave_date == leave_date
    ).first()
    if existing:
        return jsonify({"error": "You already have a leave request for this date"}), 409

    leave = DoctorLeave(
        doctor_id  = did,
        leave_date = leave_date,
        reason     = reason,
        status     = "Pending",
    )
    db.add(leave)
    db.commit()
    return jsonify({"message": "Leave request submitted", "leave_Id": leave.leave_Id}), 201


@doctor_bp.route("/api/doctor/leave/<int:leave_id>", methods=["DELETE"])
def api_cancel_leave(leave_id):
    g = _guard()
    if g: return g

    db  = next(get_db())
    did = session.get("entity_id")

    leave = db.query(DoctorLeave).filter(
        DoctorLeave.leave_Id == leave_id,
        DoctorLeave.doctor_id == did
    ).first()

    if not leave:
        return jsonify({"error": "Leave not found"}), 404
    if leave.status == "Approved":
        return jsonify({"error": "Cannot cancel an approved leave. Contact admin."}), 400

    db.delete(leave)
    db.commit()
    return jsonify({"message": "Leave cancelled"})
