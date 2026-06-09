from flask import Blueprint, render_template, request, session, redirect, jsonify
from sqlalchemy import func, text
import datetime, math
from flask import current_app
from werkzeug.security import generate_password_hash
import random
import string
from models import db, Appointment, TreatmentCatalogue, DoctorLeave, Doctor, Department

def generate_temp_password(length=8):
    return ''.join(random.choices(
        string.ascii_letters + string.digits, k=length
    ))

# Local imports
from database import get_db_ctx
from models import (User, Doctor, Department, Patient, Appointment,
                    Bill, Payment, AuditLog, Role, TreatmentCatalogue,
                    Nurse, Helper, SurgeryRecord, StaffShift)
from config import PAGINATION

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

# ── Auth guard ────────────────────────────────────────────────────────────────

def require_admin():
    if session.get("role") != "Admin":
        return redirect("/login")
    return None

# ── Page routes ───────────────────────────────────────────────────────────────

@admin_bp.route("/dashboard")
def dashboard():
    g = require_admin()
    if g: return g
    return render_template("admin/dashboard.html")

@admin_bp.route("/users")
def users():
    g = require_admin()
    if g: return g
    return render_template("admin/users.html")

@admin_bp.route("/doctors")
def doctors():
    g = require_admin()
    if g: return g
    return render_template("admin/doctors.html")

@admin_bp.route("/departments")
def departments():
    g = require_admin()
    if g: return g
    return render_template("admin/departments.html")

@admin_bp.route("/patients")
def admin_patients():
    g = require_admin()
    if g: return g
    return render_template("admin/patients.html")

@admin_bp.route("/appointments")
def appointments():
    g = require_admin()
    if g: return g
    return render_template("admin/appointments.html")

@admin_bp.route("/billing")
def billing():
    g = require_admin()
    if g: return g
    return render_template("admin/billing.html")

@admin_bp.route("/audit-logs")
def audit_logs():
    g = require_admin()
    if g: return g
    return render_template("admin/audit_logs.html")

# ══════════════════════════════════════════════════════════════════════════════
#  API — Dashboard KPIs
# ══════════════════════════════════════════════════════════════════════════════
@admin_bp.route("/api/kpis")
def api_kpis():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    with get_db_ctx() as db:
        today = datetime.date.today()

        total_patients = db.query(func.count(Patient.patient_Id)).scalar() or 0

        appts_today = db.query(func.count(Appointment.appointment_Id))\
            .filter(Appointment.appointment_Date == today).scalar() or 0

        pending_bills = db.query(func.count(Bill.bill_id))\
            .filter(Bill.status.in_(["Pending", "Partial"])).scalar() or 0

        month_start = today.replace(day=1)

        # Revenue this month: sum completed payments only; fallback to all payments
        revenue = db.query(func.coalesce(func.sum(Payment.amount), 0))\
            .filter(
                Payment.paid_at != None,
                Payment.paid_at >= month_start,
                Payment.payment_status.in_(['Completed','completed','COMPLETED','paid','Paid'])
            ).scalar() or 0

        # If no completed payments found, sum all payments this month as fallback
        if not revenue:
            revenue = db.query(func.coalesce(func.sum(Payment.amount), 0))\
                .filter(Payment.paid_at != None, Payment.paid_at >= month_start)\
                .scalar() or 0

        week_labels, week_data = [], []
        for i in range(7):
            d = today - datetime.timedelta(days=today.weekday()) + datetime.timedelta(days=i)
            cnt = db.query(func.count(Appointment.appointment_Id))\
                .filter(Appointment.appointment_Date == d).scalar() or 0
            week_labels.append(d.strftime("%a"))
            week_data.append(cnt)

        dept_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
            .outerjoin(Doctor, Doctor.dept_Id == Department.dept_Id)\
            .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
            .group_by(Department.dept_Name).all()

        return jsonify({
            "total_patients": total_patients,
            "appts_today": appts_today,
            "pending_bills": pending_bills,
            "revenue_month": revenue,
            "weekly_labels": week_labels,
            "weekly_counts": week_data,
            "dept_labels": [r[0] for r in dept_rows],
            "dept_counts": [r[1] for r in dept_rows]
        })
# ── NEW: Treatment distribution ────────────────────────────────────────
@admin_bp.route("/api/admin/treatment-stats")
def api_treatment_stats():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    with get_db_ctx() as db:
        rows = db.query(
            TreatmentCatalogue.category,
            func.count(TreatmentCatalogue.treatment_id)
        ).group_by(TreatmentCatalogue.category).all()

        if not rows:
            return jsonify({"labels": [], "values": []})

        return jsonify({
            "labels": [r[0] or "Uncategorised" for r in rows],
            "values": [r[1] for r in rows]
        })


# ── NEW: Patient registration trend (last 30 days) ──────────────────────
@admin_bp.route("/api/admin/patient-trend")
def api_patient_trend():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    with get_db_ctx() as db:
        today = dt.date.today()
        thirty_ago = today - dt.timedelta(days=29)

        rows = db.query(
            func.date(Patient.registration_date),
            func.count(Patient.patient_Id)
        ).filter(
            Patient.registration_date >= thirty_ago
        ).group_by(
            func.date(Patient.registration_date)
        ).all()

        date_map = {str(r[0]): r[1] for r in rows}
        labels, values = [], []
        for i in range(30):
            d = thirty_ago + dt.timedelta(days=i)
            labels.append(d.strftime("%d %b"))
            values.append(date_map.get(str(d), 0))

        return jsonify({"labels": labels, "values": values})
    
    
# ══════════════════════════════════════════════════════════════════════════════
#  API — Recent Appointments
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/appointments/recent")
def api_recent_appts():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    with get_db_ctx() as db:
        page = int(request.args.get("page", 1))
        per_page = PAGINATION["appointments"]

        q = db.query(Appointment, Patient, Doctor, Department)\
            .join(Patient, Patient.patient_Id == Appointment.patient_Id)\
            .join(Doctor, Doctor.doct_Id == Appointment.doct_Id)\
            .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
            .order_by(Appointment.appointment_Date.desc())

        total = q.count()
        rows = q.offset((page-1)*per_page).limit(per_page).all()

        items = [{
            "appointment_Id": a.appointment_Id,
            "patient_name": f"{p.FName} {p.LName}",
            "doctor_name": f"{d.FName} {d.LName}",
            "dept_name": dept.dept_Name if dept else "—",
            "appointment_date": str(a.appointment_Date),
            "appointment_status": a.appointment_status
        } for a,p,d,dept in rows]

        return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Users CRUD
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/users")
def api_users_list():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    page, per_page = int(request.args.get("page", 1)), PAGINATION["users"]
    search, role_f, status_f = request.args.get("search","").strip(), request.args.get("role","").strip(), request.args.get("status","").strip()

    with get_db_ctx() as db:
        q = db.query(User, Role).outerjoin(Role, Role.id == User.Role_ID)
        if search:
            q = q.filter((User.Name.ilike(f"%{search}%")) | (User.Email.ilike(f"%{search}%")))
        if role_f:
            q = q.filter(Role.name == role_f)
        if status_f:
            q = q.filter(User.is_active == (status_f == "Active"))

        total = q.count()
        rows = q.order_by(User.User_ID.desc()).offset((page-1)*per_page).limit(per_page).all()

        items = [{
            "User_ID": u.User_ID, "Name": u.Name, "Email": u.Email,
            "Role_ID": u.Role_ID, "role_name": r.name if r else "—", "is_active": u.is_active,
        } for u, r in rows]

        return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})

