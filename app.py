import os
import re
import secrets
import hashlib
import hmac
import ipaddress
import time
import uuid
from io import BytesIO
from datetime import datetime
from urllib.parse import urlsplit

from dotenv import load_dotenv
from sqlalchemy import update

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(PROJECT_DIR, ".env"))

from flask import (Flask, render_template, request, redirect, url_for,
                    session, flash, jsonify, send_file, abort)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

from database import (db, get_database_uri, AdminUser, HRUser, Job, Candidate, CandidateAccount,
                      Application, ApplicationDocument, FairnessDisclosure, ApplicationStatusHistory, SelectionDecision,
                      Notification, AuditLog, Company)
from utils.parser import parse_resume, extract_skills, extract_education
from utils.matcher import compute_ats_score, skill_gap, rank_candidates
from utils.summarizer import summarize_resume
from utils.questions import generate_questions
from utils.pdf_report import generate_report, generate_recruitment_report
from utils.scheduler import (generate_ics, send_interview_email, send_password_reset_email,
                             send_phone_verification_sms, send_decision_email, send_new_job_alert)
from utils.fairness import calculate_fairness_audit

BASE_DIR = PROJECT_DIR
PUBLIC_SITE_URL = (
    os.environ.get("PUBLIC_SITE_URL") or "https://ai-smart-recruitment-8lda.onrender.com"
).rstrip("/")
# DATA_DIR lets you point uploads/reports/the SQLite DB at a persistent
# disk (e.g. Render Disks, mounted at /var/data) so they survive
# redeploys. Defaults to the project folder for local development.
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
REPORT_DIR = os.path.join(DATA_DIR, "reports")
ALLOWED_EXT = {"pdf", "docx", "doc", "txt"}
ALLOWED_APPLICATION_DOCUMENT_EXT = ALLOWED_EXT | {"jpg", "jpeg", "png"}
ORAL_TEST_QUESTIONS = [
    "Please introduce yourself and explain what interests you about this role.",
    "Describe a time you explained a complicated idea clearly to another person.",
    "Tell us how you would respond to a disagreement with a teammate.",
    "How would you make sure you understood a customer's or colleague's needs?",
    "Describe a situation where you had to listen carefully before responding.",
]

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
if not os.environ.get("SECRET_KEY"):
    app.logger.warning("SECRET_KEY is unset; generated an ephemeral key for this process.")
app.config["SQLALCHEMY_DATABASE_URI"] = get_database_uri(DATA_DIR)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10MB
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get(
    "SESSION_COOKIE_SECURE", "1" if os.environ.get("RENDER") else "0"
) == "1"

db.init_app(app)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(REPORT_DIR, exist_ok=True)


@app.context_processor
def inject_today():
        return {
        "today": datetime.utcnow().date().isoformat(),
        "site_url": PUBLIC_SITE_URL,
        }
os.makedirs(os.path.join(DATA_DIR, "instance"), exist_ok=True)


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def allowed_application_document(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_APPLICATION_DOCUMENT_EXT
    )


def save_application_document(application, uploaded_file, document_type):
    safe_name = secure_filename(uploaded_file.filename)
    if not safe_name:
        raise ValueError("A document has an invalid filename.")
    stored_filename = f"{uuid.uuid4().hex}_{safe_name}"
    stored_path = os.path.join(UPLOAD_DIR, stored_filename)
    try:
        uploaded_file.save(stored_path)
    except OSError:
        if os.path.isfile(stored_path):
            os.remove(stored_path)
        raise
    db.session.add(ApplicationDocument(
        application_id=application.id,
        document_type=document_type,
        original_filename=safe_name,
        stored_filename=stored_filename,
    ))
    return stored_path


def current_hr():
    uid = session.get("hr_user_id")
    user = HRUser.query.get(uid) if uid else None
    if (
        not user
        or not user.is_active
        or session.get("hr_session_nonce") != user.session_nonce
    ):
        return None
    return user


def current_candidate():
    account_id = session.get("candidate_account_id")
    account = CandidateAccount.query.get(account_id) if account_id else None
    if (
        not account
        or not account.is_active
        or session.get("candidate_session_nonce") != account.session_nonce
    ):
        return None
    return account


def notify_registered_candidates_of_new_job(job):
    job_url = url_for("apply", job_id=job.id, _external=True)
    sent = 0
    accounts = CandidateAccount.query.filter_by(
        is_active=True,
        job_alerts_enabled=True,
    ).all()
    seen_emails = set()

    for account in accounts:
        email = (account.email or "").strip()
        if not email or email.lower() in seen_emails:
            continue
        seen_emails.add(email.lower())
        candidate_name = account.candidate.name if account.candidate else None
        if account.candidate:
            db.session.add(Notification(
                candidate_id=account.candidate.id,
                title=f"New job: {job.title}",
                message=f"{job.company} posted a new vacancy. View the role and apply.",
                notification_type="new_job",
            ))
        sent += 1
        send_new_job_alert(
            email,
            candidate_name,
            job.title,
            job.company,
            job_url,
        )
    db.session.commit()

    return sent


def current_admin():
    admin_id = session.get("admin_user_id")
    admin = AdminUser.query.get(admin_id) if admin_id else None
    if not admin or session.get("admin_session_nonce") != admin.session_nonce:
        return None
    return admin


def hr_job_or_404(job_id):
    hr = current_hr()
    job = Job.query.get_or_404(job_id)
    if not hr or hr.role != "hr" or job.created_by != hr.id:
        abort(403)
    return hr, job


def manager_job_or_404(job_id):
    manager = current_hr()
    job = Job.query.get_or_404(job_id)
    if not manager or manager.role != "manager" or job.assigned_manager_id != manager.id:
        abort(403)
    return manager, job


def hr_application_or_404(app_id):
    hr = current_hr()
    application = Application.query.get_or_404(app_id)
    if not hr or hr.role != "hr" or application.job.created_by != hr.id:
        abort(403)
    return hr, application


def manager_application_or_404(app_id):
    manager = current_hr()
    application = Application.query.get_or_404(app_id)
    if (
        not manager
        or manager.role != "manager"
        or application.job.assigned_manager_id != manager.id
    ):
        abort(403)
    return manager, application


def candidate_application_or_404(app_id):
    account = current_candidate()
    application = Application.query.get_or_404(app_id)
    if not account or application.candidate_id != account.candidate_id:
        abort(403)
    return application


def accessible_application_or_404(app_id):
    application = Application.query.get_or_404(app_id)
    if current_admin():
        return application
    hr = current_hr()
    if hr and hr.role == "hr" and application.job.created_by == hr.id:
        return application
    if hr and hr.role == "manager" and application.job.assigned_manager_id == hr.id:
        return application
    account = current_candidate()
    if account and application.candidate_id == account.candidate_id:
        return application
    abort(403)


def _safe_next_url(value):
    if value and value.startswith("/") and not value.startswith("//") \
            and not urlsplit(value).netloc and "\\" not in value:
        return value
    return url_for("candidate_dashboard")


def _password_reset_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="candidate-password-reset")


def _staff_password_reset_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="staff-password-reset")


def _admin_password_reset_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="admin-password-reset")


def local_admin_password_reset_enabled():
    if os.environ.get("ADMIN_LOCAL_PASSWORD_RESET") != "1" or os.environ.get("RENDER"):
        return False
    try:
        remote_is_local = ipaddress.ip_address(request.remote_addr or "").is_loopback
    except ValueError:
        return False
    host = urlsplit(f"//{request.host}").hostname
    return remote_is_local and host in ("localhost", "127.0.0.1", "::1")


def password_matches(stored_password, supplied_password):
    if stored_password and stored_password.startswith(("pbkdf2:", "scrypt:")):
        return check_password_hash(stored_password, supplied_password)
    return stored_password == supplied_password


def valid_password(password):
    return (
        len(password) >= 10
        and re.search(r"[A-Z]", password)
        and re.search(r"[a-z]", password)
        and re.search(r"\d", password)
        and re.search(r"[^A-Za-z0-9]", password)
    )


def valid_email(email):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""))


def valid_phone(phone):
    if not phone:
        return True
    digits = phone[1:] if phone.startswith("+") else phone
    return digits.isdigit() and 7 <= len(digits) <= 15


def registered_companies():
    names = {company.name.strip() for company in Company.query.all() if company.name.strip()}
    names.update(
        staff.company.strip() for staff in HRUser.query.all()
        if staff.company and staff.company.strip() and staff.company.strip().lower() != "your company"
    )
    names.update(
        job.company.strip() for job in Job.query.all()
        if job.company and job.company.strip() and job.company.strip().lower() != "your company"
    )
    return sorted(names, key=str.casefold)


def company_managers(company):
    normalized_company = (company or "").strip().casefold()
    return [
        manager for manager in HRUser.query.filter_by(role="manager").order_by(HRUser.username).all()
        if (manager.company or "").strip().casefold() == normalized_company
    ]


def assigned_manager_id(form_value, company):
    if not form_value:
        return None
    try:
        manager_id = int(form_value)
    except (TypeError, ValueError):
        raise ValueError("Choose a valid line manager.")
    if not any(manager.id == manager_id for manager in company_managers(company)):
        raise ValueError("Choose a line manager from your company.")
    return manager_id


def record_application_status(application, new_status, hr=None, reason=None, admin=None):
    old_status = application.status
    if old_status == new_status:
        return
    db.session.add(ApplicationStatusHistory(
        application_id=application.id,
        from_status=old_status,
        to_status=new_status,
        reason=reason,
        changed_by=hr.id if hr else None,
        changed_by_admin_id=admin.id if admin else None,
    ))
    application.status = new_status
    application.status_reason = reason


def record_audit(hr, action, entity_type, entity_id, metadata=None, admin=None):
    import json
    db.session.add(AuditLog(
        hr_id=hr.id if hr else None,
        admin_id=admin.id if admin else None,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        metadata_json=json.dumps(metadata or {}),
    ))


# ---------------------------------------------------------------- landing
@app.route("/")
def index():
    return redirect(url_for("about"))


@app.route("/robots.txt")
def robots_txt():
    return app.response_class(
        response=(
            "User-agent: *\n"
            "Allow: /\n"
            f"Sitemap: {PUBLIC_SITE_URL}/sitemap.xml\n"
        ),
        mimetype="text/plain",
    )


@app.route("/sitemap.xml")
def sitemap_xml():
    pages = [
        f"{PUBLIC_SITE_URL}{url_for('about')}",
        f"{PUBLIC_SITE_URL}{url_for('jobs_list')}",
    ]
    return app.response_class(
        response=render_template("sitemap.xml", pages=pages),
        mimetype="application/xml",
    )


@app.route("/about")
def about():
    return render_template("about.html")


# ---------------------------------------------------------------- HR auth
@app.route("/hr/signup", methods=["GET", "POST"])
def hr_signup():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        email = request.form.get("email", "").strip().lower()
        company = request.form.get("company", "Your Company").strip()
        if not valid_email(email):
            flash("Enter a valid work email address for password recovery.", "error")
            return redirect(url_for("hr_signup"))
        if not valid_password(password):
            flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
            return redirect(url_for("hr_signup"))
        if HRUser.query.filter_by(username=username).first():
            flash("Username already exists.", "error")
            return redirect(url_for("hr_signup"))
        if HRUser.query.filter_by(email=email).first():
            flash("An account already uses that email address.", "error")
            return redirect(url_for("hr_signup"))
        user = HRUser(
            username=username, password=generate_password_hash(password),
            company=company, email=email,
        )
        db.session.add(user)
        db.session.commit()
        session.pop("candidate_account_id", None)
        session.pop("candidate_session_nonce", None)
        session.pop("admin_user_id", None)
        session["hr_user_id"] = user.id
        session["hr_role"] = user.role
        session["hr_session_nonce"] = user.session_nonce
        return redirect(url_for("hr_dashboard"))
    return render_template("hr_signup.html", companies=registered_companies())


@app.route("/hr/login", methods=["GET", "POST"])
def hr_login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        user = HRUser.query.filter_by(username=username).first()
        if (
            not user
            or user.role != "hr"
            or not user.is_active
            or not password_matches(user.password, password)
        ):
            flash("Invalid credentials.", "error")
            return redirect(url_for("hr_login"))
        if not user.password.startswith(("pbkdf2:", "scrypt:")):
            user.password = generate_password_hash(password)
            db.session.commit()
        session.pop("candidate_account_id", None)
        session.pop("candidate_session_nonce", None)
        session.pop("admin_user_id", None)
        session["hr_user_id"] = user.id
        session["hr_role"] = user.role
        session["hr_session_nonce"] = user.session_nonce
        return redirect(url_for("hr_dashboard"))
    return render_template("hr_login.html")


@app.route("/hr/logout")
def hr_logout():
    session.pop("hr_user_id", None)
    session.pop("hr_role", None)
    session.pop("hr_session_nonce", None)
    return redirect(url_for("index"))


