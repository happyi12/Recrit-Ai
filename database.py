from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
import json
import os
import uuid

db = SQLAlchemy()


class AdminUser(db.Model):
    __table_args__ = (db.Index("uq_admin_user_email", "email", unique=True),)

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(120), default="System Administrator")
    email = db.Column(db.String(150))
    reset_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    session_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    local_account_setup_used = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Company(db.Model):
    __table_args__ = (db.Index("uq_company_name", "name", unique=True),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def get_database_uri(data_dir, database_url=None):
    """Return the configured database URL, defaulting to the local SQLite file."""
    database_url = (database_url if database_url is not None
                    else os.environ.get("DATABASE_URL", "")).strip()
    if not database_url:
        return "sqlite:///" + os.path.join(data_dir, "instance", "recruitment.db")
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://"):]
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://"):]
    return database_url


class HRUser(db.Model):
    __table_args__ = (db.Index("uq_hr_user_email", "email", unique=True),)

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    company = db.Column(db.String(120), default="Your Company")
    role = db.Column(db.String(20), nullable=False, default="hr")
    email = db.Column(db.String(150))
    reset_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    session_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    is_active = db.Column(db.Boolean, nullable=False, default=True)


class Job(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    company = db.Column(db.String(120), nullable=False, default="Your Company")
    description = db.Column(db.Text, nullable=False)
    required_skills_json = db.Column(db.Text, default="[]")
    required_experience = db.Column(db.Float, default=0.0)
    qualifications = db.Column(db.Text)
    available_positions = db.Column(db.Integer, default=1)
    application_deadline = db.Column(db.String(100))
    status = db.Column(db.String(20), default="published")
    created_by = db.Column(db.Integer, db.ForeignKey("hr_user.id"))
    assigned_manager_id = db.Column(
        db.Integer, db.ForeignKey("hr_user.id", ondelete="SET NULL")
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    assigned_manager = db.relationship("HRUser", foreign_keys=[assigned_manager_id])

    @property
    def required_skills(self):
        return json.loads(self.required_skills_json or "[]")

    @required_skills.setter
    def required_skills(self, value):
        self.required_skills_json = json.dumps(value)


class Candidate(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150))
    email = db.Column(db.String(150))
    phone = db.Column(db.String(50))
    date_of_birth = db.Column(db.Date)
    resume_path = db.Column(db.String(300))
    skills_json = db.Column(db.Text, default="[]")
    education_json = db.Column(db.Text, default="[]")
    experience_json = db.Column(db.Text, default="[]")
    certifications_json = db.Column(db.Text, default="[]")
    experience_years = db.Column(db.Float, default=0.0)
    raw_text = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def skills(self):
        return json.loads(self.skills_json or "[]")

    @skills.setter
    def skills(self, value):
        self.skills_json = json.dumps(value)

    @property
    def education(self):
        return json.loads(self.education_json or "[]")

    @education.setter
    def education(self, value):
        self.education_json = json.dumps(value)

    @property
    def experience(self):
        return json.loads(self.experience_json or "[]")

    @experience.setter
    def experience(self, value):
        self.experience_json = json.dumps(value)

    @property
    def certifications(self):
        return json.loads(self.certifications_json or "[]")

    @certifications.setter
    def certifications(self, value):
        self.certifications_json = json.dumps(value)


class CandidateAccount(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    candidate_id = db.Column(db.Integer, db.ForeignKey("candidate.id", ondelete="CASCADE"),
                             nullable=False, unique=True)
    email = db.Column(db.String(150), nullable=False, unique=True)
    password = db.Column(db.String(255), nullable=False)
    job_alerts_enabled = db.Column(db.Boolean, nullable=False, default=True)
    reset_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    session_nonce = db.Column(db.String(64), default=lambda: uuid.uuid4().hex)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    candidate = db.relationship("Candidate", backref=db.backref("account", uselist=False))

class Application(db.Model):
    __table_args__ = (
        db.UniqueConstraint("job_id", "candidate_id", name="uq_application_job_candidate"),
    )

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False)
    candidate_id = db.Column(db.Integer, db.ForeignKey("candidate.id"), nullable=False)

    ats_score = db.Column(db.Float, default=0.0)
    semantic_score = db.Column(db.Float, default=0.0)
    keyword_score = db.Column(db.Float, default=0.0)
    experience_score = db.Column(db.Float, default=0.0)
    verdict = db.Column(db.String(50))

    matched_skills_json = db.Column(db.Text, default="[]")
    missing_skills_json = db.Column(db.Text, default="[]")
    summary = db.Column(db.Text)

    hr_questions_json = db.Column(db.Text, default="[]")
    technical_questions_json = db.Column(db.Text, default="[]")
    voice_eval_json = db.Column(db.Text, default="{}")
    oral_test_answers_json = db.Column(db.Text, default="[]")
    oral_test_score = db.Column(db.Float)
    oral_test_completed_at = db.Column(db.DateTime)
    oral_test_required = db.Column(db.Boolean, nullable=False, default=False)
    score_weights_json = db.Column(db.Text, default="{}")
    scoring_version = db.Column(db.String(40), default="qualifications-v2")

    interview_datetime = db.Column(db.String(100))
    interview_location = db.Column(db.String(300))
    meeting_link = db.Column(db.String(500))
    interview_feedback = db.Column(db.Text)
    interview_status = db.Column(db.String(30), default="Not Scheduled")
    status = db.Column(db.String(30), default="Submitted")
    status_reason = db.Column(db.Text)
    recommendation = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    job = db.relationship("Job", backref="applications")
    candidate = db.relationship("Candidate", backref="applications")

    def _prop(name):
        def getter(self):
            return json.loads(getattr(self, f"{name}_json") or "[]")
        def setter(self, value):
            setattr(self, f"{name}_json", json.dumps(value))
        return property(getter, setter)

    matched_skills = _prop("matched_skills")
    missing_skills = _prop("missing_skills")
    hr_questions = _prop("hr_questions")
    technical_questions = _prop("technical_questions")

    @property
    def voice_eval(self):
        return json.loads(self.voice_eval_json or "{}")

    @voice_eval.setter
    def voice_eval(self, value):
        self.voice_eval_json = json.dumps(value)

    @property
    def scoring_weights(self):
        return json.loads(self.score_weights_json or "{}")

    @scoring_weights.setter
    def scoring_weights(self, value):
        self.score_weights_json = json.dumps(value)

    @property
    def oral_test_answers(self):
        return json.loads(self.oral_test_answers_json or "[]")

    @oral_test_answers.setter
    def oral_test_answers(self, value):
        self.oral_test_answers_json = json.dumps(value)


class ApplicationDocument(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_type = db.Column(db.String(30), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(255), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    application = db.relationship(
        "Application",
        backref=db.backref("documents", cascade="all, delete-orphan"),
    )


class FairnessDisclosure(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(
        db.Integer, db.ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    gender_group = db.Column(db.String(80))
    consented_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    application = db.relationship(
        "Application",
        backref=db.backref("fairness_disclosure", uselist=False, cascade="all, delete-orphan"),
    )


class ApplicationStatusHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey("application.id", ondelete="CASCADE"), nullable=False)
    from_status = db.Column(db.String(30))
    to_status = db.Column(db.String(30), nullable=False)
    reason = db.Column(db.Text)
    changed_by = db.Column(db.Integer, db.ForeignKey("hr_user.id"))
    changed_by_admin_id = db.Column(db.Integer, db.ForeignKey("admin_user.id"))
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)

    application = db.relationship("Application", backref="status_history")
    hr = db.relationship("HRUser")
    admin = db.relationship("AdminUser")


class SelectionDecision(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey("application.id", ondelete="CASCADE"),
                               nullable=False, unique=True)
    hr_id = db.Column(db.Integer, db.ForeignKey("hr_user.id"))
    admin_id = db.Column(db.Integer, db.ForeignKey("admin_user.id"))
    decision = db.Column(db.String(20), nullable=False)
    reason = db.Column(db.Text)
    decided_at = db.Column(db.DateTime, default=datetime.utcnow)

    application = db.relationship("Application", backref="selection_decision")
    hr = db.relationship("HRUser")
    admin = db.relationship("AdminUser")


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    candidate_id = db.Column(db.Integer, db.ForeignKey("candidate.id", ondelete="CASCADE"))
    hr_id = db.Column(db.Integer, db.ForeignKey("hr_user.id", ondelete="CASCADE"))
    application_id = db.Column(db.Integer, db.ForeignKey("application.id", ondelete="CASCADE"))
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    notification_type = db.Column(db.String(50), nullable=False)
    read_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    candidate = db.relationship("Candidate", backref="notifications")
    hr = db.relationship("HRUser", backref="notifications")
    application = db.relationship("Application", backref="notifications")


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    hr_id = db.Column(db.Integer, db.ForeignKey("hr_user.id"))
    admin_id = db.Column(db.Integer, db.ForeignKey("admin_user.id"))
    action = db.Column(db.String(100), nullable=False)
    entity_type = db.Column(db.String(50), nullable=False)
    entity_id = db.Column(db.Integer)
    metadata_json = db.Column(db.Text, default="{}")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    hr = db.relationship("HRUser", backref="audit_logs")
    admin = db.relationship("AdminUser")