@admin_bp.route("/api/admin/users/<int:uid>")
def api_user_get(uid):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    with get_db_ctx() as db:
        user = db.query(User).filter(User.User_ID == uid).first()
        if not user: return jsonify({"detail": "Not found"}), 404
        return jsonify({"User_ID": user.User_ID, "Name": user.Name, "Email": user.Email, "Role_ID": user.Role_ID, "is_active": user.is_active})


@admin_bp.route("/api/admin/department-stats")
def department_stats():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    with get_db_ctx() as db:
        rows = db.query(
            Department.dept_Name,
            func.count(Appointment.appointment_Id)
        ).outerjoin(
            Doctor, Doctor.dept_Id == Department.dept_Id
        ).outerjoin(
            Appointment, Appointment.doct_Id == Doctor.doct_Id
        ).group_by(Department.dept_Name).all()

        return jsonify({
            "labels": [r[0] for r in rows],
            "values": [r[1] for r in rows]
        })

# @admin_bp.route('/api/admin/treatment-stats')
# def treatment_stats():
#     data = db.session.query(
#         TreatmentCatalogue.treatment_type,
#         func.count(TreatmentCatalogue.id)
#     ).group_by(TreatmentCatalogue.treatment_type).all()

#     return jsonify([
#         {"label": d[0], "value": d[1]} for d in data
#     ])



# @admin_bp.route('/api/admin/patient-trend')
# def patient_trend():
#     data = db.session.query(
#         func.date(Appointment.date),
#         func.count(Appointment.id)
#     ).group_by(func.date(Appointment.date)).all()

#     return jsonify([
#         {"label": str(d[0]), "value": d[1]} for d in data
#     ])


# @admin_bp.route("/api/admin/users", methods=["POST"])
# def api_user_create():

#     if session.get("role") != "Admin":
#         return jsonify({"detail": "Forbidden"}), 403

#     body = request.get_json() or {}

#     with get_db_ctx() as db:

#         user = User(
#             Name=body.get("name",""),
#             Email=body.get("email",""),
#             Password = generate_password_hash(body.get("password","")),
#             Role_ID=body.get("role_id"),
#             is_active=True
#         )

#         db.add(user)
#         db.commit()

#         role = body.get("role_id")

#         # Doctor mail
#         if role == 2:
#             current_app.send_email(
#                 "Welcome to INDIRA HOSPITAL",
#                 [user.Email],
#                 f"""
# Dear Dr. {user.Name},

# Welcome to INDIRA HOSPITAL.

# Your account has been created.

# You can now login and manage appointments.

# Regards,
# INDIRA HOSPITAL
# """
#             )

#         # Nurse mail
#         elif role == 3:
#             current_app.send_email(
#                 "Welcome to INDIRA HOSPITAL",
#                 [user.Email],
#                 f"""
# Dear {user.Name},

# Welcome to INDIRA HOSPITAL.

# You are onboarded as Nurse.

# Responsibilities:
# • Assist doctors
# • Monitor patients
# • Update vitals

# Regards,
# INDIRA HOSPITAL
# """
#             )

#         # Helper mail
#         elif role == 5:
#             current_app.send_email(
#                 "Welcome to INDIRA HOSPITAL",
#                 [user.Email],
#                 f"""
# Dear {user.Name},

# Welcome to INDIRA HOSPITAL.

# You are onboarded as Helper.

# Regards,
# INDIRA HOSPITAL
# """
#             )

#         # Auditor mail
#         elif role == 7:
#             current_app.send_email(
#                 "Welcome to INDIRA HOSPITAL",
#                 [user.Email],
#                 f"""
# Dear {user.Name},

# Welcome to INDIRA HOSPITAL.

# You have Auditor access.

# Regards,
# INDIRA HOSPITAL
# """
#             )

#         _log(db, "ADD_USER", f"User {user.Email} created")

#         return jsonify({
#             "ok": True,
#             "user_id": user.User_ID
#         })

@admin_bp.route("/api/admin/users", methods=["POST"])
def api_user_create():

    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    body = request.get_json() or {}

    with get_db_ctx() as db:

        # Generate random password
        temp_password = generate_temp_password()
        print("Generated Password:", temp_password)
        user = User(
            Name=body.get("name",""),
            Email=body.get("email",""),
            Password=generate_password_hash(temp_password),
            Role_ID=body.get("role_id"),
            is_active=True
        )

        db.add(user)
        db.commit()

        # Get role name
        role = db.query(Role).filter(Role.id == user.Role_ID).first()
        role_name = role.name if role else "User"

        # Send email for ALL roles
        if user.Email:
            try:
                current_app.send_email(
                    "Welcome to INDIRA HOSPITAL",
                    [user.Email],
                    f"""
Dear {user.Name},

Your account has been created.

Role: {role_name}
Login Email: {user.Email}
Password: {temp_password}

Please change your password after login.

Regards,
INDIRA HOSPITAL
"""
                )
                print("User email sent")
            except Exception as e:
                print("Email error:", e)

        _log(db, "ADD_USER", f"User {user.Email} created")

        return jsonify({
            "ok": True,
            "user_id": user.User_ID
        })


@admin_bp.route("/api/admin/users/<int:uid>", methods=["PUT"])
def api_user_update(uid):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    body = request.get_json() or {}
    with get_db_ctx() as db:
        user = db.query(User).filter(User.User_ID == uid).first()
        if not user: return jsonify({"detail": "Not found"}), 404
        user.Name, user.Email, user.Role_ID = body.get("name", user.Name), body.get("email", user.Email), body.get("role_id", user.Role_ID)
        if body.get("password"):
            user.Password = generate_password_hash(body["password"])
        db.commit()
        _log(db, "UPDATE_USER", f"User {uid} updated")
        return jsonify({"ok": True})

@admin_bp.route("/api/admin/users/<int:uid>/toggle", methods=["POST"])
def api_user_toggle(uid):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    with get_db_ctx() as db:
        user = db.query(User).filter(User.User_ID == uid).first()
        if not user: return jsonify({"detail": "Not found"}), 404
        user.is_active = not user.is_active
        db.commit()
        _log(db, "ACTIVATE_USER" if user.is_active else "DEACTIVATE_USER", f"User {uid} status changed")
        return jsonify({"ok": True})