@app.route("/manager/login", methods=["GET", "POST"])
def manager_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        manager = HRUser.query.filter_by(username=username, role="manager").first()
        if (
            not manager
            or not manager.is_active
            or not password_matches(manager.password, password)
        ):
            flash("Invalid manager credentials.", "error")
            return redirect(url_for("manager_login"))
        if not manager.password.startswith(("pbkdf2:", "scrypt:")):
            manager.password = generate_password_hash(password)
            db.session.commit()
        session.pop("candidate_account_id", None)
        session.pop("candidate_session_nonce", None)
        session.pop("admin_user_id", None)
        session["hr_user_id"] = manager.id
        session["hr_role"] = manager.role
        session["hr_session_nonce"] = manager.session_nonce
        return redirect(url_for("manager_dashboard"))
    return render_template("manager_login.html")


@app.route("/manager/logout")
def manager_logout():
    session.pop("hr_user_id", None)
    session.pop("hr_role", None)
    session.pop("hr_session_nonce", None)
    return redirect(url_for("index"))


# ---------------------------------------------------------------- candidate auth / profile
@app.route("/candidate/signup", methods=["GET", "POST"])
def candidate_signup():
    next_url = request.args.get("next", "")
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "")
        if not name or email.count("@") != 1 or "." not in email.rsplit("@", 1)[-1]:
            flash("Enter your name and a valid email address.", "error")
            return render_template("candidate_signup.html", next_url=next_url)
        if phone and not valid_phone(phone):
            flash("Phone number may start with '+' and must contain 7 to 15 digits.", "error")
            return render_template("candidate_signup.html", next_url=next_url)
        if not valid_password(password):
            flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
            return render_template("candidate_signup.html", next_url=next_url)
        if CandidateAccount.query.filter_by(email=email).first():
            flash("An account already exists for that email. Please log in.", "error")
            return redirect(url_for("candidate_login", next=next_url))

        candidate = Candidate.query.filter(db.func.lower(Candidate.email) == email).first()
        if candidate and (candidate.account or candidate.applications):
            candidate = None
        if candidate is None:
            candidate = Candidate(name=name, email=email, phone=phone or None)
            db.session.add(candidate)
            db.session.flush()
        else:
            candidate.name = name
            candidate.phone = phone or candidate.phone
            candidate.email = email
        account = CandidateAccount(
            candidate_id=candidate.id,
            email=email,
            password=generate_password_hash(password),
            job_alerts_enabled=request.form.get("job_alerts") == "1",
        )
        db.session.add(account)
        db.session.commit()
        session.pop("hr_user_id", None)
        session.pop("hr_role", None)
        session.pop("hr_session_nonce", None)
        session.pop("admin_user_id", None)
        session["candidate_account_id"] = account.id
        session["candidate_session_nonce"] = account.session_nonce
        return redirect(_safe_next_url(next_url))
    return render_template("candidate_signup.html", next_url=next_url)


@app.route("/candidate/login", methods=["GET", "POST"])
def candidate_login():
    next_url = request.args.get("next", "")
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "")
        account = CandidateAccount.query.filter_by(email=email).first()
        if (
            not account
            or not account.is_active
            or not check_password_hash(account.password, password)
        ):
            flash("Invalid email or password.", "error")
            return render_template("candidate_login.html", next_url=next_url)
        session.pop("hr_user_id", None)
        session.pop("hr_role", None)
        session.pop("hr_session_nonce", None)
        session.pop("admin_user_id", None)
        session["candidate_account_id"] = account.id
        session["candidate_session_nonce"] = account.session_nonce
        return redirect(_safe_next_url(next_url))
    return render_template("candidate_login.html", next_url=next_url)


@app.route("/candidate/logout")
def candidate_logout():
    session.pop("candidate_account_id", None)
    session.pop("candidate_session_nonce", None)
    return redirect(url_for("index"))


@app.route("/candidate/password-reset", methods=["GET", "POST"])
def candidate_password_reset_request():
    if request.method == "POST":
        method = request.form.get("method", "email")

        if method == "phone":
            phone = request.form.get("phone", "").strip()
            account = None
            if valid_phone(phone):
                phone_digits = phone[1:] if phone.startswith("+") else phone
                for candidate in Candidate.query.filter(Candidate.phone.isnot(None)).all():
                    candidate_phone = candidate.phone.strip()
                    candidate_digits = candidate_phone[1:] if candidate_phone.startswith("+") else candidate_phone
                    if candidate_digits == phone_digits:
                        account = candidate.account
                        break

            if account:
                code = f"{secrets.randbelow(1000000):06d}"
                session["password_reset_account_id"] = account.id
                session["password_reset_code"] = hashlib.sha256(code.encode("utf-8")).hexdigest()
                session["password_reset_expires"] = time.time() + 600
                session.pop("password_reset_attempts", None)

                sms_sent = send_phone_verification_sms(phone, code)
                if sms_sent:
                    flash("A 6-digit verification code was sent to your phone.", "success")
                elif os.environ.get("RENDER"):
                    app.logger.warning("Password reset SMS delivery is unavailable or failed.")
                    flash("SMS delivery is unavailable. Please try email reset.", "error")
                    session.pop("password_reset_account_id", None)
                    session.pop("password_reset_code", None)
                    session.pop("password_reset_expires", None)
                else:
                    app.logger.warning("TWILIO credentials are not configured; showing local development verification code.")
                    flash(f"Development verification code: {code}", "success")
                if session.get("password_reset_account_id"):
                    return redirect(url_for("candidate_phone_password_reset_verify"))
            else:
                flash("If a registered phone number is entered, a verification code will be sent.", "success")
            return redirect(url_for("candidate_password_reset_request"))

        email = request.form.get("email", "").strip().lower()
        account = CandidateAccount.query.filter_by(email=email).first()
        if account:
            account.reset_nonce = uuid.uuid4().hex
            db.session.commit()
            token = _password_reset_serializer().dumps({
                "account_id": account.id,
                "nonce": account.reset_nonce,
            })
            reset_url = url_for("candidate_password_reset", token=token, _external=True)
            if not send_password_reset_email(account.email, reset_url):
                app.logger.warning("Password reset email delivery is unavailable or failed.")
        flash("If an account exists for that email, password reset instructions will be sent.", "success")
        return redirect(url_for("candidate_login"))
    return render_template("candidate_password_reset_request.html")


@app.route("/candidate/password-reset/phone", methods=["GET", "POST"])
def candidate_phone_password_reset_verify():
    account_id = session.get("password_reset_account_id")
    code_hash = session.get("password_reset_code")
    expires = session.get("password_reset_expires")
    if not account_id or not code_hash or not expires:
        return redirect(url_for("candidate_password_reset_request"))

    account = CandidateAccount.query.get(account_id)
    if not account:
        session.pop("password_reset_account_id", None)
        session.pop("password_reset_code", None)
        session.pop("password_reset_expires", None)
        return redirect(url_for("candidate_password_reset_request"))

    if request.method == "POST":
        if time.time() > expires:
            for key in ("password_reset_account_id", "password_reset_code", "password_reset_expires", "password_reset_attempts"):
                session.pop(key, None)
            flash("The verification code expired. Please request a new code.", "error")
            return redirect(url_for("candidate_password_reset_request"))

        entered_code = request.form.get("code", "").strip()
        password = request.form.get("password", "")
        supplied_hash = hashlib.sha256(entered_code.encode("utf-8")).hexdigest()
        attempts = session.get("password_reset_attempts", 0)

        if not hmac.compare_digest(supplied_hash, code_hash):
            attempts += 1
            session["password_reset_attempts"] = attempts
            if attempts >= 5:
                for key in ("password_reset_account_id", "password_reset_code", "password_reset_expires", "password_reset_attempts"):
                    session.pop(key, None)
                flash("Too many incorrect attempts. Please request a new code.", "error")
                return redirect(url_for("candidate_password_reset_request"))
            flash("Invalid verification code.", "error")
            return render_template("candidate_phone_password_reset.html")

        if not valid_password(password):
            flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
            return render_template("candidate_phone_password_reset.html")

        account.password = generate_password_hash(password)
        account.reset_nonce = uuid.uuid4().hex
        account.session_nonce = uuid.uuid4().hex
        db.session.commit()
        for key in ("password_reset_account_id", "password_reset_code", "password_reset_expires", "password_reset_attempts"):
            session.pop(key, None)
        flash("Your password has been reset. Please log in.", "success")
        return redirect(url_for("candidate_login"))

    return render_template("candidate_phone_password_reset.html")


