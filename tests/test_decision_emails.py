import os
import unittest
from unittest.mock import patch

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["WERKZEUG_RUN_MAIN"] = "true"

from app import app, db, HRUser, Job, Candidate, Application
from utils.scheduler import send_decision_email
from werkzeug.security import generate_password_hash


class DecisionEmailTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        with app.app_context():
            db.drop_all()
            db.create_all()
            hr = HRUser(
                username="email-hr",
                password=generate_password_hash("GoodPassword123!"),
                company="Example Co",
                role="hr",
            )
            db.session.add(hr)
            db.session.flush()
            job = Job(
                title="Software Engineer",
                description="Build reliable software",
                created_by=hr.id,
            )
            db.session.add(job)
            db.session.flush()
            candidate = Candidate(
                name="Taylor Candidate",
                email="taylor@example.com",
            )
            db.session.add(candidate)
            db.session.flush()
            application = Application(
                job_id=job.id,
                candidate_id=candidate.id,
                status="Under Review",
            )
            db.session.add(application)
            db.session.commit()
            self.hr_id = hr.id
            self.job_id = job.id
            self.application_id = application.id
        self.client = app.test_client()
        self.client.post(
            "/hr/login",
            data={"username": "email-hr", "password": "GoodPassword123!"},
        )

    def tearDown(self):
        with app.app_context():
            db.session.remove()
            db.drop_all()

    @patch("app.send_decision_email", return_value=True)
    def test_hr_can_send_selected_decision_email_without_changing_status(self, send_email):
        response = self.client.post(
            f"/hr/application/{self.application_id}/decision-email",
            data={
                "decision": "selected",
                "subject": "Congratulations",
                "body": "We are pleased to proceed.",
            },
        )
        self.assertEqual(response.status_code, 302)
        send_email.assert_called_once_with(
            "taylor@example.com",
            "Taylor Candidate",
            "Software Engineer",
            "selected",
            "Congratulations",
            "We are pleased to proceed.",
        )
        with app.app_context():
            application = db.session.get(Application, self.application_id)
            self.assertEqual(application.status, "Under Review")

    @patch.dict(os.environ, {}, clear=False)
    def test_decision_email_requires_smtp_configuration(self):
        for key in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
            os.environ.pop(key, None)
        self.assertFalse(send_decision_email(
            "taylor@example.com",
            "Taylor Candidate",
            "Software Engineer",
            "rejected",
            "Application update",
            "We will not proceed.",
        ))

    def test_job_page_contains_decision_email_controls(self):
        response = self.client.get(f"/hr/job/{self.job_id}")
        self.assertIn(b"Write email", response.data)
        self.assertIn(b"Email successful candidate", response.data)
        self.assertIn(b"Email unsuccessful candidate", response.data)


if __name__ == "__main__":
    unittest.main()