@admin_bp.route("/api/admin/users/<int:uid>", methods=["DELETE"])
def api_user_delete(uid):
    # ── DELETE USER ──────────────────────────────────────────────────────────
    # Safely removes the user account while unlinking any staff / patient
    # records so foreign-key constraints are respected.  We NULL-out the
    # User_ID on Nurse / Helper / Patient rows (preserving their data) and
    # hard-delete the Doctor row (it carries no independent history here).
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    try:
        with get_db_ctx() as db:
            user = db.query(User).filter(User.User_ID == uid).first()
            if not user:
                return jsonify({"detail": "Not found"}), 404

            # Guard: admin cannot delete their own account
            if uid == session.get("user_id"):
                return jsonify({"detail": "Cannot delete your own account"}), 400

            # Unlink / remove Doctor record (FK on appointments kept intact)
            doc = db.query(Doctor).filter(Doctor.User_ID == uid).first()
            if doc:
                db.delete(doc)
                db.flush()

            # Nullify Nurse.User_ID — preserves nurse record & shift history
            nurse = db.query(Nurse).filter(Nurse.User_ID == uid).first()
            if nurse:
                nurse.User_ID = None
                db.flush()

            # Nullify Helper.User_ID — preserves helper record & shift history
            helper = db.query(Helper).filter(Helper.User_ID == uid).first()
            if helper:
                helper.User_ID = None
                db.flush()

            # Nullify Patient.User_ID — preserves patient medical history
            pat = db.query(Patient).filter(Patient.User_ID == uid).first()
            if pat:
                pat.User_ID = None
                db.flush()

            # Nullify AuditLog.user_id — preserves audit history
            db.query(AuditLog).filter(AuditLog.user_id == uid)\
                .update({"user_id": None}, synchronize_session=False)
            db.flush()

            # Nullify Bill.created_by — preserves billing records
            db.query(Bill).filter(Bill.created_by == uid)\
                .update({"created_by": None}, synchronize_session=False)
            db.flush()

            _log(db, "DELETE_USER", f"User {user.Email} (ID {uid}) deleted")
            db.delete(user)
            db.commit()
            return jsonify({"ok": True})
    except Exception as e:
        print(f"[DELETE USER ERROR] {e}")
        return jsonify({"detail": f"Cannot delete: {str(e)}"}), 500

# ══════════════════════════════════════════════════════════════════════════════
#  API — Doctors CRUD
# ══════════════════════════════════════════════════════════════════════════════

# @admin_bp.route("/api/admin/doctors")
# def api_doctors():

#     page = int(request.args.get("page",1))
#     per_page = PAGINATION["doctors"]
#     search = request.args.get("search","")
#     dept_id = request.args.get("dept","")

#     with get_db_ctx() as db:

#         q = db.query(Doctor, Department)\
#               .outerjoin(Department,
#                          Doctor.dept_Id == Department.dept_Id)

#         if search:
#             q = q.filter(
#                 (Doctor.FName.ilike(f"%{search}%")) |
#                 (Doctor.LName.ilike(f"%{search}%"))
#             )

#         if dept_id:
#             q = q.filter(Doctor.dept_Id == int(dept_id))
#         total = db.query(func.count(Doctor.doct_Id)).scalar()
#         print("TOTAL:", total)

#         rows = q.order_by(Doctor.doct_Id.desc())\
#                 .offset((page - 1) * per_page)\
#                 .limit(per_page)\
#                 .all()

#         items = []

#         for d, dept in rows:
#             items.append({
#                 "doct_Id": d.doct_Id,
#                 "User_ID": d.User_ID,
#                 "FName": d.FName,
#                 "LName": d.LName,
#                 "dept_Name": dept.dept_Name if dept else None,
#                 "surgeon_Type": d.surgeon_Type,
#                 "contact_No": d.contact_No
#             })

#         return jsonify({
#             "items": items,
#             "total": total,
#             "total_pages": math.ceil(total / per_page) or 1
#         })

@admin_bp.route("/api/admin/doctors")
def api_doctors():

    page = int(request.args.get("page", 1))
    per_page = PAGINATION.get("doctors", 10)
    search = request.args.get("search", "")
    dept_id = request.args.get("dept", "")

    with get_db_ctx() as db:

        # 🔹 BASE QUERY (Doctor only for count)
        base_q = db.query(Doctor)

        if search:
            base_q = base_q.filter(
                (Doctor.FName.ilike(f"%{search}%")) |
                (Doctor.LName.ilike(f"%{search}%"))
            )

        if dept_id:
            base_q = base_q.filter(Doctor.dept_Id == int(dept_id))

        # ✅ TOTAL COUNT
        total = base_q.count()

        # 🔹 PAGINATED QUERY (with join)
        q = db.query(Doctor, Department)\
              .outerjoin(Department, Doctor.dept_Id == Department.dept_Id)

        if search:
            q = q.filter(
                (Doctor.FName.ilike(f"%{search}%")) |
                (Doctor.LName.ilike(f"%{search}%"))
            )

        if dept_id:
            q = q.filter(Doctor.dept_Id == int(dept_id))

        # ✅ APPLY pagination HERE ONLY
        rows = q.order_by(Doctor.doct_Id.desc())\
                .offset((page - 1) * per_page)\
                .limit(per_page)\
                .all()

        items = [{
            "doct_Id":      d.doct_Id,
            "User_ID":      d.User_ID,
            "FName":        d.FName,
            "LName":        d.LName,
            "dept_Name":    dept.dept_Name if dept else None,
            "surgeon_Type": d.surgeon_Type,
            "contact_No":   d.contact_No,
            "is_dept_head": bool(d.is_dept_head),   # for Head badge in table
        } for d, dept in rows]

        return jsonify({
            "items": items,
            "total": total,
            "total_pages": math.ceil(total / per_page)
        })
    
    
@admin_bp.route("/api/admin/doctors/<int:did>")
def api_doctor_get(did):
    with get_db_ctx() as db:
        doc = db.query(Doctor).filter(Doctor.doct_Id == did).first()
        if not doc: return jsonify({"detail": "Not found"}), 404
        # Include is_dept_head so the edit form can pre-tick the checkbox
        return jsonify({k: getattr(doc, k) for k in
                        ["doct_Id","FName","LName","Gender","contact_No",
                         "surgeon_Type","office_No","dept_Id","is_dept_head","experience_years","notes"]})
    

# @admin_bp.route("/api/admin/doctors", methods=["POST"])
# def api_doctor_create():

#     if session.get("role") != "Admin":
#         return jsonify({"detail": "Forbidden"}), 403

#     body = request.get_json() or {}

#     with get_db_ctx() as db:

#         user = User(
#             Name = f"{body.get('fname')} {body.get('lname')}",
#             Email = body.get("email"),
#             Password = generate_password_hash("doctor123"),
#             Role_ID = 2,
#             is_active = True
#         )

#         db.add(user)
#         db.commit()
#         db.refresh(user)

#         doc = Doctor(
#             User_ID = user.User_ID,

#             FName = body.get("fname"),
#             LName = body.get("lname"),
#             Gender = body.get("gender"),

#             dept_Id = body.get("dept_id"),

#             contact_No = body.get("contact_no"),
#             surgeon_Type = body.get("surgeon_type"),
#             office_No = body.get("office_no"),

#             experience_years = body.get("experience_years"),
#             is_dept_head = body.get("is_dept_head"),
#             notes = body.get("notes")
#         )

#         db.add(doc)
#         db.commit()

#         if user.Email:
#             current_app.send_email(
#                 "Doctor Account Created",
#                 [user.Email],
#                 f"""
# Dear Dr. {doc.FName} {doc.LName},

# Welcome to INDIRA HOSPITAL.

# Login Email : {user.Email}
# Password : doctor123

# Regards
# INDIRA HOSPITAL
# """
#             )

#         _log(db, "ADD_DOCTOR", f"Dr. {doc.FName} {doc.LName} added")