@app.route("/candidate/password-reset/<token>", methods=["GET", "POST"])
def candidate_password_reset(token):
    try:
        payload = _password_reset_serializer().loads(token, max_age=3600)
    except (BadSignature, SignatureExpired):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("candidate_password_reset_request"))
    if not isinstance(payload, dict):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("candidate_password_reset_request"))
    account_id = payload.get("account_id")
    if not isinstance(account_id, int):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("candidate_password_reset_request"))
    account = CandidateAccount.query.get(account_id)
    if not account or account.reset_nonce != payload.get("nonce"):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("candidate_password_reset_request"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if not valid_password(password):
            flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
            return render_template("candidate_password_reset.html", token=token)
        account.password = generate_password_hash(password)
        account.reset_nonce = uuid.uuid4().hex
        account.session_nonce = uuid.uuid4().hex
        db.session.commit()
        flash("Your password has been reset. Please log in.", "success")
        return redirect(url_for("candidate_login"))
    return render_template("candidate_password_reset.html", token=token)


@app.route("/staff/password-reset", methods=["GET", "POST"])
def staff_password_reset_request():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        staff = HRUser.query.filter_by(email=email).first() if valid_email(email) else None
        if staff and staff.role in ("hr", "manager"):
            if not staff.reset_nonce:
                staff.reset_nonce = uuid.uuid4().hex
            db.session.commit()
            token = _staff_password_reset_serializer().dumps({
                "staff_id": staff.id,
                "nonce": staff.reset_nonce,
            })
            reset_url = url_for("staff_password_reset", token=token, _external=True)
            if not send_password_reset_email(staff.email, reset_url):
                app.logger.warning("Staff password reset email delivery is unavailable or failed.")
        flash(
            "If that work email belongs to an HR or line-manager account, "
            "reset instructions will be sent when email delivery is configured.",
            "success",
        )
        return redirect(url_for("staff_password_reset_request"))
    return render_template("staff_password_reset_request.html")


@app.route("/staff/password-reset/<token>", methods=["GET", "POST"])
def staff_password_reset(token):
    try:
        payload = _staff_password_reset_serializer().loads(token, max_age=3600)
    except (BadSignature, SignatureExpired):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("staff_password_reset_request"))
    if not isinstance(payload, dict) or not isinstance(payload.get("staff_id"), int):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("staff_password_reset_request"))
    staff = HRUser.query.get(payload["staff_id"])
    nonce = payload.get("nonce")
    if (
        not staff
        or staff.role not in ("hr", "manager")
        or not staff.reset_nonce
        or not isinstance(nonce, str)
        or not hmac.compare_digest(staff.reset_nonce, nonce)
    ):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("staff_password_reset_request"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if not valid_password(password):
            flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
            return render_template("staff_password_reset.html", token=token)
        staff.password = generate_password_hash(password)
        staff.reset_nonce = uuid.uuid4().hex
        staff.session_nonce = uuid.uuid4().hex
        db.session.commit()
        if session.get("hr_user_id") == staff.id:
            session.pop("hr_user_id", None)
            session.pop("hr_role", None)
            session.pop("hr_session_nonce", None)
        flash("Your password has been reset. Please log in.", "success")
        login_endpoint = "manager_login" if staff.role == "manager" else "hr_login"
        return redirect(url_for(login_endpoint))
    return render_template("staff_password_reset.html", token=token)


@app.route("/candidate/dashboard")
def candidate_dashboard():
    account = current_candidate()
    if not account:
        return redirect(url_for("candidate_login", next=url_for("candidate_dashboard")))
    candidate = account.candidate
    applications = Application.query.filter_by(candidate_id=candidate.id).order_by(
        Application.created_at.desc()
    ).all()
    notifications = Notification.query.filter_by(candidate_id=candidate.id).order_by(
        Notification.created_at.desc()
    ).limit(10).all()
    return render_template(
        "candidate_dashboard.html", account=account, candidate=candidate,
        applications=applications, notifications=notifications,
    )


@app.route("/candidate/profile", methods=["GET", "POST"])
def candidate_profile():
    account = current_candidate()
    if not account:
        return redirect(url_for("candidate_login", next=url_for("candidate_profile")))
    candidate = account.candidate
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        resume_file = request.files.get("resume")
        resume_path = None
        parsed_resume = None
        if resume_file and resume_file.filename:
            if not allowed_file(resume_file.filename):
                flash("Upload a PDF, DOCX, or TXT resume.", "error")
                return redirect(url_for("candidate_profile"))
            filename = f"{uuid.uuid4().hex}_{secure_filename(resume_file.filename)}"
            resume_path = os.path.join(UPLOAD_DIR, filename)
            resume_file.save(resume_path)
            try:
                parsed_resume = parse_resume(resume_path)
            except Exception:
                app.logger.exception("Candidate profile resume parsing failed")
                if os.path.isfile(resume_path):
                    os.remove(resume_path)
                flash("We couldn't read that resume. Please upload a supported PDF, DOCX, or TXT file.", "error")
                return redirect(url_for("candidate_profile"))
        try:
            experience_years = float(request.form.get("experience_years") or 0)
            if experience_years < 0:
                raise ValueError
        except ValueError:
            if resume_path and os.path.isfile(resume_path):
                os.remove(resume_path)
            flash("Enter a non-negative number of years of experience.", "error")
            return redirect(url_for("candidate_profile"))
        if not name:
            if resume_path and os.path.isfile(resume_path):
                os.remove(resume_path)
            flash("Full name is required.", "error")
            return redirect(url_for("candidate_profile"))
        phone = request.form.get("phone", "").strip()
        if not valid_phone(phone):
            if resume_path and os.path.isfile(resume_path):
                os.remove(resume_path)
            flash("Phone number may start with '+' and must contain 7 to 15 digits.", "error")
            return redirect(url_for("candidate_profile"))
        candidate.name = name
        candidate.phone = phone or None
        skills = {
            skill.strip() for skill in request.form.get("skills", "").split(",") if skill.strip()
        }
        education = [item.strip() for item in request.form.get("education", "").splitlines() if item.strip()]
        if parsed_resume:
            skills.update(parsed_resume["skills"])
            education.extend(parsed_resume["education"])
            candidate.resume_path = resume_path
            candidate.raw_text = parsed_resume["raw_text"]
            experience_years = max(experience_years, parsed_resume["experience_years"])
        candidate.skills = sorted(skills)
        candidate.education = sorted(set(education))
        candidate.experience = [item.strip() for item in request.form.get("experience", "").splitlines()
                                if item.strip()]
        candidate.certifications = [
            item.strip() for item in request.form.get("certifications", "").splitlines() if item.strip()
        ]
        candidate.experience_years = experience_years
        account.job_alerts_enabled = request.form.get("job_alerts") == "1"
        db.session.commit()
        flash("Your profile has been updated.", "success")
        return redirect(url_for("candidate_profile"))
    return render_template("candidate_profile.html", account=account, candidate=candidate)


@app.route("/candidate/notifications/<int:notification_id>/read", methods=["POST"])
def mark_candidate_notification_read(notification_id):
    account = current_candidate()
    if not account:
        return redirect(url_for("candidate_login"))
    notification = Notification.query.get_or_404(notification_id)
    if notification.candidate_id != account.candidate_id:
        abort(403)
    notification.read_at = datetime.utcnow()
    db.session.commit()
    return redirect(url_for("candidate_dashboard"))


@app.route("/applications/<int:app_id>/resume")
def download_application_resume(app_id):
    application = accessible_application_or_404(app_id)
    return send_candidate_resume(application.candidate)


@app.route("/applications/<int:app_id>/documents/<int:document_id>")
def download_application_document(app_id, document_id):
    application = accessible_application_or_404(app_id)
    document = ApplicationDocument.query.get_or_404(document_id)
    if document.application_id != application.id:
        abort(404)
    upload_root = os.path.realpath(UPLOAD_DIR)
    stored_path = os.path.realpath(
        os.path.join(upload_root, document.stored_filename)
    )
    try:
        if os.path.commonpath([upload_root, stored_path]) != upload_root:
            abort(404)
    except ValueError:
        abort(404)
    if not os.path.isfile(stored_path):
        abort(404)
    return send_file(
        stored_path,
        as_attachment=True,
        download_name=document.original_filename,
    )


@app.route("/candidate/resume")
def download_candidate_resume():
    account = current_candidate()
    if not account:
        return redirect(url_for("candidate_login"))
    return send_candidate_resume(account.candidate)


def send_candidate_resume(candidate):
    if not candidate.resume_path or not os.path.isfile(candidate.resume_path):
        abort(404)
    upload_root = os.path.realpath(UPLOAD_DIR)
    resume_path = os.path.realpath(candidate.resume_path)
    try:
        if os.path.normcase(os.path.commonpath([upload_root, resume_path])) != os.path.normcase(upload_root):
            abort(404)
    except ValueError:
        abort(404)
    return send_file(
        resume_path, as_attachment=True,
        download_name=os.path.basename(resume_path).split("_", 1)[-1],
    )


# ---------------------------------------------------------------- HR dashboard / jobs
@app.route("/hr/dashboard")
def hr_dashboard():
    hr = current_hr()
    if not hr or hr.role != "hr":
        return redirect(url_for("hr_login"))
    jobs = Job.query.filter_by(created_by=hr.id).order_by(Job.created_at.desc()).all()
    all_applications = [application for job in jobs for application in job.applications]
    status_counts = {
        "awaiting": sum(a.status in ("Submitted", "Under Review", "Screened") for a in all_applications),
        "shortlisted": sum(a.status == "Shortlisted" for a in all_applications),
        "selected": sum(a.status == "Selected" for a in all_applications),
        "rejected": sum(a.status == "Rejected" for a in all_applications),
    }
    dashboard = {
        "total_vacancies": len(jobs),
        "active_vacancies": sum(j.status == "published" for j in jobs),
        "total_applications": len(all_applications),
        **status_counts,
        "unread_notifications": Notification.query.filter_by(hr_id=hr.id, read_at=None).count(),
    }
    recent_notifications = Notification.query.filter_by(hr_id=hr.id).order_by(
        Notification.created_at.desc()
    ).limit(5).all()
    job_stats = []
    for j in jobs:
        apps = j.applications
        scored_apps = [
            a for a in apps
            if a.verdict != "No requirements specified" and a.scoring_version != "legacy"
        ]
        scores = [a.ats_score for a in scored_apps]
        job_stats.append({
            "job": j,
            "count": len(apps),
            "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
            "top_score": round(max(scores), 1) if scores else None,
        })
    return render_template("hr_dashboard.html", hr=hr, job_stats=job_stats,
                           dashboard=dashboard, recent_notifications=recent_notifications)


@app.route("/manager/dashboard")
def manager_dashboard():
    manager = current_hr()
    if not manager or manager.role != "manager":
        return redirect(url_for("manager_login"))
    jobs = Job.query.filter_by(assigned_manager_id=manager.id).order_by(Job.created_at.desc()).all()
    job_stats = [
        {
            "job": job,
            "count": len(job.applications),
            "awaiting": sum(
                application.status in ("Submitted", "Under Review", "Screened")
                for application in job.applications
            ),
            "interviews": sum(
                application.interview_status == "Scheduled"
                for application in job.applications
            ),
        }
        for job in jobs
    ]
    return render_template("manager_dashboard.html", manager=manager, job_stats=job_stats)


@app.route("/manager/job/<int:job_id>")
def manager_job_detail(job_id):
    manager, job = manager_job_or_404(job_id)
    applications = rank_candidates([
        {
            "id": application.id,
            "candidate": application.candidate,
            "ats_score": application.ats_score,
            "verdict": application.verdict,
            "scoring_version": application.scoring_version,
            "status": application.status,
            "matched_skills": application.matched_skills,
            "missing_skills": application.missing_skills,
            "application": application,
        }
        for application in job.applications
    ])
    return render_template(
        "manager_job_detail.html", manager=manager, job=job, applications=applications
    )


@app.route("/hr/job/new", methods=["GET", "POST"])
def job_new():
    hr = current_hr()
    if not hr or hr.role != "hr":
        return redirect(url_for("hr_login"))
    managers = company_managers(hr.company)
    if request.method == "POST":
        title = request.form["title"].strip()
        company = request.form.get("company", hr.company or "").strip()
        description = request.form["description"].strip()
        try:
            required_experience = float(request.form.get("required_experience") or 0)
            available_positions = int(request.form.get("available_positions") or 1)
            if required_experience < 0 or available_positions < 1:
                raise ValueError
        except ValueError:
            flash("Enter a non-negative experience requirement and at least one position.", "error")
            return redirect(url_for("job_new"))
        if not title or not description:
            flash("Job title and description are required.", "error")
            return redirect(url_for("job_new"))
        if not company or len(company) > 120:
            flash("Enter an organisation/company name of at most 120 characters.", "error")
            return redirect(url_for("job_new"))
        qualifications = request.form.get("qualifications", "").strip()
        application_deadline = request.form.get("application_deadline", "").strip() or None
        if application_deadline:
            try:
                deadline_date = datetime.strptime(application_deadline, "%Y-%m-%d").date()
                if deadline_date < datetime.utcnow().date():
                    flash("The application deadline cannot be in the past.", "error")
                    return redirect(url_for("job_new"))
            except ValueError:
                flash("Enter a valid application deadline.", "error")
                return redirect(url_for("job_new"))
        status = request.form.get("status", "published")
        if status not in ("draft", "published", "closed"):
            status = "published"
        try:
            manager_id = assigned_manager_id(
                request.form.get("assigned_manager_id"), hr.company
            )
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("job_new"))

        req_skills = extract_skills(f"{description}\n{qualifications}")

        job = Job(title=title, company=company, description=description, required_experience=required_experience,
                  qualifications=qualifications, available_positions=available_positions,
                  application_deadline=application_deadline, status=status, created_by=hr.id,
                  assigned_manager_id=manager_id)
        job.required_skills = req_skills
        db.session.add(job)
        db.session.flush()
        record_audit(hr, "job.created", "job", job.id, {"status": job.status})
        db.session.commit()
        alert_count = notify_registered_candidates_of_new_job(job) if job.status == "published" else 0
        if job.status == "published":
            flash(
                f"Job posted. Auto-detected {len(req_skills)} required skills. "
                f"New-job alerts sent to {alert_count} registered candidate(s).",
                "success",
            )
        else:
            flash(f"Job posted. Auto-detected {len(req_skills)} required skills.", "success")
        return redirect(url_for("hr_dashboard"))
    return render_template(
        "job_new.html",
        hr=hr,
        managers=managers,
        companies=registered_companies(),
    )


@app.route("/hr/job/<int:job_id>")
def job_detail(job_id):
    hr, job = hr_job_or_404(job_id)
    query = request.args.get("q", "").strip().lower()
    status_filter = request.args.get("status", "").strip()
    applications = list(job.applications)
    if query:
        applications = [
            a for a in applications
            if query in (a.candidate.name or "").lower()
            or query in (a.candidate.email or "").lower()
        ]
    if status_filter:
        applications = [a for a in applications if a.status == status_filter]
    apps = rank_candidates([
        {
            "id": a.id, "candidate": a.candidate, "ats_score": a.ats_score,
            "verdict": a.verdict, "scoring_version": a.scoring_version,
            "status": a.status, "matched_skills": a.matched_skills,
            "missing_skills": a.missing_skills, "application": a
        } for a in applications
    ])
    chart_scores = [
        item["ats_score"] if item["verdict"] != "No requirements specified"
        and item["scoring_version"] != "legacy" else None
        for item in apps
    ]
    return render_template("job_detail.html", hr=hr, job=job, applications=apps,
                           chart_scores=chart_scores)


@app.route("/hr/job/<int:job_id>/candidate-performance.xlsx")
def download_candidate_performance(job_id):
    hr, job = hr_job_or_404(job_id)
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Candidate Performance"
    headers = [
        "Candidate",
        "Email",
        "Date of birth",
        "Application status",
        "ATS score",
        "ATS verdict",
        "Oral communication mark / 50",
        "Oral test status",
        "Oral test completed",
        "Application letter",
        "Transcripts / certificates",
        "CV",
        "Applied at",
    ]
    worksheet.append(headers)
    for cell in worksheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="24304A")
    worksheet["G1"].comment = Comment(
        "Automatic score based on transcript relevance to five prompts. "
        "It does not evaluate voice quality, pronunciation, or fluency and "
        "is not used in ATS scoring or candidate ranking.",
        "RecruitAI",
    )
    applications = Application.query.filter_by(job_id=job.id).order_by(
        Application.created_at.asc()
    ).all()
    record_audit(hr, "candidate_performance.exported", "job", job.id, {
        "application_count": len(applications),
    })
    db.session.commit()

    def safe_text(value):
        if value is None:
            return ""
        text_value = str(value)
        if text_value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + text_value
        return text_value

    for application in applications:
        documents = application.documents
        application_letters = [
            document.original_filename for document in documents
            if document.document_type == "application_letter"
        ]
        transcripts = [
            document.original_filename for document in documents
            if document.document_type == "transcript_or_certificate"
        ]
        resume_filename = (
            os.path.basename(application.candidate.resume_path).split("_", 1)[-1]
            if application.candidate.resume_path else ""
        )
        worksheet.append([
            safe_text(application.candidate.name),
            safe_text(application.candidate.email),
            application.candidate.date_of_birth.isoformat()
            if application.candidate.date_of_birth else "",
            safe_text(application.status),
            application.ats_score,
            safe_text(application.verdict),
            application.oral_test_score,
            (
                "Completed" if application.oral_test_completed_at
                else "Pending" if application.oral_test_required
                else "Not required (legacy application)"
            ),
            application.oral_test_completed_at.strftime("%Y-%m-%d %H:%M UTC")
            if application.oral_test_completed_at else "",
            safe_text(", ".join(application_letters)),
            safe_text(", ".join(transcripts)),
            safe_text(resume_filename),
            application.created_at.strftime("%Y-%m-%d %H:%M UTC")
            if application.created_at else "",
        ])
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column_cells in worksheet.columns:
        column_letter = column_cells[0].column_letter
        max_length = max(len(str(cell.value or "")) for cell in column_cells)
        worksheet.column_dimensions[column_letter].width = min(max(max_length + 2, 14), 42)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = secure_filename(f"{job.title}_candidate_performance.xlsx")
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/fairness/job/<int:job_id>")
def job_fairness_audit(job_id):
    admin = current_admin()
    hr = current_hr()
    if admin:
        job = Job.query.get_or_404(job_id)
    elif hr and hr.role == "hr":
        _, job = hr_job_or_404(job_id)
    else:
        abort(403)
    audit = calculate_fairness_audit(job.applications)
    return render_template(
        "fairness_audit.html", job=job, audit=audit,
        viewer="System administrator" if admin else "HR officer",
    )


