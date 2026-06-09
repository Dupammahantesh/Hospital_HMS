from flask import Blueprint, render_template, request, session, redirect, url_for, jsonify
from sqlalchemy.orm import Session
from database import get_db
from models import User, Patient, AuditLog, Role
from config import SECRET_KEY
import datetime
from werkzeug.security import check_password_hash, generate_password_hash

common_bp = Blueprint("common", __name__)

# ── Helpers ───────────────────────────────────────────────────────────────────

def hash_password(pwd: str) -> str:
    return generate_password_hash(pwd)

def log_action(db: Session, user_id, user_name, role, action, entity=None, detail=None):
    db.add(AuditLog(
        user_id=user_id, user_name=user_name, role=role,
        action=action, entity=entity, detail=detail,
        timestamp=datetime.datetime.now()
    ))
    db.commit()

ROLE_MAP = {1: "Admin", 2: "Doctor", 3: "Receptionist", 4: "Nurse",
            5: "Patient", 6: "Helper", 7: "Auditor"}

ROLE_HOME = {
    "Admin"        : "/admin/dashboard",
    "Doctor"       : "/doctor/appointments",
    "Receptionist" : "/receptionist/dashboard",
    "Patient"      : "/patient/profile",
    "Auditor"      : "/auditor/dashboard",
    "Nurse"        : "/doctor/calendar",
    "Helper"       : "/doctor/calendar",
}


# ── Login ─────────────────────────────────────────────────────────────────────

@common_bp.route("/dashboard")
def index():
    if "user_id" in session:
        role = session.get("role", "")
        return redirect(ROLE_HOME.get(role, "/login"))
    return redirect("/login")

@common_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("common/login.html")

    email    = request.form.get("email", "").strip()
    password = request.form.get("password", "")

    db = next(get_db())
    user = db.query(User).filter(
    User.Email.ilike(email),
    User.is_active == True
    ).first()

    print("Entered Email:", email)
    print("User Found:", user)

    if not user or not check_password_hash(user.Password, password):
        return render_template("common/login.html", error="Invalid email or password.")

    role_name = ROLE_MAP.get(user.Role_ID, "Unknown")
    initials  = "".join(w[0].upper() for w in (user.Name or "U").split()[:2])

    session["user_id"]       = user.User_ID
    session["user_name"]     = user.Name
    session["user_initials"] = initials
    session["role"]          = role_name
    session["role_id"]       = user.Role_ID
    session["entity_id"]     = user.Linked_Entity_ID

    log_action(db, user.User_ID, user.Name, role_name, "LOGIN",
               entity="Session", detail=f"Login from {request.remote_addr}")

    return redirect(ROLE_HOME.get(role_name, "/login"))

# ── Logout ────────────────────────────────────────────────────────────────────

@common_bp.route("/logout")
def logout():
    db = next(get_db())
    if "user_id" in session:
        log_action(db, session["user_id"], session.get("user_name",""),
                   session.get("role",""), "LOGOUT", entity="Session")
    session.clear()
    return redirect("/login")

# ── Self-register (Patient) ───────────────────────────────────────────────────

@common_bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("public/register.html")

    data     = request.form
    fname    = data.get("fname","").strip()
    lname    = data.get("lname","").strip()
    dob      = data.get("dob")
    gender   = data.get("gender","")
    phone    = data.get("phone","").strip()
    address  = data.get("address","").strip()
    email    = data.get("email","").strip()
    password = data.get("password","")

    if not all([fname, lname, dob, gender, phone]):
        return render_template("public/register.html", error="Please fill all required fields.")

    db = next(get_db())

    existing_user = db.query(User).filter(User.Email == email).first()

    try:
        dob_date = datetime.date.fromisoformat(dob)
    except ValueError:
        return render_template("public/register.html", error="Invalid date of birth.")

    # Create patient record
    patient = Patient(
    FName=fname,
    LName=lname,
    Gender=gender,
    Date_Of_Birth=dob_date,
    contact_No=phone,
    pt_Address=address,
    blood_group=data.get("blood_group"),  # ✅ correct
    email=email                           # ✅ correct
)
    db.add(patient)
    db.flush()

    # Create user account if email provided
    # If user already exists → link to that user
    if existing_user:
        patient.User_ID = existing_user.User_ID

    # Else → create new user
    elif email and password:
        user = User(
            Email=email,
            Password=hash_password(password),
            Name=f"{fname} {lname}",
            Role_ID=5,
            Linked_Entity_ID=patient.patient_Id,
            is_active=True
        )
        db.add(user)
        db.flush()
        patient.User_ID = user.User_ID

    db.commit()
    return redirect("/login")

# ── Change password (API) ─────────────────────────────────────────────────────

@common_bp.route("/api/auth/change-password", methods=["POST"])
def change_password():
    if "user_id" not in session:
        return jsonify({"detail": "Not authenticated"}), 401

    body    = request.get_json() or {}
    curr    = body.get("current_password","")
    new_pwd = body.get("new_password","")

    if not curr or not new_pwd:
        return jsonify({"detail": "Both fields required"}), 400
    if len(new_pwd) < 8:
        return jsonify({"detail": "Password must be at least 8 characters"}), 400

    db   = next(get_db())
    user = db.query(User).filter(User.User_ID == session["user_id"]).first()
    if not user or not check_password_hash(user.Password, curr):
        return jsonify({"detail": "Current password is incorrect"}), 400

    user.Password = hash_password(new_pwd)
    db.commit()
    log_action(db, user.User_ID, user.Name, session.get("role",""), "CHANGE_PASSWORD")
    return jsonify({"ok": True})

# ── Forgot Password ────────────────────────────────────────────────────────────

@common_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "GET":
        return render_template("common/forgot_password.html")

    email        = request.form.get("email", "").strip()
    new_password = request.form.get("new_password", "")
    confirm_pwd  = request.form.get("confirm_password", "")

    # Basic validations
    if not email or not new_password or not confirm_pwd:
        return render_template("common/forgot_password.html",
                               error="All fields are required.",
                               email_val=email)

    if new_password != confirm_pwd:
        return render_template("common/forgot_password.html",
                               error="Passwords do not match.",
                               email_val=email)

    if len(new_password) < 8:
        return render_template("common/forgot_password.html",
                               error="Password must be at least 8 characters.",
                               email_val=email)

    db   = next(get_db())
    user = db.query(User).filter(User.Email.ilike(email)).first()

    if not user:
        return render_template("common/forgot_password.html",
                               error="No account found with that email address.",
                               email_val=email)

    # Update password
    user.Password = generate_password_hash(new_password)
    db.commit()

    log_action(db, user.User_ID, user.Name,
               ROLE_MAP.get(user.Role_ID, "Unknown"),
               "FORGOT_PASSWORD_RESET",
               entity="User", detail=f"Password reset for {email}")

    return render_template("common/forgot_password.html", success=True)