#         return jsonify({"ok": True})
    
@admin_bp.route("/api/admin/doctors", methods=["POST"])
def api_doctor_create():

    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    body = request.get_json() or {}

    with get_db_ctx() as db:

        # ✅ Generate random password
        temp_password = generate_temp_password()

        user = User(
            Name=f"{body.get('fname')} {body.get('lname')}",
            Email=body.get("email"),
            Password=generate_password_hash(temp_password),
            Role_ID=2,
            is_active=True
        )

        db.add(user)
        db.commit()
        db.refresh(user)

        doc = Doctor(
            User_ID=user.User_ID,
            FName=body.get("fname"),
            LName=body.get("lname"),
            Gender=body.get("gender"),
            dept_Id=body.get("dept_id"),
            contact_No=body.get("contact_no"),
            surgeon_Type=body.get("surgeon_type"),
            office_No=body.get("office_no"),
            experience_years=body.get("experience_years"),
            is_dept_head=body.get("is_dept_head"),
            notes=body.get("notes")
        )

        db.add(doc)
        db.commit()
        db.refresh(doc)

        # ✅ Set Linked_Entity_ID on user so doctor can access their profile
        user.Linked_Entity_ID = doc.doct_Id
        db.commit()

        # ✅ Send email
        if user.Email:
            try:
                current_app.send_email(
                    "Doctor Account Created",
                    [user.Email],
                    f"""
Dear Dr. {doc.FName} {doc.LName},

Your account has been created.

Login Email: {user.Email}
Password: {temp_password}

Please change your password after login.

Regards,
INDIRA HOSPITAL
"""
                )
                print("Doctor email sent")
            except Exception as e:
                print("Email error:", e)

        _log(db, "ADD_DOCTOR", f"Dr. {doc.FName} {doc.LName} added")

        return jsonify({"ok": True})

# =================================================================═════════════════════════════════════════════════════════════
#  API — Doctors CRUD (continued)   
# =================================================================═════════════════════════════════════════════════════════════
@admin_bp.route("/api/admin/doctors/<int:did>", methods=["PUT"])
def api_doctor_update(did):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    body = request.get_json() or {}
    with get_db_ctx() as db:
        doc = db.query(Doctor).filter(Doctor.doct_Id == did).first()
        if not doc: return jsonify({"detail": "Not found"}), 404
        for k, v in {"FName":"fname","LName":"lname","Gender":"gender","dept_Id":"dept_id","contact_No":"contact_no","surgeon_Type":"surgeon_type","office_No":"office_no"}.items():
            setattr(doc, k, body.get(v, getattr(doc, k)))
        db.commit()
        _log(db, "UPDATE_DOCTOR", f"Doctor {did} updated")
        return jsonify({"ok": True})

@admin_bp.route("/api/admin/doctors-by-dept/<int:dept_id>")
def api_doctors_by_dept(dept_id):
    with get_db_ctx() as db:
        docs = db.query(Doctor).filter(Doctor.dept_Id == dept_id).all()
        return jsonify([{"doct_Id": d.doct_Id, "FName": d.FName, "LName": d.LName} for d in docs])

# ══════════════════════════════════════════════════════════════════════════════
#  API — Departments CRUD
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/departments")
def api_departments_list():
    page, per_page = int(request.args.get("page", 1)), PAGINATION["departments"]
    search = request.args.get("search","").strip()
    with get_db_ctx() as db:
        q = db.query(Department)
        if search: q = q.filter(Department.dept_Name.ilike(f"%{search}%"))
        if "page" not in request.args:
            rows = q.order_by(Department.dept_Name).all()
            return jsonify([{"dept_Id": d.dept_Id, "dept_Name": d.dept_Name} for d in rows])
        total = q.count()
        rows = q.order_by(Department.dept_Name).offset((page-1)*per_page).limit(per_page).all()
        items = [{"dept_Id": d.dept_Id, "dept_Name": d.dept_Name, "doctor_count": db.query(func.count(Doctor.doct_Id)).filter(Doctor.dept_Id == d.dept_Id).scalar() or 0} for d in rows]
        return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})

@admin_bp.route("/api/admin/departments", methods=["POST"])
def api_dept_create():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    body = request.get_json() or {}
    with get_db_ctx() as db:
        dept = Department(dept_Name=body.get("dept_Name",""))
        db.add(dept); db.commit()
        _log(db, "ADD_DEPT", f"Department '{dept.dept_Name}' created")
        return jsonify({"ok": True})

@admin_bp.route("/api/admin/departments/<int:did>", methods=["PUT"])
def api_dept_update(did):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    body = request.get_json() or {}
    with get_db_ctx() as db:
        dept = db.query(Department).filter(Department.dept_Id == did).first()
        if not dept: return jsonify({"detail": "Not found"}), 404
        dept.dept_Name = body.get("dept_Name", dept.dept_Name)
        db.commit()
        _log(db, "UPDATE_DEPT", f"Department {did} updated")
        return jsonify({"ok": True})

@admin_bp.route("/api/admin/departments/<int:did>", methods=["DELETE"])
def api_dept_delete(did):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    try:
        with get_db_ctx() as db:
            dept = db.query(Department).filter(Department.dept_Id == did).first()
            if not dept:
                return jsonify({"detail": "Department not found"}), 404
            # Nullify dept_Id on all linked doctors so FK constraint is satisfied
            db.query(Doctor).filter(Doctor.dept_Id == did).update({"dept_Id": None})
            db.flush()
            _log(db, "DELETE_DEPT", f"Department '{dept.dept_Name}' (ID {did}) deleted")
            db.delete(dept)
            db.commit()
            return jsonify({"ok": True})
    except Exception as e:
        print(f"[DELETE DEPT ERROR] {e}")
        return jsonify({"detail": f"Cannot delete: {str(e)}"}), 500

# ══════════════════════════════════════════════════════════════════════════════
#  API — Patients
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/patients")
def api_patients_list():
    page, per_page = int(request.args.get("page", 1)), int(request.args.get("per_page", PAGINATION["patients"]))
    search, gender = request.args.get("search","").strip(), request.args.get("gender","").strip()
    with get_db_ctx() as db:
        q = db.query(Patient)
        if search: q = q.filter((Patient.FName.ilike(f"%{search}%")) | (Patient.LName.ilike(f"%{search}%")))
        if gender: q = q.filter(Patient.Gender == gender)
        total = q.count()
        rows = q.order_by(Patient.patient_Id.desc()).offset((page-1)*per_page).limit(per_page).all()
        items = [{"patient_Id": p.patient_Id, "FName": p.FName, "LName": p.LName, "Gender": p.Gender, "Date_Of_Birth": str(p.Date_Of_Birth) if p.Date_Of_Birth else None, "contact_No": p.contact_No, "pt_Address": p.pt_Address} for p in rows]
        return jsonify({"items": items, "total": total, "total_pages": math.ceil(total/per_page) or 1})

@admin_bp.route("/api/admin/patients/<int:pid>")
def api_patient_get(pid):
    with get_db_ctx() as db:
        p = db.query(Patient).filter(Patient.patient_Id == pid).first()
        if not p: return jsonify({"detail": "Not found"}), 404
        return jsonify({"patient_Id": p.patient_Id, "FName": p.FName, "LName": p.LName, "Gender": p.Gender, "Date_Of_Birth": str(p.Date_Of_Birth) if p.Date_Of_Birth else None, "contact_No": p.contact_No, "pt_Address": p.pt_Address})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Appointments (admin)