@app.route("/hr/job/<int:job_id>/edit", methods=["GET", "POST"])
def job_edit(job_id):
    hr, job = hr_job_or_404(job_id)
    managers = company_managers(hr.company)
    if request.method == "POST":
        title = request.form["title"].strip()
        company = request.form.get("company", job.company or "").strip()
        description = request.form["description"].strip()
        try:
            required_experience = float(request.form.get("required_experience") or 0)
            available_positions = int(request.form.get("available_positions") or 1)
            if required_experience < 0 or available_positions < 1:
                raise ValueError
        except ValueError:
            flash("Enter a non-negative experience requirement and at least one position.", "error")
            return redirect(url_for("job_edit", job_id=job.id))
        if not title or not description:
            flash("Job title and description are required.", "error")
            return redirect(url_for("job_edit", job_id=job.id))
        if not company or len(company) > 120:
            flash("Enter an organisation/company name of at most 120 characters.", "error")
            return redirect(url_for("job_edit", job_id=job.id))
        job.title = title
        job.company = company
        job.description = description
        job.qualifications = request.form.get("qualifications", "").strip()
        job.required_experience = required_experience
        job.available_positions = available_positions
        job.application_deadline = request.form.get("application_deadline", "").strip() or None
        if job.application_deadline:
            try:
                deadline_date = datetime.strptime(job.application_deadline, "%Y-%m-%d").date()
                if deadline_date < datetime.utcnow().date():
                    flash("The application deadline cannot be in the past.", "error")
                    return redirect(url_for("job_edit", job_id=job.id))
            except ValueError:
                flash("Enter a valid application deadline.", "error")
                return redirect(url_for("job_edit", job_id=job.id))
        status = request.form.get("status", job.status)
        if status in ("draft", "published", "closed"):
            job.status = status
        try:
            job.assigned_manager_id = assigned_manager_id(
                request.form.get("assigned_manager_id"), hr.company
            )
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("job_edit", job_id=job.id))

        job.required_skills = extract_skills(f"{job.description}\n{job.qualifications or ''}")
        record_audit(hr, "job.updated", "job", job.id, {
            "status": job.status, "assigned_manager_id": job.assigned_manager_id,
        })
        db.session.commit()
        flash("Job vacancy updated.", "success")
        return redirect(url_for("job_detail", job_id=job.id))
    return render_template("job_edit.html", hr=hr, job=job, managers=managers)


@app.route("/hr/job/<int:job_id>/close", methods=["POST"])
def job_close(job_id):
    hr, job = hr_job_or_404(job_id)
    job.status = "closed"
    record_audit(hr, "job.closed", "job", job.id)
    db.session.commit()
    flash("The vacancy has been closed.", "success")
    return redirect(url_for("job_detail", job_id=job.id))


@app.route("/hr/job/<int:job_id>/publish", methods=["POST"])
def job_publish(job_id):
    hr, job = hr_job_or_404(job_id)
    was_published = job.status == "published"
    job.status = "published"
    record_audit(hr, "job.published", "job", job.id)
    db.session.commit()
    alert_count = 0 if was_published else notify_registered_candidates_of_new_job(job)
    if alert_count:
        flash(
            f"The vacancy is published. New-job alerts sent to {alert_count} registered candidate(s).",
            "success",
        )
    else:
        flash("The vacancy is published.", "success")
    return redirect(url_for("job_detail", job_id=job.id))


@app.route("/hr/job/<int:job_id>/delete", methods=["POST"])
def job_delete(job_id):
    hr, job = hr_job_or_404(job_id)
    if job.applications:
        flash("Vacancies with applicants cannot be deleted. Close the vacancy instead.", "error")
        return redirect(url_for("hr_dashboard"))

    record_audit(hr, "job.deleted", "job", job.id, {"application_count": 0})
    db.session.delete(job)
    db.session.commit()
    flash("The empty vacancy was deleted.", "success")
    return redirect(url_for("hr_dashboard"))


@app.route("/hr/notifications/<int:notification_id>/read", methods=["POST"])
def mark_hr_notification_read(notification_id):
    hr = current_hr()
    if not hr:
        return redirect(url_for("hr_login"))
    notification = Notification.query.get_or_404(notification_id)
    if notification.hr_id != hr.id:
        abort(403)
    notification.read_at = datetime.utcnow()
    db.session.commit()
    return redirect(url_for("hr_dashboard"))


# ---------------------------------------------------------------- public job listing
@app.route("/jobs")
def jobs_list():
    query = request.args.get("q", "").strip().lower()
    skill = request.args.get("skill", "").strip().lower()
    jobs = Job.query.filter_by(status="published").order_by(Job.created_at.desc()).all()
    if query:
        jobs = [job for job in jobs if query in job.title.lower() or query in job.description.lower()]
    if skill:
        jobs = [job for job in jobs if any(skill in item.lower() for item in job.required_skills)]
    return render_template("jobs.html", jobs=jobs)


# ---------------------------------------------------------------- candidate apply
@app.route("/apply/<int:job_id>", methods=["GET", "POST"])
def apply(job_id):
    account = current_candidate()
    if not account:
        return redirect(url_for("candidate_signup", next=url_for("apply", job_id=job_id)))
    job = Job.query.get_or_404(job_id)
    if job.status != "published":
        flash("This vacancy is not currently accepting applications.", "error")
        return redirect(url_for("jobs_list"))
    if job.application_deadline:
        try:
            if datetime.strptime(job.application_deadline, "%Y-%m-%d").date() < datetime.utcnow().date():
                flash("The application deadline for this vacancy has passed.", "error")
                return redirect(url_for("jobs_list"))
        except ValueError:
            app.logger.warning("Ignoring malformed application deadline for job %s", job.id)
    if Application.query.filter_by(job_id=job.id, status="Selected").count() >= (job.available_positions or 1):
        flash("This vacancy has been filled and is no longer accepting applications.", "error")
        return redirect(url_for("jobs_list"))
    if request.method == "POST":
        candidate = account.candidate
        fairness_consent = request.form.get("fairness_consent") == "yes"
        gender_group = request.form.get("fairness_gender", "").strip()
        date_of_birth_value = request.form.get("date_of_birth", "").strip()
        try:
            date_of_birth = datetime.strptime(
                date_of_birth_value, "%Y-%m-%d"
            ).date()
            if date_of_birth > datetime.utcnow().date():
                raise ValueError
        except ValueError:
            flash("Enter a valid date of birth that is not in the future.", "error")
            return redirect(url_for("apply", job_id=job_id))
        if fairness_consent and len(gender_group) > 80:
            flash("Gender self-description must be 80 characters or fewer.", "error")
            return redirect(url_for("apply", job_id=job_id))
        file = request.files.get("resume")
        application_letter = request.files.get("application_letter")
        transcripts = [
            upload for upload in request.files.getlist("transcripts")
            if upload and upload.filename
        ]

        existing_application = Application.query.filter_by(
            job_id=job.id, candidate_id=candidate.id
        ).first()
        if existing_application:
            flash("You have already submitted an application for this vacancy.", "error")
            return redirect(url_for("apply", job_id=job_id))

        if not file or file.filename == "" or not allowed_file(file.filename):
            flash("Please upload a valid resume file (PDF, DOCX, or TXT).", "error")
            return redirect(url_for("apply", job_id=job_id))
        if application_letter and application_letter.filename and not allowed_application_document(
            application_letter.filename
        ):
            flash("Application letters must be PDF, DOCX, DOC, TXT, JPG, JPEG, or PNG files.", "error")
            return redirect(url_for("apply", job_id=job_id))
        if any(not allowed_application_document(upload.filename) for upload in transcripts):
            flash("Transcripts and certificates must be PDF, DOCX, DOC, TXT, JPG, JPEG, or PNG files.", "error")
            return redirect(url_for("apply", job_id=job_id))

        fname = f"{uuid.uuid4().hex}_{secure_filename(file.filename)}"
        fpath = os.path.join(UPLOAD_DIR, fname)
        file.save(fpath)

        try:
            parsed = parse_resume(fpath)

            candidate.resume_path = fpath
            candidate.email = account.email
            candidate.experience_years = max(candidate.experience_years or 0, parsed["experience_years"])
            candidate.raw_text = parsed["raw_text"]
            candidate.skills = sorted(set(candidate.skills) | set(parsed["skills"]))
            candidate.education = sorted(set(candidate.education) | set(parsed["education"]))
            db.session.commit()
        except Exception:
            app.logger.exception("Resume parsing failed")
            flash("We couldn't read that resume file. Please try a different PDF/DOCX/TXT.", "error")
            return redirect(url_for("apply", job_id=job_id))

        try:
            candidate_skills = sorted(
                set(parsed["skills"]) | set(extract_skills(", ".join(candidate.skills)))
            )
            candidate_education = sorted(
                set(parsed["education"]) | set(extract_education("\n".join(candidate.education)))
            )
            experience_years = max(candidate.experience_years or 0, parsed["experience_years"])
            job_text = f"{job.description}\n{job.qualifications or ''}"
            scores = compute_ats_score(
                resume_text=parsed["raw_text"], resume_skills=candidate_skills,
                jd_text=job_text, jd_skills=job.required_skills,
                experience_years=experience_years, required_experience=job.required_experience,
                resume_education=candidate_education,
                job_education=extract_education(job_text),
            )
            gap = skill_gap(candidate_skills, job.required_skills)
            summary = summarize_resume(parsed["raw_text"], candidate.name)
            qs = generate_questions(gap["matched_skills"], role_title=job.title)
        except Exception:
            app.logger.exception("ATS scoring failed")
            flash("Something went wrong while scoring your resume. Please try again — "
                  "if this keeps happening, check the server console for the error.", "error")
            return redirect(url_for("apply", job_id=job_id))

        application = Application(
            job_id=job.id, candidate_id=candidate.id,
            ats_score=scores["ats_score"], semantic_score=scores["semantic_score"],
            keyword_score=scores["keyword_score"], experience_score=scores["experience_score"],
            verdict=scores["verdict"], summary=summary,
            scoring_version=scores["scoring_version"],
            oral_test_required=True,
        )
        application.scoring_weights = scores.get("scoring_weights", {})
        application.matched_skills = gap["matched_skills"]
        application.missing_skills = gap["missing_skills"]
        application.hr_questions = qs["hr"]
        application.technical_questions = qs["technical"]
        db.session.add(application)
        db.session.flush()
        candidate.date_of_birth = date_of_birth
        uploaded_document_paths = []
        try:
            if application_letter and application_letter.filename:
                uploaded_document_paths.append(save_application_document(
                    application, application_letter, "application_letter"
                ))
            for transcript in transcripts:
                uploaded_document_paths.append(save_application_document(
                    application, transcript, "transcript_or_certificate"
                ))
        except (OSError, ValueError):
            app.logger.exception("Application supporting document upload failed")
            db.session.rollback()
            for stored_path in uploaded_document_paths:
                if os.path.isfile(stored_path):
                    os.remove(stored_path)
            flash("We couldn't save the application documents. Please try again.", "error")
            return redirect(url_for("apply", job_id=job_id))
        if fairness_consent and gender_group:
            db.session.add(FairnessDisclosure(
                application_id=application.id,
                gender_group=gender_group or None,
            ))
        db.session.add(Notification(
            hr_id=job.created_by,
            application_id=application.id,
            title="New application received",
            message=f"{candidate.name} applied for {job.title}.",
            notification_type="new_application",
        ))
        db.session.add(Notification(
            candidate_id=candidate.id,
            application_id=application.id,
            title="Application received",
            message=f"Your application for {job.title} was submitted successfully.",
            notification_type="application",
        ))
        db.session.commit()

        return redirect(url_for("results", app_id=application.id))

    return render_template(
        "apply.html",
        job=job,
        candidate=account.candidate,
        current_date=datetime.utcnow().date().isoformat(),
    )


@app.route("/results/<int:app_id>")
def results(app_id):
    application = accessible_application_or_404(app_id)
    account = current_candidate()
    if (
        account
        and application.candidate_id == account.candidate_id
        and application.oral_test_required
        and application.oral_test_completed_at is None
    ):
        return redirect(url_for("oral_communication_test", app_id=application.id))
    return render_template("results.html", application=application, job=application.job,
                            candidate=application.candidate, is_admin=bool(current_admin()))


@app.route("/oral-test/<int:app_id>")
def oral_communication_test(app_id):
    application = candidate_application_or_404(app_id)
    if application.oral_test_completed_at:
        return redirect(url_for("results", app_id=application.id))
    return render_template(
        "oral_test.html",
        application=application,
        questions=ORAL_TEST_QUESTIONS,
    )


