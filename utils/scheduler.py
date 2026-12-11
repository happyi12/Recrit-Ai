"""
Interview Scheduling — Email + Calendar
------------------------------------------
Generates a downloadable .ics calendar invite (works with Google
Calendar, Outlook, Apple Calendar — no OAuth needed) and optionally
sends an email notification via SMTP if credentials are configured
as environment variables:
    SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD

If SMTP isn't configured, send_interview_email() simply returns
False and the caller can still hand the candidate the .ics file.
"""
import os
import smtplib
import uuid
import base64
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from datetime import datetime, timedelta


def generate_ics(candidate_name: str, job_title: str, start_dt: datetime, duration_minutes: int = 45) -> str:
    end_dt = start_dt + timedelta(minutes=duration_minutes)
    uid = str(uuid.uuid4())
    dtstamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")

    ics = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//AI Smart Recruitment System//EN
BEGIN:VEVENT
UID:{uid}
DTSTAMP:{dtstamp}
DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}
DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}
SUMMARY:Interview — {job_title} ({candidate_name})
DESCRIPTION:Interview scheduled via AI Smart Recruitment System.
STATUS:CONFIRMED
END:VEVENT
END:VCALENDAR
"""
    return ics


def send_interview_email(to_email: str, candidate_name: str, job_title: str, when_str: str) -> bool:
    host = os.environ.get("SMTP_HOST")
    port = os.environ.get("SMTP_PORT", 587)
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")

    if not all([host, user, password, to_email]):
        return False

    body = (
        f"Hi {candidate_name},\n\n"
        f"Your interview for the {job_title} role has been scheduled for {when_str}.\n"
        f"Please be ready 5 minutes early.\n\n"
        f"Best,\nRecruitment Team"
    )
    msg = MIMEText(body)
    msg["Subject"] = f"Interview Scheduled — {job_title}"
    msg["From"] = user
    msg["To"] = to_email

    try:
        with smtplib.SMTP(host, int(port)) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(user, [to_email], msg.as_string())
        return True
    except Exception:
        return False


def send_new_job_alert(
    to_email: str,
    candidate_name: str,
    job_title: str,
    company: str,
    job_url: str,
) -> bool:
    host = os.environ.get("SMTP_HOST")
    port = os.environ.get("SMTP_PORT", 587)
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")

    if not all([host, user, password, to_email]):
        return False

    body = (
        f"Hi {candidate_name or 'Candidate'},\n\n"
        f"A new job listing has been published:\n\n"
        f"{job_title} — {company}\n"
        f"View and apply: {job_url}\n\n"
        f"Best,\nRecruitment Team"
    )
    msg = MIMEText(body)
    msg["Subject"] = f"New Job Listing: {job_title}"
    msg["From"] = user
    msg["To"] = to_email

    try:
        with smtplib.SMTP(host, int(port)) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(user, [to_email], msg.as_string())
        return True
    except Exception:
        return False


def send_decision_email(
    to_email: str,
    candidate_name: str,
    job_title: str,
    decision: str,
    subject: str,
    body: str,
) -> bool:
    host = os.environ.get("SMTP_HOST")
    port = os.environ.get("SMTP_PORT", 587)
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")

    if decision not in ("selected", "rejected"):
        return False
    if not all([host, user, password, to_email, subject.strip(), body.strip()]):
        return False

    msg = MIMEText(body)
    msg["Subject"] = subject.strip()
    msg["From"] = user
    msg["To"] = to_email

    try:
        with smtplib.SMTP(host, int(port)) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(user, [to_email], msg.as_string())
        return True
    except Exception:
        return False


def send_phone_verification_sms(to_phone: str, code: str) -> bool:
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_phone = os.environ.get("TWILIO_FROM_PHONE")
    if not all([account_sid, auth_token, from_phone, to_phone]):
        return False

    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    payload = urllib.parse.urlencode({
        "To": to_phone,
        "From": from_phone,
        "Body": f"Your RecruitAI password reset code is {code}. It expires in 10 minutes.",
    }).encode("utf-8")
    authorization = base64.b64encode(f"{account_sid}:{auth_token}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Basic {authorization}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def send_password_reset_email(to_email: str, reset_url: str) -> bool:
    host = os.environ.get("SMTP_HOST")
    port = os.environ.get("SMTP_PORT", 587)
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")

    if not all([host, user, password, to_email]):
        return False

    msg = MIMEText(
        "Use this link to reset your RecruitAI password. The link expires in one hour:\n\n"
        f"{reset_url}\n\nIf you did not request this, you can ignore this email."
    )
    msg["Subject"] = "RecruitAI password reset"
    msg["From"] = user
    msg["To"] = to_email

    try:
        with smtplib.SMTP(host, int(port)) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(user, [to_email], msg.as_string())
        return True
    except Exception:
        return False