# ══════════════════════════════════════════════════════════════════════════════
@admin_bp.route("/api/admin/appointments")
def api_appts_list():

    page = int(request.args.get("page", 1))
    per_page = PAGINATION["appointments"]

    d_from = request.args.get("date_from","")
    d_to   = request.args.get("date_to","")
    dept_f = request.args.get("dept","")
    status = request.args.get("status","")

    with get_db_ctx() as db:

        q = db.query(Appointment)\
            .join(Patient, Patient.patient_Id == Appointment.patient_Id)\
            .join(Doctor, Doctor.doct_Id == Appointment.doct_Id)\
            .outerjoin(Department, Department.dept_Id == Doctor.dept_Id)\
            .add_entity(Patient)\
            .add_entity(Doctor)\
            .add_entity(Department)

        if d_from:
            q = q.filter(Appointment.appointment_Date >= d_from)

        if d_to:
            q = q.filter(Appointment.appointment_Date <= d_to)

        if dept_f:
            q = q.filter(Doctor.dept_Id == int(dept_f))

        if status:
            q = q.filter(Appointment.appointment_status == status)

        total = q.count()

        rows = q.order_by(Appointment.appointment_Date.desc())\
            .offset((page-1)*per_page)\
            .limit(per_page).all()
        items = [{
            "appointment_Id": a.appointment_Id,
            "patient_name": f"{p.FName} {p.LName}",
            "doctor_name": f"Dr. {d.FName} {d.LName}",
            "dept_name": dept.dept_Name if dept else "—",
            "appointment_date": str(a.appointment_Date),
            "appointment_status": a.appointment_status
        } for a,p,d,dept in rows]

        return jsonify({
            "items": items,
            "total": total,
            "total_pages": math.ceil(total/per_page) or 1
        })

@admin_bp.route("/api/admin/appointments/<int:aid>/cancel", methods=["POST"])
def api_cancel_appt(aid):
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    with get_db_ctx() as db:
        appt = db.query(Appointment).filter(Appointment.appointment_Id == aid).first()
        if not appt: return jsonify({"detail": "Not found"}), 404
        appt.appointment_status = "Cancelled"
        db.commit()
        _log(db, "CANCEL_APPT", f"Appointment {aid} cancelled")
        return jsonify({"ok": True})

# ── Internal helper ───────────────────────────────────────────────────────────

def _log(db, action, detail=None):
    db.add(AuditLog(
        user_id=session.get("user_id"),
        user_name=session.get("user_name",""),
        role=session.get("role",""),
        action=action, detail=detail,
        timestamp=datetime.datetime.now()
    ))
    db.commit()

@admin_bp.route("/api/admin/doctors/<int:did>", methods=["DELETE"])
def api_doctor_delete(did):

    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    from models import MedicalRecord  # ✅ IMPORTANT

    with get_db_ctx() as db:

        doc = db.query(Doctor)\
                .filter(Doctor.doct_Id == did)\
                .first()

        if not doc:
            return jsonify({"detail": "Doctor not found"}), 404

        # 🔴 CHECK: Is doctor used in medical records?
        record_count = db.query(MedicalRecord)\
            .filter(MedicalRecord.doct_Id == did)\
            .count()

        if record_count > 0:
            return jsonify({
                "ok": False,
                "detail": f"Cannot delete doctor. {record_count} medical records are linked."
            }), 400

        # ✅ Safe to delete
        if doc.User_ID:
            user = db.query(User)\
                     .filter(User.User_ID == doc.User_ID)\
                     .first()
            if user:
                db.delete(user)

        db.delete(doc)
        db.commit()

        return jsonify({
            "ok": True,
            "message": "Doctor deleted successfully"
        })
# ══════════════════════════════════════════════════════════════════════════════
#  API — Admin Book Appointment (Admin can book for patients)
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/appointments", methods=["POST"])
def api_admin_book_appointment():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    body = request.get_json() or {}

    patient_id   = body.get("patient_id")
    doct_id      = body.get("doct_id")
    appt_date    = body.get("appointment_date")
    slot_time_str = body.get("slot_time", "")
    reason       = body.get("reason", "")

    if not patient_id or not doct_id or not appt_date:
        return jsonify({"detail": "patient_id, doct_id and appointment_date are required"}), 400

    # Parse slot_time string to time object
    import datetime as dt
    slot_time = None
    if slot_time_str:
        try:
            slot_time = dt.datetime.strptime(slot_time_str, "%H:%M").time()
        except:
            slot_time = None

    with get_db_ctx() as db:
        appt = Appointment(
            patient_Id=patient_id,
            doct_Id=doct_id,
            appointment_Date=appt_date,
            slot_time=slot_time,
            reason=reason,
            appointment_status="Scheduled"
        )
        db.add(appt)
        db.commit()
        db.refresh(appt)
        _log(db, "BOOK_APPT", f"Admin booked appointment {appt.appointment_Id} for patient {patient_id}")
        return jsonify({"ok": True, "appointment_Id": appt.appointment_Id})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Check department name exists
# ══════════════════════════════════════════════════════════════════════════════
@admin_bp.route("/api/admin/departments/check-name")
def api_dept_check_name():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403
    name = request.args.get("name", "").strip()
    if not name:
        return jsonify({"exists": False})
    with get_db_ctx() as db:
        exists = db.query(Department).filter(
            func.lower(Department.dept_Name) == name.lower()
        ).first() is not None
        return jsonify({"exists": exists})