@app.route("/oral-test/<int:app_id>/submit", methods=["POST"])
def submit_oral_communication_test(app_id):
    application = candidate_application_or_404(app_id)
    if application.oral_test_completed_at:
        return jsonify({"ok": False, "error": "This oral test has already been completed."}), 409
    payload = request.get_json(silent=True)
    answers = payload.get("answers") if isinstance(payload, dict) else None
    if not isinstance(answers, list) or len(answers) != len(ORAL_TEST_QUESTIONS):
        return jsonify({"ok": False, "error": "Complete every oral-test question before submitting."}), 400

    from utils.matcher import semantic_similarity

    scored_answers = []
    for question, answer in zip(ORAL_TEST_QUESTIONS, answers):
        transcript = answer.get("transcript") if isinstance(answer, dict) else None
        if not isinstance(transcript, str):
            return jsonify({"ok": False, "error": "Each answer must be text."}), 400
        transcript = transcript.strip()
        if not transcript or len(transcript) > 5000:
            return jsonify({
                "ok": False,
                "error": "Answer every question with up to 5,000 characters.",
            }), 400
        relevance = semantic_similarity(question, transcript)
        relevance = max(0.0, min(float(relevance), 1.0))
        scored_answers.append({
            "question": question,
            "transcript": transcript,
            "relevance_percent": round(relevance * 100, 1),
            "mark_out_of_10": round(relevance * 10, 1),
        })

    score_out_of_50 = round(
        sum(answer["mark_out_of_10"] for answer in scored_answers), 1
    )
    application.oral_test_answers = scored_answers
    application.oral_test_score = score_out_of_50
    application.oral_test_completed_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "score_out_of_50": score_out_of_50})


# ---------------------------------------------------------------- voice mock interview
@app.route("/interview/<int:app_id>")
def interview(app_id):
    application = candidate_application_or_404(app_id)
    if application.oral_test_required and not application.oral_test_completed_at:
        return redirect(url_for("oral_communication_test", app_id=application.id))
    questions = application.technical_questions + application.hr_questions
    return render_template("interview.html", application=application, questions=questions)


@app.route("/interview/<int:app_id>/submit", methods=["POST"])
def interview_submit(app_id):
    application = candidate_application_or_404(app_id)
    data = request.get_json(force=True)
    answers = data.get("answers", [])  # list of {question, transcript}

    from utils.matcher import semantic_similarity
    scored = []
    total = 0
    for item in answers:
        transcript = (item.get("transcript") or "").strip()
        if not transcript:
            scored.append({"question": item["question"], "transcript": "", "score": 0})
            continue
        s = round(semantic_similarity(item["question"], transcript) * 100, 1)
        scored.append({"question": item["question"], "transcript": transcript, "score": s})
        total += s

    answered = sum(1 for a in scored if a["transcript"])
    avg_score = round(total / answered, 1) if answered else 0

    application.voice_eval = {"answered": answered, "total": len(scored), "avg_score": avg_score,
                                "details": scored}
    if avg_score >= 60 and application.ats_score >= 60:
        application.recommendation = "Recommended for next round"
    elif avg_score >= 40 or application.ats_score >= 45:
        application.recommendation = "Consider with reservations"
    else:
        application.recommendation = "Not recommended"
    db.session.commit()

    return jsonify({"ok": True, "avg_score": avg_score, "recommendation": application.recommendation})