# ══════════════════════════════════════════════════════════════════════════════
#  API — Dashboard with date filter
# ══════════════════════════════════════════════════════════════════════════════
@admin_bp.route("/api/admin/dashboard-stats")
def api_dashboard_stats():
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")

    with get_db_ctx() as db:
        import datetime as dt

        today = dt.date.today()

        # KPIs
        total_patients = db.query(func.count(Patient.patient_Id)).scalar() or 0
        appts_today = db.query(func.count(Appointment.appointment_Id))\
            .filter(Appointment.appointment_Date == today).scalar() or 0
        pending_bills = db.query(func.count(Bill.bill_id))\
            .filter(Bill.status.in_(["Pending", "Partial"])).scalar() or 0
        month_start = today.replace(day=1)
        revenue = db.query(func.coalesce(func.sum(Payment.amount), 0))\
            .filter(Payment.paid_at != None)\
            .filter(Payment.paid_at >= month_start)\
            .scalar() or 0

        # Use date filter if provided, else default 7 days
        if date_from and date_to:
            try:
                d_from = dt.datetime.strptime(date_from, "%Y-%m-%d").date()
                d_to   = dt.datetime.strptime(date_to,   "%Y-%m-%d").date()
            except:
                d_from = today - dt.timedelta(days=6)
                d_to   = today
        else:
            d_from = today - dt.timedelta(days=6)
            d_to   = today

        # Daily appointments between range
        days_diff = (d_to - d_from).days + 1
        appt_labels, appt_data = [], []
        for i in range(days_diff):
            d = d_from + dt.timedelta(days=i)
            cnt = db.query(func.count(Appointment.appointment_Id))\
                .filter(Appointment.appointment_Date == d).scalar() or 0
            appt_labels.append(d.strftime("%d %b"))
            appt_data.append(cnt)

        # Department distribution
        dept_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
            .outerjoin(Doctor, Doctor.dept_Id == Department.dept_Id)\
            .outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
            .filter(Appointment.appointment_Date.between(d_from, d_to) if date_from else True)\
            .group_by(Department.dept_Name).all()

        # Monthly revenue trend (last 6 exact calendar months)
        # Fixed: uses year/month arithmetic instead of i*28 to avoid month drift
        rev_labels, rev_data = [], []
        import calendar
        for i in range(5, -1, -1):
            year  = today.year
            month = today.month - i
            while month <= 0:
                month += 12
                year  -= 1
            m_start = dt.date(year, month, 1)
            m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])

            # Try completed payments first, fall back to all payments
            rev = db.query(func.coalesce(func.sum(Payment.amount), 0))\
                .filter(
                    Payment.paid_at != None,
                    func.date(Payment.paid_at) >= m_start,
                    func.date(Payment.paid_at) <= m_end,
                    Payment.payment_status.in_(['Completed','completed','COMPLETED','paid','Paid'])
                ).scalar() or 0
            if not rev:
                rev = db.query(func.coalesce(func.sum(Payment.amount), 0))\
                    .filter(
                        Payment.paid_at != None,
                        func.date(Payment.paid_at) >= m_start,
                        func.date(Payment.paid_at) <= m_end,
                    ).scalar() or 0
            rev_labels.append(m_start.strftime("%b %Y"))
            rev_data.append(float(rev))

        # Appointment status breakdown
        status_rows = db.query(Appointment.appointment_status, func.count(Appointment.appointment_Id))\
            .group_by(Appointment.appointment_status).all()

        return jsonify({
            "total_patients":   total_patients,
            "appts_today":      appts_today,
            "pending_bills":    pending_bills,
            "revenue_month":    float(revenue),
            "appt_labels":      appt_labels,
            "appt_data":        appt_data,
            "dept_labels":      [r[0] for r in dept_rows],
            "dept_counts":      [r[1] for r in dept_rows],
            "rev_labels":       rev_labels,
            "rev_data":         rev_data,
            "status_labels":    [r[0] for r in status_rows],
            "status_counts":    [r[1] for r in status_rows],
        })

# ══════════════════════════════════════════════════════════════════════════════
#  API — Enhanced Analytics Dashboard Stats (with all graph data)
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/analytics")
def api_analytics():
    # ── ANALYTICS: Returns all chart data for the analytics dashboard ──
    # Supports date_from / date_to / dept_id / doct_id filters.
    # Provides: appointments trend, revenue trend, status donut, dept bar,
    # payment method pie, doctor performance bar, daily appointments bar.
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    import calendar

    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")
    dept_id   = request.args.get("dept_id", "")
    doct_id   = request.args.get("doct_id", "")

    with get_db_ctx() as db:
        today = dt.date.today()

        # Determine date window (default: last 30 days)
        if date_from and date_to:
            try:
                d_from = dt.datetime.strptime(date_from, "%Y-%m-%d").date()
                d_to   = dt.datetime.strptime(date_to,   "%Y-%m-%d").date()
            except Exception:
                d_from = today - dt.timedelta(days=29)
                d_to   = today
        else:
            d_from = today - dt.timedelta(days=29)
            d_to   = today

        # ── Base appointment query with optional filters ──
        def base_appt_q(db):
            q = db.query(Appointment)
            if dept_id:
                q = q.join(Doctor, Doctor.doct_Id == Appointment.doct_Id)\
                     .filter(Doctor.dept_Id == int(dept_id))
            if doct_id:
                q = q.filter(Appointment.doct_Id == int(doct_id))
            return q

        # 1. Appointments Trend (daily, within date range)
        appt_trend_labels, appt_trend_data = [], []
        days_diff = (d_to - d_from).days + 1
        for i in range(days_diff):
            d = d_from + dt.timedelta(days=i)
            cnt = base_appt_q(db).filter(Appointment.appointment_Date == d).count()
            appt_trend_labels.append(d.strftime("%d %b"))
            appt_trend_data.append(cnt)

        # 2. Revenue Trend (last 6 exact calendar months)
        # Uses relativedelta-safe arithmetic: subtract months via year/month math
        # to avoid the 28-day drift bug. Sums Payment.amount where payment_status
        # is 'Completed' (or any non-null paid row as fallback).
        rev_labels, rev_data = [], []
        for i in range(5, -1, -1):
            # Correct month-rollback without dateutil: subtract i months
            year  = today.year
            month = today.month - i
            while month <= 0:       # handle year boundary (e.g. Jan - 1 = Dec prev year)
                month += 12
                year  -= 1
            m_date = dt.date(year, month, 1)
            m_end  = m_date.replace(day=calendar.monthrange(year, month)[1])

            # Sum payments for the month — filter completed payments
            rev_q = db.query(func.coalesce(func.sum(Payment.amount), 0))\
                      .filter(
                          Payment.paid_at != None,
                          func.date(Payment.paid_at) >= m_date,
                          func.date(Payment.paid_at) <= m_end,
                          Payment.payment_status.in_(['Completed', 'completed', 'COMPLETED', 'paid', 'Paid'])
                      )
            revenue_val = float(rev_q.scalar() or 0)

            # Fallback: if no completed payments, try all payments (any status)
            if revenue_val == 0:
                rev_q_all = db.query(func.coalesce(func.sum(Payment.amount), 0))\
                              .filter(
                                  Payment.paid_at != None,
                                  func.date(Payment.paid_at) >= m_date,
                                  func.date(Payment.paid_at) <= m_end,
                              )
                revenue_val = float(rev_q_all.scalar() or 0)

            rev_labels.append(m_date.strftime("%b %Y"))
            rev_data.append(revenue_val)

        # 3. Appointment Status Distribution (donut)
        status_rows = base_appt_q(db)\
            .with_entities(Appointment.appointment_status, func.count(Appointment.appointment_Id))\
            .filter(Appointment.appointment_Date.between(d_from, d_to))\
            .group_by(Appointment.appointment_status).all()
        status_labels  = [r[0] or "Unknown" for r in status_rows]
        status_counts  = [r[1] for r in status_rows]

        # 4. Department Performance (bar — appointments per dept in range)
        dept_perf_rows = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))\
            .outerjoin(Doctor,       Doctor.dept_Id      == Department.dept_Id)\
            .outerjoin(Appointment,  Appointment.doct_Id == Doctor.doct_Id)\
            .filter(Appointment.appointment_Date.between(d_from, d_to))\
            .group_by(Department.dept_Name)\
            .order_by(func.count(Appointment.appointment_Id).desc()).all()
        dept_perf_labels = [r[0] for r in dept_perf_rows]
        dept_perf_counts = [r[1] for r in dept_perf_rows]

        # 5. Payment Method Distribution (pie)
        pay_rows = db.query(Appointment.mode_of_payment, func.count(Appointment.appointment_Id))\
            .filter(Appointment.appointment_Date.between(d_from, d_to))\
            .filter(Appointment.mode_of_payment != None)\
            .group_by(Appointment.mode_of_payment).all()
        pay_labels = [r[0] or "Unknown" for r in pay_rows]
        pay_counts = [r[1] for r in pay_rows]

        # Also count from Payment table for variety
        bill_pay_rows = db.query(Payment.payment_method, func.count(Payment.payment_id))\
            .filter(Payment.payment_method != None)\
            .group_by(Payment.payment_method).all()
        if bill_pay_rows:
            pay_labels = [r[0] or "Unknown" for r in bill_pay_rows]
            pay_counts = [r[1] for r in bill_pay_rows]

        # 6. Doctor Performance (bar — top 10 by appointment count)
        doc_perf_q = db.query(
            Doctor.FName, Doctor.LName, func.count(Appointment.appointment_Id)
        ).outerjoin(Appointment, Appointment.doct_Id == Doctor.doct_Id)\
         .filter(Appointment.appointment_Date.between(d_from, d_to))
        if dept_id:
            doc_perf_q = doc_perf_q.filter(Doctor.dept_Id == int(dept_id))
        doc_perf_rows = doc_perf_q.group_by(Doctor.doct_Id, Doctor.FName, Doctor.LName)\
            .order_by(func.count(Appointment.appointment_Id).desc())\
            .limit(10).all()
        doc_perf_labels = [f"Dr. {r[0]} {r[1]}" for r in doc_perf_rows]
        doc_perf_counts = [r[2] for r in doc_perf_rows]

        # 7. Daily Appointments (last 7 days — always fixed for quick view)
        daily_labels, daily_data = [], []
        for i in range(6, -1, -1):
            d   = today - dt.timedelta(days=i)
            cnt = base_appt_q(db).filter(Appointment.appointment_Date == d).count()
            daily_labels.append(d.strftime("%a %d"))
            daily_data.append(cnt)

        return jsonify({
            # Appointment Trend Line
            "appt_trend_labels": appt_trend_labels,
            "appt_trend_data":   appt_trend_data,
            # Revenue Trend Line
            "rev_labels":        rev_labels,
            "rev_data":          rev_data,
            # Status Donut
            "status_labels":     status_labels,
            "status_counts":     status_counts,
            # Department Bar
            "dept_perf_labels":  dept_perf_labels,
            "dept_perf_counts":  dept_perf_counts,
            # Payment Pie
            "pay_labels":        pay_labels,
            "pay_counts":        pay_counts,
            # Doctor Performance Bar
            "doc_perf_labels":   doc_perf_labels,
            "doc_perf_counts":   doc_perf_counts,
            # Daily Bar (last 7 days)
            "daily_labels":      daily_labels,
            "daily_data":        daily_data,
        })


# ══════════════════════════════════════════════════════════════════════════════
#  API — Staff KPI counts (Doctors, Nurses, Helpers)
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/staff-counts")
def api_staff_counts():
    # ── STAFF COUNTS: Returns totals for KPI cards on the dashboard ──
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    with get_db_ctx() as db:
        total_doctors  = db.query(func.count(Doctor.doct_Id)).scalar()  or 0
        total_nurses   = db.query(func.count(Nurse.nurse_Id)).scalar()   or 0
        total_helpers  = db.query(func.count(Helper.helper_Id)).scalar() or 0
        total_depts    = db.query(func.count(Department.dept_Id)).scalar() or 0

        return jsonify({
            "total_doctors":  total_doctors,
            "total_nurses":   total_nurses,
            "total_helpers":  total_helpers,
            "total_depts":    total_depts,
        })



# ══════════════════════════════════════════════════════════════════════════════
#  API — Extended Analytics (unique charts for analytics page)
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/analytics-extended")
def api_analytics_extended():
    """Provides unique chart data for the analytics page, distinct from dashboard."""
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    import datetime as dt
    import calendar

    date_from = request.args.get("date_from", "")
    date_to   = request.args.get("date_to", "")
    dept_id   = request.args.get("dept_id", "")

    with get_db_ctx() as db:
        today = dt.date.today()

        if date_from and date_to:
            try:
                d_from = dt.datetime.strptime(date_from, "%Y-%m-%d").date()
                d_to   = dt.datetime.strptime(date_to,   "%Y-%m-%d").date()
            except Exception:
                d_from = today - dt.timedelta(days=29)
                d_to   = today
        else:
            d_from = today - dt.timedelta(days=29)
            d_to   = today

        # 1. Patient Age Group Distribution (pie/bar)
        from sqlalchemy import case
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
        age_labels = list(age_groups.keys())
        age_counts = list(age_groups.values())

        # 2. Gender Distribution (pie)
        gender_rows = db.query(Patient.Gender, func.count(Patient.patient_Id))            .filter(Patient.Gender != None)            .group_by(Patient.Gender).all()
        gender_labels = [r[0] for r in gender_rows]
        gender_counts = [r[1] for r in gender_rows]

        # 3. Monthly Patient Registrations (last 6 months, bar)
        reg_labels, reg_counts = [], []
        for i in range(5, -1, -1):
            year  = today.year
            month = today.month - i
            while month <= 0:
                month += 12
                year  -= 1
            m_start = dt.date(year, month, 1)
            m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
            cnt = db.query(func.count(Patient.patient_Id))                .filter(func.date(Patient.registration_date) >= m_start,
                        func.date(Patient.registration_date) <= m_end).scalar() or 0
            reg_labels.append(m_start.strftime("%b %Y"))
            reg_counts.append(cnt)

        # 4. Appointment Status by Department (stacked - labels + datasets)
        dept_rows_all = db.query(Department.dept_Name, func.count(Appointment.appointment_Id))            .join(Doctor, Doctor.dept_Id == Department.dept_Id)            .join(Appointment, Appointment.doct_Id == Doctor.doct_Id)            .filter(Appointment.appointment_Date.between(d_from, d_to))            .group_by(Department.dept_Name).all()
        dept_appt_labels = [r[0] for r in dept_rows_all]
        dept_appt_counts = [r[1] for r in dept_rows_all]

        # 5. Bill Status Distribution (bar)
        bill_status_rows = db.query(Bill.status, func.count(Bill.bill_id))            .group_by(Bill.status).all()
        bill_status_labels = [r[0] or "Unknown" for r in bill_status_rows]
        bill_status_counts = [r[1] for r in bill_status_rows]

        # 6. Revenue vs Billed (dual bar - last 6 months)
        rev_billed_labels, rev_billed_data, rev_paid_data = [], [], []
        for i in range(5, -1, -1):
            year  = today.year
            month = today.month - i
            while month <= 0:
                month += 12
                year  -= 1
            m_start = dt.date(year, month, 1)
            m_end   = m_start.replace(day=calendar.monthrange(year, month)[1])
            billed = db.query(func.coalesce(func.sum(Bill.total_amount), 0))                .filter(func.date(Bill.created_at) >= m_start,
                        func.date(Bill.created_at) <= m_end).scalar() or 0
            paid = db.query(func.coalesce(func.sum(Payment.amount), 0))                .filter(Payment.paid_at != None,
                        func.date(Payment.paid_at) >= m_start,
                        func.date(Payment.paid_at) <= m_end).scalar() or 0
            rev_billed_labels.append(m_start.strftime("%b %Y"))
            rev_billed_data.append(float(billed))
            rev_paid_data.append(float(paid))

        # 7. Top 10 doctors by revenue collected
        from sqlalchemy import cast, Float
        doc_rev_rows = db.query(
            (Doctor.FName + " " + Doctor.LName).label("name"),
            func.coalesce(func.sum(Payment.amount), 0).label("rev")
        ).join(Appointment, Appointment.doct_Id == Doctor.doct_Id)         .join(Bill, Bill.appointment_Id == Appointment.appointment_Id)         .join(Payment, Payment.bill_id == Bill.bill_id)         .filter(Payment.paid_at != None)         .group_by(Doctor.doct_Id, Doctor.FName, Doctor.LName)         .order_by(func.sum(Payment.amount).desc())         .limit(10).all()
        doc_rev_labels = ["Dr. " + r[0] for r in doc_rev_rows]
        doc_rev_data   = [float(r[1]) for r in doc_rev_rows]

        # 8. Appointment mode (In-Person vs Online, etc.)
        mode_rows = db.query(Appointment.mode_of_appointment, func.count(Appointment.appointment_Id))            .filter(Appointment.appointment_Date.between(d_from, d_to))            .group_by(Appointment.mode_of_appointment).all()
        mode_labels = [r[0] or "In-Person" for r in mode_rows]
        mode_counts = [r[1] for r in mode_rows]

        return jsonify({
            "age_labels": age_labels, "age_counts": age_counts,
            "gender_labels": gender_labels, "gender_counts": gender_counts,
            "reg_labels": reg_labels, "reg_counts": reg_counts,
            "dept_appt_labels": dept_appt_labels, "dept_appt_counts": dept_appt_counts,
            "bill_status_labels": bill_status_labels, "bill_status_counts": bill_status_counts,
            "rev_billed_labels": rev_billed_labels,
            "rev_billed_data": rev_billed_data, "rev_paid_data": rev_paid_data,
            "doc_rev_labels": doc_rev_labels, "doc_rev_data": doc_rev_data,
            "mode_labels": mode_labels, "mode_counts": mode_counts,
        })