# ---------------------------------------------------------------- scheduling
@app.route("/hr/schedule/<int:app_id>", methods=["POST"])
def schedule_interview(app_id):
    hr, application = hr_application_or_404(app_id)
    if application.status in ("Selected", "Rejected"):
        flash("Interviews cannot be scheduled after a final selection decision.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))
    when_str = request.form.get("datetime")  # "2026-07-20T14:30"
    try:
        dt = datetime.strptime(when_str, "%Y-%m-%dT%H:%M")
    except (ValueError, TypeError):
        flash("Invalid date/time.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))

    application.interview_datetime = dt.strftime("%A, %d %B %Y — %I:%M %p")
    application.interview_location = request.form.get("location", "").strip() or None
    application.meeting_link = request.form.get("meeting_link", "").strip() or None
    application.interview_status = "Scheduled"
    record_application_status(application, "Interview Scheduled", hr)
    record_audit(hr, "interview.scheduled", "application", application.id,
                 {"scheduled_at": dt.isoformat(), "location": application.interview_location})
    db.session.add(Notification(
        candidate_id=application.candidate_id,
        application_id=application.id,
        title="Interview scheduled",
        message=f"Your interview for {application.job.title} is scheduled for {application.interview_datetime}.",
        notification_type="interview",
    ))
    db.session.commit()

    sent = send_interview_email(application.candidate.email, application.candidate.name,
                                  application.job.title, application.interview_datetime)
    ics = generate_ics(application.candidate.name, application.job.title, dt)
    ics_path = os.path.join(REPORT_DIR, f"interview_{application.id}.ics")
    with open(ics_path, "w") as f:
        f.write(ics)

    flash(f"Interview scheduled. {'Email sent.' if sent else 'Email not configured — download the .ics invite instead.'}", "success")
    return redirect(url_for("job_detail", job_id=application.job_id))


@app.route("/hr/interview/<int:app_id>/feedback", methods=["POST"])
def save_interview_feedback(app_id):
    hr, application = hr_application_or_404(app_id)
    application.interview_feedback = request.form.get("feedback", "").strip()
    application.interview_status = request.form.get("interview_status", "Completed")
    if application.interview_status not in ("Completed", "Cancelled", "Rescheduled"):
        flash("Invalid interview status.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))
    record_audit(hr, "interview.feedback_saved", "application", application.id,
                 {"interview_status": application.interview_status})
    db.session.commit()
    flash("Interview feedback saved.", "success")
    return redirect(url_for("job_detail", job_id=application.job_id))


@app.route("/manager/interview/<int:app_id>/feedback", methods=["POST"])
def manager_save_interview_feedback(app_id):
    manager, application = manager_application_or_404(app_id)
    if not application.interview_datetime:
        flash("Interview feedback can be saved after an interview is scheduled.", "error")
        return redirect(url_for("manager_job_detail", job_id=application.job_id))
    interview_status = request.form.get("interview_status", "Completed")
    if interview_status not in ("Completed", "Cancelled", "Rescheduled"):
        flash("Invalid interview status.", "error")
        return redirect(url_for("manager_job_detail", job_id=application.job_id))
    application.interview_feedback = request.form.get("feedback", "").strip()
    application.interview_status = interview_status
    record_audit(manager, "interview.feedback_saved", "application", application.id, {
        "interview_status": application.interview_status,
    })
    db.session.commit()
    flash("Interview feedback saved.", "success")
    return redirect(url_for("manager_job_detail", job_id=application.job_id))


@app.route("/hr/schedule/<int:app_id>/ics")
def download_ics(app_id):
    hr_application_or_404(app_id)
    ics_path = os.path.join(REPORT_DIR, f"interview_{app_id}.ics")
    if not os.path.exists(ics_path):
        abort(404)
    return send_file(ics_path, as_attachment=True, download_name=f"interview_{app_id}.ics")


@app.route("/hr/status/<int:app_id>", methods=["POST"])
def update_status(app_id):
    hr, application = hr_application_or_404(app_id)
    new_status = request.form.get("status", application.status)
    reason = request.form.get("reason", "").strip() or None
    allowed = {"Submitted", "Under Review", "Shortlisted", "Interview Scheduled", "Selected", "Rejected"}
    if new_status not in allowed:
        flash("Invalid application status.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))
    if new_status == "Selected" and application.status != "Selected":
        already_selected = Application.query.filter_by(
            job_id=application.job_id, status="Selected"
        ).filter(Application.id != application.id).count()
        if already_selected >= (application.job.available_positions or 1):
            flash("All available positions have already been filled.", "error")
            return redirect(url_for("job_detail", job_id=application.job_id))
    record_application_status(application, new_status, hr, reason)
    if new_status in ("Selected", "Rejected"):
        existing = SelectionDecision.query.filter_by(application_id=application.id).first()
        if existing is None:
            db.session.add(SelectionDecision(
                application_id=application.id, hr_id=hr.id,
                decision=new_status.lower(), reason=reason,
            ))
        else:
            existing.decision = new_status.lower()
            existing.reason = reason
            existing.hr_id = hr.id
            existing.decided_at = datetime.utcnow()
        notification_title = "Application selected" if new_status == "Selected" else "Application rejected"
        notification_message = reason or (
            f"Your application for {application.job.title} has been {new_status.lower()}."
        )
        db.session.add(Notification(
            candidate_id=application.candidate_id,
            application_id=application.id,
            title=notification_title,
            message=notification_message,
            notification_type="decision",
        ))
    else:
        existing = SelectionDecision.query.filter_by(application_id=application.id).first()
        if existing:
            db.session.delete(existing)
        db.session.add(Notification(
            candidate_id=application.candidate_id,
            application_id=application.id,
            title="Application status updated",
            message=f"Your application for {application.job.title} is now {new_status}.",
            notification_type="status",
        ))
    record_audit(hr, "application.status_changed", "application", application.id,
                 {"status": new_status, "reason": reason})
    db.session.commit()
    return redirect(url_for("job_detail", job_id=application.job_id))


@app.route("/hr/application/<int:app_id>/decision-email", methods=["POST"])
def send_application_decision_email(app_id):
    hr, application = hr_application_or_404(app_id)
    decision = request.form.get("decision", "").strip().lower()
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip()

    if decision not in ("selected", "rejected"):
        flash("Choose a valid candidate decision.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))
    if not subject or not body:
        flash("Both the email subject and message are required.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))

    sent = send_decision_email(
        application.candidate.email,
        application.candidate.name,
        application.job.title,
        decision,
        subject,
        body,
    )
    if not sent:
        flash("Email could not be sent. Configure SMTP or check the candidate email address.", "error")
        return redirect(url_for("job_detail", job_id=application.job_id))

    result_label = "success" if decision == "selected" else "rejection"
    db.session.add(Notification(
        candidate_id=application.candidate_id,
        application_id=application.id,
        title=f"Application {decision}",
        message=f"The HR team sent you a {result_label} email regarding {application.job.title}.",
        notification_type="decision",
    ))
    record_audit(
        hr,
        "application.decision_email_sent",
        "application",
        application.id,
        {"decision": decision, "subject": subject},
    )
    db.session.commit()
    flash(f"{result_label.capitalize()} email sent to {application.candidate.name}.", "success")
    return redirect(url_for("job_detail", job_id=application.job_id))


# ---------------------------------------------------------------- PDF report
@app.route("/report/<int:app_id>")
def download_report(app_id):
    application = accessible_application_or_404(app_id)
    job = application.job
    candidate = application.candidate

    ranked = rank_candidates([
        {
            "id": a.id, "ats_score": a.ats_score, "verdict": a.verdict,
            "scoring_version": a.scoring_version,
        }
        for a in job.applications
    ])
    rank = next((r["rank"] for r in ranked if r["id"] == application.id), None)
    ranked_candidate_count = sum(
        a.verdict != "No requirements specified" and a.scoring_version != "legacy"
        for a in job.applications
    )

    filepath = os.path.join(REPORT_DIR, f"report_{application.id}.pdf")
    generate_report(filepath, {
        "candidate_name": candidate.name, "email": candidate.email, "phone": candidate.phone,
        "job_title": job.title, "ats_score": application.ats_score,
        "semantic_score": application.semantic_score, "keyword_score": application.keyword_score,
        "experience_score": application.experience_score, "verdict": application.verdict,
        "scoring_version": application.scoring_version,
        "matched_skills": application.matched_skills, "missing_skills": application.missing_skills,
        "rank": rank, "total_candidates": ranked_candidate_count, "summary": application.summary or "—",
        "scoring_weights": application.scoring_weights,
        "hr_questions": application.hr_questions, "technical_questions": application.technical_questions,
        "voice_eval": application.voice_eval or None,
        "interview_datetime": application.interview_datetime or "Not yet scheduled",
        "recommendation": application.recommendation or application.verdict,
    })
    return send_file(filepath, as_attachment=True, download_name=f"{candidate.name}_report.pdf")


@app.route("/hr/job/<int:job_id>/report")
def download_recruitment_report(job_id):
    hr, job = hr_job_or_404(job_id)
    filepath = os.path.join(REPORT_DIR, f"recruitment_report_{job.id}.pdf")
    generate_recruitment_report(filepath, job.title, job.applications)
    record_audit(hr, "recruitment_report.generated", "job", job.id)
    db.session.commit()
    return send_file(filepath, as_attachment=True, download_name=f"{job.title}_recruitment_report.pdf")


# ---------------------------------------------------------------- system admin
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        admin = AdminUser.query.filter_by(username=username).first()
        if not admin or not password_matches(admin.password, password):
            flash("Invalid admin credentials.", "error")
            return redirect(url_for("admin_login"))
        if not admin.password.startswith(("pbkdf2:", "scrypt:")):
            admin.password = generate_password_hash(password)
            db.session.commit()
        session.pop("hr_user_id", None)
        session.pop("hr_role", None)
        session.pop("candidate_account_id", None)
        session.pop("candidate_session_nonce", None)
        session["admin_user_id"] = admin.id
        session["admin_session_nonce"] = admin.session_nonce
        return redirect(url_for("admin_dashboard"))
    setup_used = AdminUser.query.filter_by(local_account_setup_used=True).first()
    return render_template(
        "admin_login.html",
        local_account_setup_available=(
            local_admin_password_reset_enabled() and not setup_used
        ),
    )


@app.route("/admin/create-account", methods=["GET", "POST"])
def admin_create_account():
    if not local_admin_password_reset_enabled():
        abort(404)
    if AdminUser.query.filter_by(local_account_setup_used=True).first():
        flash("The one-time local admin setup has already been used.", "error")
        return redirect(url_for("admin_login"))

    admin_username = os.environ.get("ADMIN_USERNAME", "admin").strip()
    admin = AdminUser.query.filter_by(username=admin_username).first()
    if not admin:
        flash("The configured admin account could not be found.", "error")
        return redirect(url_for("admin_login"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        password_confirm = request.form.get("password_confirm", "")
        existing_admin = AdminUser.query.filter_by(username=username).first()
        if not username or len(username) > 80:
            flash("Enter a username with 1 to 80 characters.", "error")
            return render_template("admin_create_account.html")
        if existing_admin and existing_admin.id != admin.id:
            flash("That username is already in use.", "error")
            return render_template("admin_create_account.html")
        if not valid_password(password):
            flash(
                "Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.",
                "error",
            )
            return render_template("admin_create_account.html")
        if password != password_confirm:
            flash("The passwords do not match.", "error")
            return render_template("admin_create_account.html")

        claimed_setup = db.session.execute(
            update(AdminUser)
            .where(
                AdminUser.id == admin.id,
                AdminUser.local_account_setup_used.is_(False),
            )
            .values(local_account_setup_used=True)
        )
        if claimed_setup.rowcount != 1:
            db.session.rollback()
            flash("The one-time local admin setup has already been used.", "error")
            return redirect(url_for("admin_login"))

        admin.username = username
        admin.password = generate_password_hash(password)
        admin.reset_nonce = uuid.uuid4().hex
        admin.session_nonce = uuid.uuid4().hex
        db.session.commit()
        session.pop("admin_user_id", None)
        session.pop("admin_session_nonce", None)
        flash("Admin account updated. Sign in with your new credentials.", "success")
        return redirect(url_for("admin_login"))

    return render_template("admin_create_account.html")


@app.route("/admin/password-reset", methods=["GET", "POST"])
def admin_password_reset_request():
    local_reset_enabled = local_admin_password_reset_enabled()
    if request.method == "POST":
        if request.form.get("method") == "local":
            if not local_reset_enabled:
                flash("Local password reset is only available from this computer.", "error")
                return redirect(url_for("admin_password_reset_request"))
            admin_username = os.environ.get("ADMIN_USERNAME", "admin").strip()
            admin = AdminUser.query.filter_by(username=admin_username).first()
            if not admin:
                flash("The configured admin account could not be found.", "error")
                return redirect(url_for("admin_password_reset_request"))
            admin.reset_nonce = uuid.uuid4().hex
            db.session.commit()
            token = _admin_password_reset_serializer().dumps({
                "admin_id": admin.id,
                "nonce": admin.reset_nonce,
            })
            local_reset_url = url_for("admin_password_reset", token=token)
            return render_template(
                "admin_password_reset_request.html",
                local_reset_enabled=True,
                local_reset_url=local_reset_url,
            )

        smtp_configured = all(
            os.environ.get(key)
            for key in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")
        )
        recovery_email_configured = any(
            valid_email(admin.email)
            for admin in AdminUser.query.filter(AdminUser.email.isnot(None)).all()
        )
        if not smtp_configured or not recovery_email_configured:
            app.logger.warning(
                "Admin password reset requested before ADMIN_EMAIL and SMTP were configured."
            )
            flash(
                "Admin password recovery is not configured. Set ADMIN_EMAIL and "
                "SMTP_HOST, SMTP_USER, and SMTP_PASSWORD in .env, then restart the app.",
                "error",
            )
            return redirect(url_for("admin_password_reset_request"))

        email = request.form.get("email", "").strip().lower()
        admin = AdminUser.query.filter_by(email=email).first() if valid_email(email) else None
        if admin:
            if not admin.reset_nonce:
                admin.reset_nonce = uuid.uuid4().hex
            db.session.commit()
            token = _admin_password_reset_serializer().dumps({
                "admin_id": admin.id,
                "nonce": admin.reset_nonce,
            })
            reset_url = url_for("admin_password_reset", token=token, _external=True)
            if not send_password_reset_email(admin.email, reset_url):
                app.logger.warning("Admin password reset email delivery is unavailable or failed.")
        flash(
            "If that email belongs to an admin account, reset instructions will be sent "
            "when email delivery is configured. If no email arrives, contact the system "
            "administrator to check the recovery email and SMTP settings.",
            "success",
        )
        return redirect(url_for("admin_password_reset_request"))
    return render_template(
        "admin_password_reset_request.html",
        local_reset_enabled=local_reset_enabled,
    )


@app.route("/admin/password-reset/<token>", methods=["GET", "POST"])
def admin_password_reset(token):
    try:
        payload = _admin_password_reset_serializer().loads(token, max_age=3600)
    except (BadSignature, SignatureExpired):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("admin_password_reset_request"))
    if not isinstance(payload, dict) or not isinstance(payload.get("admin_id"), int):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("admin_password_reset_request"))
    admin = AdminUser.query.get(payload["admin_id"])
    nonce = payload.get("nonce")
    if (
        not admin
        or not admin.reset_nonce
        or not isinstance(nonce, str)
        or not hmac.compare_digest(admin.reset_nonce, nonce)
    ):
        flash("This password reset link is invalid or expired.", "error")
        return redirect(url_for("admin_password_reset_request"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if not valid_password(password):
            flash(
                "Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.",
                "error",
            )
            return render_template("admin_password_reset.html", token=token)
        admin.password = generate_password_hash(password)
        admin.reset_nonce = uuid.uuid4().hex
        admin.session_nonce = uuid.uuid4().hex
        db.session.commit()
        session.pop("admin_user_id", None)
        session.pop("admin_session_nonce", None)
        flash("Your password has been reset. Please log in.", "success")
        return redirect(url_for("admin_login"))
    return render_template("admin_password_reset.html", token=token)


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_user_id", None)
    session.pop("admin_session_nonce", None)
    return redirect(url_for("index"))


@app.route("/admin/companies", methods=["POST"])
def admin_add_company():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    name = request.form.get("name", "").strip()
    if not name or len(name) > 120:
        flash("Enter a company name of at most 120 characters.", "error")
        return redirect(url_for("admin_dashboard"))
    existing = Company.query.filter(db.func.lower(Company.name) == name.lower()).first()
    if existing:
        flash("That company is already registered.", "error")
        return redirect(url_for("admin_dashboard"))
    company = Company(name=name)
    db.session.add(company)
    db.session.flush()
    record_audit(None, "admin.company_added", "company", company.id,
                 {"name": company.name}, admin=admin)
    db.session.commit()
    flash(f"Company '{name}' was added.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/companies/<int:company_id>/delete", methods=["POST"])
def admin_delete_company(company_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    company = Company.query.get_or_404(company_id)
    record_audit(None, "admin.company_removed", "company", company.id,
                 {"name": company.name}, admin=admin)
    db.session.delete(company)
    db.session.commit()
    flash(f"Company '{company.name}' was removed from the registry.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/line-managers", methods=["POST"])
def admin_create_line_manager():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    username = request.form.get("username", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    company = request.form.get("company", "").strip()
    if (
        not username or len(username) > 80
        or not company or len(company) > 120
        or not valid_email(email) or len(email) > 150
    ):
        flash("Enter a username, company, and valid work email address.", "error")
        return redirect(url_for("admin_dashboard"))
    if not valid_password(password):
        flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
        return redirect(url_for("admin_dashboard"))
    if HRUser.query.filter_by(username=username).first():
        flash("That username is already in use.", "error")
        return redirect(url_for("admin_dashboard"))
    if HRUser.query.filter_by(email=email).first():
        flash("That email address is already in use.", "error")
        return redirect(url_for("admin_dashboard"))
    manager = HRUser(
        username=username,
        password=generate_password_hash(password),
        company=company,
        role="manager",
        email=email,
    )
    db.session.add(manager)
    db.session.flush()
    record_audit(None, "admin.account_created", "hr_user", manager.id,
                 {"role": "manager", "username": manager.username}, admin=admin)
    db.session.commit()
    flash("Line-manager account created. HR can assign this manager to matching-company vacancies.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/staff/<int:staff_id>/email", methods=["POST"])
def admin_update_staff_email(staff_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    staff = HRUser.query.get_or_404(staff_id)
    email = request.form.get("email", "").strip().lower()
    if email and (not valid_email(email) or len(email) > 150):
        flash("Enter a valid work email address.", "error")
        return redirect(url_for("admin_dashboard"))
    existing = HRUser.query.filter(
        db.func.lower(HRUser.email) == email,
        HRUser.id != staff.id,
    ).first() if email else None
    if existing:
        flash("That email address is already assigned to another staff account.", "error")
        return redirect(url_for("admin_dashboard"))
    staff.email = email or None
    staff.reset_nonce = uuid.uuid4().hex
    record_audit(None, "admin.account_updated", "hr_user", staff.id,
                 {"role": staff.role, "recovery_email_updated": True}, admin=admin)
    db.session.commit()
    flash("Staff recovery email updated. Existing reset links were invalidated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/users")
def admin_users():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    search = request.args.get("q", "").strip()
    staff_query = HRUser.query
    candidate_query = CandidateAccount.query.join(Candidate)
    if search:
        term = f"%{search}%"
        staff_query = staff_query.filter(db.or_(
            HRUser.username.ilike(term),
            HRUser.email.ilike(term),
            HRUser.company.ilike(term),
        ))
        candidate_query = candidate_query.filter(db.or_(
            Candidate.name.ilike(term),
            CandidateAccount.email.ilike(term),
        ))
    page = max(1, request.args.get("page", 1, type=int))
    staff_accounts = staff_query.order_by(HRUser.id.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    candidate_accounts = candidate_query.order_by(
        CandidateAccount.id.desc()
    ).paginate(page=page, per_page=50, error_out=False)
    return render_template(
        "admin_users.html",
        admin=admin,
        staff_accounts=staff_accounts,
        candidate_accounts=candidate_accounts,
        search=search,
        companies=registered_companies(),
    )


@app.route("/admin/users/hr", methods=["POST"])
def admin_create_hr_account():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    username = request.form.get("username", "").strip()
    email = request.form.get("email", "").strip().lower()
    company = request.form.get("company", "").strip()
    password = request.form.get("password", "")
    if (
        not username or len(username) > 80
        or not company or len(company) > 120
        or not valid_email(email) or len(email) > 150
    ):
        flash("Enter a username, company, and valid work email address.", "error")
        return redirect(url_for("admin_users"))
    if not valid_password(password):
        flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
        return redirect(url_for("admin_users"))
    if HRUser.query.filter(db.func.lower(HRUser.username) == username.lower()).first():
        flash("That username is already in use.", "error")
        return redirect(url_for("admin_users"))
    if HRUser.query.filter(db.func.lower(HRUser.email) == email).first():
        flash("That email address is already in use.", "error")
        return redirect(url_for("admin_users"))
    staff = HRUser(
        username=username,
        password=generate_password_hash(password),
        company=company,
        role="hr",
        email=email,
    )
    db.session.add(staff)
    db.session.flush()
    record_audit(None, "admin.account_created", "hr_user", staff.id,
                 {"role": "hr", "username": staff.username}, admin=admin)
    db.session.commit()
    flash("HR account created.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/candidate", methods=["POST"])
def admin_create_candidate_account():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()
    password = request.form.get("password", "")
    if not name or len(name) > 150 or not valid_email(email) or len(email) > 150:
        flash("Enter a candidate name and valid email address.", "error")
        return redirect(url_for("admin_users"))
    if phone and (not valid_phone(phone) or len(phone) > 50):
        flash("Phone number may start with '+' and must contain 7 to 15 digits.", "error")
        return redirect(url_for("admin_users"))
    if not valid_password(password):
        flash("Password must contain 10+ characters with uppercase, lowercase, a number, and a symbol.", "error")
        return redirect(url_for("admin_users"))
    if CandidateAccount.query.filter(
        db.func.lower(CandidateAccount.email) == email
    ).first():
        flash("That email address already has a candidate account.", "error")
        return redirect(url_for("admin_users"))
    candidate = Candidate(name=name, email=email, phone=phone or None)
    db.session.add(candidate)
    db.session.flush()
    account = CandidateAccount(
        candidate_id=candidate.id,
        email=email,
        password=generate_password_hash(password),
    )
    db.session.add(account)
    db.session.flush()
    record_audit(None, "admin.account_created", "candidate_account", account.id,
                 {"candidate_id": candidate.id, "email": email}, admin=admin)
    db.session.commit()
    flash("Candidate account created.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/staff/<int:staff_id>", methods=["POST"])
def admin_edit_staff_account(staff_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    staff = HRUser.query.get_or_404(staff_id)
    username = request.form.get("username", "").strip()
    company = request.form.get("company", "").strip()
    email = request.form.get("email", "").strip().lower()
    if (
        not username or len(username) > 80
        or not company or len(company) > 120
        or (email and (not valid_email(email) or len(email) > 150))
    ):
        flash("Enter a username, company, and valid optional work email.", "error")
        return redirect(url_for("admin_users"))
    duplicate_username = HRUser.query.filter(
        db.func.lower(HRUser.username) == username.lower(),
        HRUser.id != staff.id,
    ).first()
    duplicate_email = HRUser.query.filter(
        db.func.lower(HRUser.email) == email,
        HRUser.id != staff.id,
    ).first() if email else None
    if duplicate_username or duplicate_email:
        flash("That username or email address is already assigned to another staff account.", "error")
        return redirect(url_for("admin_users"))
    staff.username = username
    staff.company = company
    if staff.email != (email or None):
        staff.email = email or None
        staff.reset_nonce = uuid.uuid4().hex
    record_audit(None, "admin.account_updated", "hr_user", staff.id,
                 {"role": staff.role, "username": staff.username}, admin=admin)
    db.session.commit()
    flash("Staff account updated.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/candidate/<int:account_id>", methods=["POST"])
def admin_edit_candidate_account(account_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    account = CandidateAccount.query.get_or_404(account_id)
    candidate = account.candidate
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()
    if not name or len(name) > 150 or not valid_email(email) or len(email) > 150:
        flash("Enter a candidate name and valid email address.", "error")
        return redirect(url_for("admin_users"))
    if phone and (not valid_phone(phone) or len(phone) > 50):
        flash("Phone number may start with '+' and must contain 7 to 15 digits.", "error")
        return redirect(url_for("admin_users"))
    duplicate = CandidateAccount.query.filter(
        db.func.lower(CandidateAccount.email) == email,
        CandidateAccount.id != account.id,
    ).first()
    if duplicate:
        flash("That email address already has a candidate account.", "error")
        return redirect(url_for("admin_users"))
    if account.email != email:
        account.reset_nonce = uuid.uuid4().hex
    account.email = email
    candidate.name = name
    candidate.email = email
    candidate.phone = phone or None
    record_audit(None, "admin.account_updated", "candidate_account", account.id,
                 {"candidate_id": candidate.id, "email": email}, admin=admin)
    db.session.commit()
    flash("Candidate account updated.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/staff/<int:staff_id>/toggle", methods=["POST"])
def admin_toggle_staff_account(staff_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    staff = HRUser.query.get_or_404(staff_id)
    staff.is_active = not staff.is_active
    staff.session_nonce = uuid.uuid4().hex
    record_audit(None, "admin.account_status_changed", "hr_user", staff.id,
                 {"role": staff.role, "is_active": staff.is_active}, admin=admin)
    db.session.commit()
    flash("Staff account " + ("activated." if staff.is_active else "deactivated."), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/candidate/<int:account_id>/toggle", methods=["POST"])
def admin_toggle_candidate_account(account_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    account = CandidateAccount.query.get_or_404(account_id)
    account.is_active = not account.is_active
    account.session_nonce = uuid.uuid4().hex
    record_audit(None, "admin.account_status_changed", "candidate_account", account.id,
                 {"is_active": account.is_active}, admin=admin)
    db.session.commit()
    flash("Candidate account " + ("activated." if account.is_active else "deactivated."), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/jobs")
def admin_jobs():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    query = Job.query
    if search:
        query = query.filter(Job.title.ilike(f"%{search}%"))
    if status in ("draft", "published", "closed"):
        query = query.filter_by(status=status)
    page = max(1, request.args.get("page", 1, type=int))
    jobs = query.order_by(Job.created_at.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    application_counts = dict(db.session.query(
        Application.job_id, db.func.count(Application.id)
    ).group_by(Application.job_id).all())
    return render_template(
        "admin_jobs.html",
        admin=admin,
        jobs=jobs,
        search=search,
        status=status,
        application_counts=application_counts,
    )


@app.route("/admin/jobs/<int:job_id>/edit", methods=["GET", "POST"])
def admin_edit_job(job_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    job = Job.query.get_or_404(job_id)
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        company = request.form.get("company", job.company or "").strip()
        description = request.form.get("description", "").strip()
        qualifications = request.form.get("qualifications", "").strip()
        status = request.form.get("status", "")
        try:
            required_experience = float(request.form.get("required_experience") or 0)
            available_positions = int(request.form.get("available_positions") or 1)
            if required_experience < 0 or available_positions < 1:
                raise ValueError
        except ValueError:
            flash("Enter a non-negative experience requirement and at least one position.", "error")
            return redirect(url_for("admin_edit_job", job_id=job.id))
        if not title or len(title) > 150 or not description:
            flash("Job title and description are required.", "error")
            return redirect(url_for("admin_edit_job", job_id=job.id))
        if not company or len(company) > 120:
            flash("Enter an organisation/company name of at most 120 characters.", "error")
            return redirect(url_for("admin_edit_job", job_id=job.id))
        if status not in ("draft", "published", "closed"):
            flash("Choose a valid job status.", "error")
            return redirect(url_for("admin_edit_job", job_id=job.id))
        deadline = request.form.get("application_deadline", "").strip() or None
        if deadline:
            try:
                deadline_date = datetime.strptime(deadline, "%Y-%m-%d").date()
                if deadline_date < datetime.utcnow().date():
                    flash("The application deadline cannot be in the past.", "error")
                    return redirect(url_for("admin_edit_job", job_id=job.id))
            except ValueError:
                flash("Enter a valid application deadline.", "error")
                return redirect(url_for("admin_edit_job", job_id=job.id))
        job.title = title
        job.company = company
        job.description = description
        job.qualifications = qualifications
        job.required_experience = required_experience
        job.available_positions = available_positions
        job.application_deadline = deadline
        job.status = status
        job.required_skills = extract_skills(f"{description}\n{qualifications}")
        record_audit(None, "admin.job_updated", "job", job.id, {
            "status": job.status,
            "title": job.title,
        }, admin=admin)
        db.session.commit()
        flash("Job updated.", "success")
        return redirect(url_for("admin_jobs"))
    return render_template("admin_job_edit.html", admin=admin, job=job)


@app.route("/admin/applications")
def admin_applications():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    query = Application.query.join(Application.candidate).join(Application.job)
    if search:
        term = f"%{search}%"
        query = query.filter(db.or_(
            Candidate.name.ilike(term),
            Candidate.email.ilike(term),
            Job.title.ilike(term),
        ))
    statuses = (
        "Submitted", "Under Review", "Shortlisted", "Interview Scheduled",
        "Selected", "Rejected",
    )
    if status in statuses:
        query = query.filter(Application.status == status)
    page = max(1, request.args.get("page", 1, type=int))
    applications = query.order_by(Application.id.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    return render_template(
        "admin_applications.html",
        admin=admin,
        applications=applications,
        search=search,
        status=status,
        statuses=statuses,
    )


@app.route("/admin/applications/<int:app_id>/status", methods=["POST"])
def admin_update_application_status(app_id):
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    application = Application.query.get_or_404(app_id)
    new_status = request.form.get("status", "")
    reason = request.form.get("reason", "").strip()
    statuses = {
        "Submitted", "Under Review", "Shortlisted", "Interview Scheduled",
        "Selected", "Rejected",
    }
    if new_status not in statuses:
        flash("Choose a valid application status.", "error")
        return redirect(url_for("admin_applications"))
    if not reason:
        flash("Enter a reason for the administrator status override.", "error")
        return redirect(url_for("admin_applications"))
    if len(reason) > 1000:
        flash("The override reason must be 1,000 characters or fewer.", "error")
        return redirect(url_for("admin_applications"))
    if new_status == application.status:
        flash("The application already has that status.", "error")
        return redirect(url_for("admin_applications"))

    record_application_status(application, new_status, reason=reason, admin=admin)
    if new_status in ("Selected", "Rejected"):
        existing = SelectionDecision.query.filter_by(
            application_id=application.id
        ).first()
        if existing is None:
            db.session.add(SelectionDecision(
                application_id=application.id,
                hr_id=None,
                admin_id=admin.id,
                decision=new_status.lower(),
                reason=reason,
            ))
        else:
            existing.hr_id = None
            existing.admin_id = admin.id
            existing.decision = new_status.lower()
            existing.reason = reason
            existing.decided_at = datetime.utcnow()
        notification_title = "Application selected" if new_status == "Selected" else "Application rejected"
        notification_message = reason
        notification_type = "decision"
    else:
        existing = SelectionDecision.query.filter_by(
            application_id=application.id
        ).first()
        if existing:
            db.session.delete(existing)
        notification_title = "Application status updated"
        notification_message = f"Your application for {application.job.title} is now {new_status}. Reason: {reason}"
        notification_type = "status"
    db.session.add(Notification(
        candidate_id=application.candidate_id,
        application_id=application.id,
        title=notification_title,
        message=notification_message,
        notification_type=notification_type,
    ))
    record_audit(None, "application.status_overridden", "application",
                 application.id, {"status": new_status, "reason": reason},
                 admin=admin)
    db.session.commit()
    flash("Application status updated and recorded.", "success")
    return redirect(url_for("admin_applications"))


@app.route("/admin/audit")
def admin_audit():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    log_page = max(1, request.args.get("log_page", 1, type=int))
    history_page = max(1, request.args.get("history_page", 1, type=int))
    audit_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).paginate(
        page=log_page, per_page=50, error_out=False
    )
    status_history = ApplicationStatusHistory.query.order_by(
        ApplicationStatusHistory.changed_at.desc()
    ).paginate(page=history_page, per_page=50, error_out=False)
    return render_template(
        "admin_audit.html",
        admin=admin,
        audit_logs=audit_logs,
        status_history=status_history,
    )


@app.route("/admin/analytics")
def admin_analytics():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))
    from sqlalchemy import case

    status_counts = db.session.query(
        Application.status, db.func.count(Application.id)
    ).group_by(Application.status).all()
    job_metrics = db.session.query(
        Job.id,
        Job.title,
        Job.status,
        db.func.count(Application.id).label("application_count"),
        db.func.sum(case((Application.status == "Selected", 1), else_=0)).label("selected_count"),
        db.func.avg(case(
            (
                db.and_(
                    Application.scoring_version != "legacy",
                    Application.verdict != "No requirements specified",
                ),
                Application.ats_score,
            ),
            else_=None,
        )).label("average_score"),
    ).outerjoin(Application, Application.job_id == Job.id).group_by(
        Job.id, Job.title, Job.status
    ).order_by(Job.created_at.desc()).all()
    return render_template(
        "admin_analytics.html",
        admin=admin,
        status_counts=dict(status_counts),
        job_metrics=job_metrics,
        account_count=CandidateAccount.query.filter_by(is_active=True).count(),
        staff_count=HRUser.query.filter_by(is_active=True).count(),
        job_count=Job.query.count(),
        application_count=Application.query.count(),
    )


@app.route("/admin/dashboard")
def admin_dashboard():
    admin = current_admin()
    if not admin:
        return redirect(url_for("admin_login"))

    dashboard = {
        "hr_users": HRUser.query.filter_by(role="hr").count(),
        "line_managers": HRUser.query.filter_by(role="manager").count(),
        "candidate_accounts": CandidateAccount.query.count(),
        "inactive_accounts": (
            HRUser.query.filter_by(is_active=False).count()
            + CandidateAccount.query.filter_by(is_active=False).count()
        ),
        "candidates": Candidate.query.count(),
        "jobs": Job.query.count(),
        "published_jobs": Job.query.filter_by(status="published").count(),
        "applications": Application.query.count(),
        "selected": Application.query.filter_by(status="Selected").count(),
        "shortlisted": Application.query.filter_by(status="Shortlisted").count(),
        "rejected": Application.query.filter_by(status="Rejected").count(),
        "notifications": Notification.query.count(),
    }
    hr_users = HRUser.query.filter_by(role="hr").order_by(HRUser.id.desc()).limit(20).all()
    manager_users = HRUser.query.filter_by(role="manager").order_by(HRUser.id.desc()).limit(50).all()
    recent_jobs = Job.query.order_by(Job.created_at.desc()).limit(15).all()
    recent_applications = Application.query.order_by(Application.id.desc()).limit(15).all()
    return render_template(
        "admin_dashboard.html",
        admin=admin,
        dashboard=dashboard,
        hr_users=hr_users,
        manager_users=manager_users,
        recent_jobs=recent_jobs,
        recent_applications=recent_applications,
        companies=registered_companies(),
    )


# ---------------------------------------------------------------- dashboard analytics API
@app.route("/api/job/<int:job_id>/analytics")
def job_analytics(job_id):
    hr, job = hr_job_or_404(job_id)
    apps = job.applications
    return jsonify({
        "labels": [a.candidate.name for a in apps],
        "scores": [
            a.ats_score if a.verdict != "No requirements specified"
            and a.scoring_version != "legacy" else None for a in apps
        ],
        "verdicts": [a.verdict for a in apps],
        "skill_counts": _skill_frequency(apps),
    })


def _skill_frequency(apps):
    freq = {}
    for a in apps:
        for s in a.matched_skills:
            freq[s] = freq.get(s, 0) + 1
    return freq


with app.app_context():
    db.create_all()
    from sqlalchemy import inspect, text

    candidate_account_columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("candidate_account")
    }
    if "job_alerts_enabled" not in candidate_account_columns:
        if db.engine.dialect.name == "sqlite":
            db.session.execute(text(
                'ALTER TABLE candidate_account ADD COLUMN '
                'job_alerts_enabled BOOLEAN NOT NULL DEFAULT 1'
            ))
        elif db.engine.dialect.name == "postgresql":
            db.session.execute(text(
                'ALTER TABLE candidate_account ADD COLUMN IF NOT EXISTS '
                'job_alerts_enabled BOOLEAN NOT NULL DEFAULT TRUE'
            ))
        db.session.commit()

    fairness_columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("fairness_disclosure")
    }
    if "ethnicity_group" in fairness_columns:
        db.session.execute(text(
            "UPDATE fairness_disclosure SET ethnicity_group = NULL "
            "WHERE ethnicity_group IS NOT NULL"
        ))
        db.session.commit()

    admin_recovery_columns = {
        "email": "VARCHAR(150)",
        "reset_nonce": "VARCHAR(64)",
        "session_nonce": "VARCHAR(64)",
        "local_account_setup_used": "BOOLEAN NOT NULL DEFAULT 0",
    }
    if db.engine.dialect.name == "sqlite":
        from sqlalchemy import inspect, text

        present = {
            column["name"]
            for column in inspect(db.engine).get_columns("admin_user")
        }
        for column_name, column_type in admin_recovery_columns.items():
            if column_name not in present:
                db.session.execute(text(
                    f'ALTER TABLE "admin_user" ADD COLUMN "{column_name}" {column_type}'
                ))
        db.session.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_user_email "
            "ON admin_user (email)"
        ))
        db.session.commit()
    elif db.engine.dialect.name == "postgresql":
        from sqlalchemy import text

        with db.engine.begin() as connection:
            for column_name, column_type in admin_recovery_columns.items():
                if column_name == "local_account_setup_used":
                    column_type = "BOOLEAN NOT NULL DEFAULT FALSE"
                connection.execute(text(
                    f"ALTER TABLE admin_user ADD COLUMN IF NOT EXISTS "
                    f"{column_name} {column_type}"
                ))
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_user_email "
                "ON admin_user (email)"
            ))

    admin_username = os.environ.get("ADMIN_USERNAME", "admin").strip()
    admin_password = os.environ.get("ADMIN_PASSWORD", "Admin@123")
    admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    if admin_email and not valid_email(admin_email):
        app.logger.warning("ADMIN_EMAIL is not a valid email address; admin password recovery is disabled.")
        admin_email = ""
    if admin_username and not AdminUser.query.first():
        db.session.add(AdminUser(
            username=admin_username,
            password=generate_password_hash(admin_password),
            full_name="System Administrator",
            email=admin_email or None,
        ))
        db.session.commit()
        app.logger.warning(
            "Created local admin account '%s'. Change ADMIN_PASSWORD in .env before deployment.",
            admin_username,
        )
    elif admin_username and admin_email:
        admin = AdminUser.query.filter_by(username=admin_username).first()
        if admin:
            admin.email = admin_email
            db.session.commit()

    admins_without_nonces = AdminUser.query.filter(
        db.or_(AdminUser.reset_nonce.is_(None), AdminUser.session_nonce.is_(None))
    ).all()
    for admin in admins_without_nonces:
        if not admin.reset_nonce:
            admin.reset_nonce = uuid.uuid4().hex
        if not admin.session_nonce:
            admin.session_nonce = uuid.uuid4().hex
    if admins_without_nonces:
        db.session.commit()

    if db.engine.dialect.name == "sqlite":
        from sqlalchemy import inspect, text

        additions = {
            "hr_user": {
                "role": "VARCHAR(20) NOT NULL DEFAULT 'hr'",
                "email": "VARCHAR(150)",
                "reset_nonce": "VARCHAR(64)",
                "session_nonce": "VARCHAR(64)",
                "is_active": "BOOLEAN NOT NULL DEFAULT 1",
            },
            "candidate_account": {
                "is_active": "BOOLEAN NOT NULL DEFAULT 1",
            },
            "application_status_history": {
                "changed_by_admin_id": "INTEGER REFERENCES admin_user(id)",
            },
            "selection_decision": {
                "admin_id": "INTEGER REFERENCES admin_user(id)",
            },
            "audit_log": {
                "admin_id": "INTEGER REFERENCES admin_user(id)",
            },
            "job": {
                "company": "VARCHAR(120) NOT NULL DEFAULT 'Your Company'",
                "qualifications": "TEXT",
                "available_positions": "INTEGER DEFAULT 1",
                "application_deadline": "VARCHAR(100)",
                "status": "VARCHAR(20) DEFAULT 'published'",
                "updated_at": "DATETIME",
                "assigned_manager_id": "INTEGER REFERENCES hr_user(id) ON DELETE SET NULL",
            },
            "candidate": {
                "experience_json": "TEXT DEFAULT '[]'",
                "certifications_json": "TEXT DEFAULT '[]'",
                "date_of_birth": "DATE",
            },
            "application": {
                "interview_location": "VARCHAR(300)",
                "meeting_link": "VARCHAR(500)",
                "interview_feedback": "TEXT",
                "interview_status": "VARCHAR(30) DEFAULT 'Not Scheduled'",
                "status_reason": "TEXT",
                "updated_at": "DATETIME",
                "score_weights_json": "TEXT DEFAULT '{}'",
                "scoring_version": "VARCHAR(40) DEFAULT 'legacy'",
                "oral_test_answers_json": "TEXT DEFAULT '[]'",
                "oral_test_score": "FLOAT",
                "oral_test_completed_at": "DATETIME",
                "oral_test_required": "BOOLEAN NOT NULL DEFAULT 0",
            },
        }
        inspector = inspect(db.engine)
        for table_name, columns in additions.items():
            present = {column["name"] for column in inspector.get_columns(table_name)}
            for column_name, column_type in columns.items():
                if column_name not in present:
                    db.session.execute(text(
                        f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {column_type}'
                    ))
        db.session.execute(text(
            "UPDATE job SET company = (SELECT company FROM hr_user "
            "WHERE hr_user.id = job.created_by) "
            "WHERE company = 'Your Company' AND EXISTS "
            "(SELECT 1 FROM hr_user WHERE hr_user.id = job.created_by)"
        ))
        duplicate_application = db.session.execute(text(
            "SELECT 1 FROM application GROUP BY job_id, candidate_id HAVING COUNT(*) > 1 LIMIT 1"
        )).first()
        if duplicate_application:
            app.logger.warning(
                "Existing duplicate applications prevent adding the unique job/candidate index."
            )
        else:
            db.session.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_application_job_candidate "
                "ON application (job_id, candidate_id)"
            ))
        db.session.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_hr_user_email "
            "ON hr_user (email)"
        ))
        db.session.commit()
        selection_columns = inspect(db.engine).get_columns("selection_decision")
        hr_id_column = next(
            column for column in selection_columns if column["name"] == "hr_id"
        )
        if not hr_id_column["nullable"]:
            with db.engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE selection_decision_new ("
                    "id INTEGER NOT NULL PRIMARY KEY, "
                    "application_id INTEGER NOT NULL UNIQUE, "
                    "hr_id INTEGER, admin_id INTEGER, "
                    "decision VARCHAR(20) NOT NULL, reason TEXT, decided_at DATETIME, "
                    "FOREIGN KEY(application_id) REFERENCES application(id) ON DELETE CASCADE, "
                    "FOREIGN KEY(hr_id) REFERENCES hr_user(id), "
                    "FOREIGN KEY(admin_id) REFERENCES admin_user(id))"
                ))
                connection.execute(text(
                    "INSERT INTO selection_decision_new "
                    "(id, application_id, hr_id, admin_id, decision, reason, decided_at) "
                    "SELECT id, application_id, hr_id, admin_id, decision, reason, decided_at "
                    "FROM selection_decision"
                ))
                connection.execute(text("DROP TABLE selection_decision"))
                connection.execute(text(
                    "ALTER TABLE selection_decision_new RENAME TO selection_decision"
                ))
    elif db.engine.dialect.name == "postgresql":
        from sqlalchemy import text

        with db.engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE hr_user ADD COLUMN IF NOT EXISTS "
                "role VARCHAR(20) NOT NULL DEFAULT 'hr'"
            ))
            connection.execute(text(
                "ALTER TABLE hr_user ADD COLUMN IF NOT EXISTS email VARCHAR(150)"
            ))
            connection.execute(text(
                "ALTER TABLE hr_user ADD COLUMN IF NOT EXISTS reset_nonce VARCHAR(64)"
            ))
            connection.execute(text(
                "ALTER TABLE hr_user ADD COLUMN IF NOT EXISTS session_nonce VARCHAR(64)"
            ))
            connection.execute(text(
                "ALTER TABLE hr_user ADD COLUMN IF NOT EXISTS "
                "is_active BOOLEAN NOT NULL DEFAULT TRUE"
            ))
            connection.execute(text(
                "ALTER TABLE candidate_account ADD COLUMN IF NOT EXISTS "
                "is_active BOOLEAN NOT NULL DEFAULT TRUE"
            ))
            connection.execute(text(
                "ALTER TABLE application_status_history ADD COLUMN IF NOT EXISTS "
                "changed_by_admin_id INTEGER REFERENCES admin_user(id)"
            ))
            connection.execute(text(
                "ALTER TABLE selection_decision ADD COLUMN IF NOT EXISTS "
                "admin_id INTEGER REFERENCES admin_user(id)"
            ))
            connection.execute(text(
                "ALTER TABLE selection_decision ALTER COLUMN hr_id DROP NOT NULL"
            ))
            connection.execute(text(
                "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS "
                "admin_id INTEGER REFERENCES admin_user(id)"
            ))
            connection.execute(text(
                "ALTER TABLE job ADD COLUMN IF NOT EXISTS "
                "assigned_manager_id INTEGER REFERENCES hr_user(id) ON DELETE SET NULL"
            ))
            connection.execute(text(
                "ALTER TABLE job ADD COLUMN IF NOT EXISTS "
                "company VARCHAR(120) NOT NULL DEFAULT 'Your Company'"
            ))
            connection.execute(text(
                "UPDATE job SET company = hr_user.company FROM hr_user "
                "WHERE job.created_by = hr_user.id AND job.company = 'Your Company'"
            ))
            connection.execute(text(
                "ALTER TABLE candidate ADD COLUMN IF NOT EXISTS date_of_birth DATE"
            ))
            connection.execute(text(
                "ALTER TABLE application ADD COLUMN IF NOT EXISTS "
                "oral_test_answers_json TEXT DEFAULT '[]'"
            ))
            connection.execute(text(
                "ALTER TABLE application ADD COLUMN IF NOT EXISTS oral_test_score FLOAT"
            ))
            connection.execute(text(
                "ALTER TABLE application ADD COLUMN IF NOT EXISTS "
                "oral_test_completed_at TIMESTAMP"
            ))
            connection.execute(text(
                "ALTER TABLE application ADD COLUMN IF NOT EXISTS "
                "oral_test_required BOOLEAN NOT NULL DEFAULT FALSE"
            ))
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_hr_user_email "
                "ON hr_user (email)"
            ))

    staff_without_nonces = HRUser.query.filter(
        db.or_(HRUser.reset_nonce.is_(None), HRUser.session_nonce.is_(None))
    ).all()
    for staff in staff_without_nonces:
        if not staff.reset_nonce:
            staff.reset_nonce = uuid.uuid4().hex
        if not staff.session_nonce:
            staff.session_nonce = uuid.uuid4().hex
    if staff_without_nonces:
        db.session.commit()

# Pre-warm the Sentence-BERT model at startup instead of on the first upload.
# Loading a ~90MB model mid-request is the most common cause of the dev
# server appearing to "crash" / reset the connection on first submit —
# doing it here means any download/load error shows up clearly in the
# console at startup, and the first real user request is fast.
if os.environ.get("SKIP_MODEL_WARMUP") != "1" and os.environ.get("WERKZEUG_RUN_MAIN") != "true":  # skip in the reloader's watcher process
    print("Warming up Sentence-BERT model (first run downloads ~90MB from Hugging Face)...")
    try:
        from utils.matcher import get_model
        model = get_model()
        if model is not None:
            print("Sentence-BERT ready.")
        else:
            print("Sentence-BERT unavailable — falling back to TF-IDF similarity (check internet access).")
    except Exception as e:
        print(f"Model warmup failed ({e}). The app will fall back to TF-IDF similarity.")

if __name__ == "__main__":
    # debug/reloader off by default: the reloader can kill an in-flight
    # request (e.g. mid resume-parsing) if it detects a file change,
    # which looks exactly like a connection reset. Set FLASK_DEBUG=1 to
    # re-enable it for development.
    debug_mode = os.environ.get("FLASK_DEBUG", "0") == "1"
    port = int(os.environ.get("PORT", 5000))  # Render (and most PaaS) inject PORT
    app.run(debug=debug_mode, host="0.0.0.0", port=port, threaded=True, use_reloader=debug_mode)