# ══════════════════════════════════════════════════════════════════════════════
#  API — Dept head check (used when adding doctor to verify uniqueness)
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/api/admin/doctors/check-dept-head")
def api_check_dept_head():
    # ── CHECK DEPT HEAD: Prevents two dept heads in the same department ──
    if session.get("role") != "Admin":
        return jsonify({"detail": "Forbidden"}), 403

    dept_id  = request.args.get("dept_id", "")
    excl_id  = request.args.get("exclude_doctor_id", "")   # for edit mode

    if not dept_id:
        return jsonify({"exists": False})

    with get_db_ctx() as db:
        q = db.query(Doctor).filter(
            Doctor.dept_Id    == int(dept_id),
            Doctor.is_dept_head == True
        )
        if excl_id:
            q = q.filter(Doctor.doct_Id != int(excl_id))

        head = q.first()
        if head:
            return jsonify({
                "exists":      True,
                "doctor_name": f"Dr. {head.FName} {head.LName}"
            })
        return jsonify({"exists": False})


# ══════════════════════════════════════════════════════════════════════════════
#  Route — Analytics page
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/analytics")
def analytics():
    # ── ANALYTICS PAGE: Dedicated full-page analytics view ──
    g = require_admin()
    if g: return g
    return render_template("admin/analytics.html")


# ══════════════════════════════════════════════════════════════════════════════
#  Leave Management
# ══════════════════════════════════════════════════════════════════════════════

@admin_bp.route("/leave-management")
def leave_management():
    g = require_admin()
    if g: return g
    return render_template("admin/leave_management.html")


@admin_bp.route("/api/admin/leaves")
def api_leaves_list():
    g = require_admin()
    if g: return g

    status   = request.args.get("status", "").strip()
    doctor_q = request.args.get("doctor", "").strip().lower()
    date_str = request.args.get("date", "").strip()

    with get_db_ctx() as db_sess:
        query = (
            db_sess.query(DoctorLeave, Doctor, Department)
            .join(Doctor,     DoctorLeave.doctor_id == Doctor.doct_Id)
            .join(Department, Doctor.dept_Id == Department.dept_Id)
        )

        if status:
            if status == "Pending":
                query = query.filter(
                    (DoctorLeave.status == "Pending") | (DoctorLeave.status == None)
                )
            else:
                query = query.filter(DoctorLeave.status == status)
        if date_str:
            try:
                d = datetime.date.fromisoformat(date_str)
                query = query.filter(DoctorLeave.leave_date == d)
            except ValueError:
                pass

        rows = query.order_by(DoctorLeave.created_at.desc()).all()

        items = []
        for leave, doc, dept in rows:
            name = f"Dr. {doc.FName} {doc.LName}"
            if doctor_q and doctor_q not in name.lower():
                continue
            items.append({
                "leave_Id":    leave.leave_Id,
                "doctor_name": name,
                "department":  dept.dept_Name,
                "leave_date":  str(leave.leave_date),
                "reason":      leave.reason or "",
                "status":      leave.status or "Pending",
                "admin_note":  leave.admin_note or "",
                "created_at":  leave.created_at.strftime("%d %b %Y") if leave.created_at else "",
            })

        all_leaves = db_sess.query(DoctorLeave).all()
        stats = {
            "Pending":  sum(1 for l in all_leaves if (l.status or "Pending") == "Pending"),
            "Approved": sum(1 for l in all_leaves if l.status == "Approved"),
            "Rejected": sum(1 for l in all_leaves if l.status == "Rejected"),
            "Total":    len(all_leaves),
        }

        return jsonify({"items": items, "stats": stats})


@admin_bp.route("/api/admin/leaves/<int:leave_id>", methods=["PATCH"])
def api_leave_action(leave_id):
    g = require_admin()
    if g: return g

    body   = request.get_json(silent=True) or {}
    status = body.get("status", "").strip()
    note   = body.get("admin_note", "").strip()

    if status not in ("Approved", "Rejected"):
        return jsonify({"error": "status must be Approved or Rejected"}), 400

    with get_db_ctx() as db_sess:
        leave = db_sess.query(DoctorLeave).filter(DoctorLeave.leave_Id == leave_id).first()
        if not leave:
            return jsonify({"error": "Leave not found"}), 404

        leave.status     = status
        leave.admin_note = note or None
        leave.updated_at = datetime.datetime.utcnow()
        db_sess.commit()

    return jsonify({"message": f"Leave {status.lower()} successfully"})


@admin_bp.route("/api/public/doctor-available")
def api_doctor_available():
    """Returns {available: bool} for a given doctor + date."""
    doc_id   = request.args.get("doctor_id", "").strip()
    date_str = request.args.get("date", "").strip()

    if not doc_id or not date_str:
        return jsonify({"available": True})

    try:
        check_date = datetime.date.fromisoformat(date_str)
    except ValueError:
        return jsonify({"available": True})

    with get_db_ctx() as db_sess:
        leave = db_sess.query(DoctorLeave).filter(
            DoctorLeave.doctor_id == int(doc_id),
            DoctorLeave.leave_date == check_date,
            DoctorLeave.status == "Approved"
        ).first()

    return jsonify({"available": leave is None})
