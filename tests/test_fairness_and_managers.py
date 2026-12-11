import os
import tempfile
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

_environment = {
    key: os.environ.get(key)
    for key in ("DATABASE_URL", "ADMIN_USERNAME", "WERKZEUG_RUN_MAIN")
}
os.environ.update({
    "DATABASE_URL": "sqlite://",
    "ADMIN_USERNAME": "",
    "WERKZEUG_RUN_MAIN": "true",
})

from app import (
    app, db, AdminUser, HRUser, Job, Candidate, CandidateAccount,
    Application, ApplicationDocument, ApplicationStatusHistory, SelectionDecision,
    AuditLog, Notification,
)
from werkzeug.security import generate_password_hash
from utils.fairness import calculate_fairness_audit

for _key, _value in _environment.items():
    if _value is None:
        os.environ.pop(_key, None)
    else:
        os.environ[_key] = _value


class FairnessAuditTests(unittest.TestCase):
    def test_suppresses_small_groups_and_reports_aggregate_outcomes(self):
        applications = [
            SimpleNamespace(
                fairness_disclosure=SimpleNamespace(gender_group="Group A"),
                status=status,
            )
            for status in ("Selected", "Shortlisted", "Rejected", "Rejected", "Rejected")
        ]
        applications.extend(
            SimpleNamespace(
                fairness_disclosure=SimpleNamespace(gender_group="Group B"),
                status="Selected",
            )
            for _ in range(4)
        )

        audit = calculate_fairness_audit(applications)

        self.assertEqual(len(audit["gender"]), 1)
        self.assertEqual(audit["gender"][0]["label"], "Group A")
        self.assertEqual(audit["gender"][0]["applications"], 5)
        self.assertEqual(audit["gender"][0]["advanced"], 2)
        self.assertEqual(audit["gender"][0]["selected"], 1)
        self.assertEqual(audit["gender"][0]["selection_rate_ratio"], 1.0)
        self.assertNotIn("ethnicity", audit)


class ManagerAccessTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        with app.app_context():
            db.drop_all()
            db.create_all()
            self.admin = AdminUser(
                username="test-admin",
                password=generate_password_hash("GoodPassword123!"),
            )
            self.hr = HRUser(
                username="test-hr",
                password=generate_password_hash("GoodPassword123!"),
                company="Example Co",
                role="hr",
            )
            self.manager = HRUser(
                username="test-manager",
                password=generate_password_hash("GoodPassword123!"),
                company="Example Co",
                role="manager",
            )
            other_hr = HRUser(
                username="other-hr",
                password=generate_password_hash("GoodPassword123!"),
                company="Other Co",
                role="hr",
            )
            db.session.add_all([self.admin, self.hr, self.manager, other_hr])
            db.session.flush()
            self.assigned_job = Job(
                title="Assigned", description="Assigned role", created_by=self.hr.id,
                assigned_manager_id=self.manager.id,
            )
            self.unassigned_job = Job(
                title="Unassigned", description="Other role", created_by=other_hr.id,
            )
            db.session.add_all([self.assigned_job, self.unassigned_job])
            db.session.commit()
            self.admin_id = self.admin.id
            self.hr_id = self.hr.id
            self.manager_id = self.manager.id
            self.assigned_job_id = self.assigned_job.id
            self.unassigned_job_id = self.unassigned_job.id
        self.client = app.test_client()

    def tearDown(self):
        with app.app_context():
            db.session.remove()
            db.drop_all()

    def test_hr_job_deadline_rejects_past_dates(self):
        self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        page = self.client.get("/hr/job/new")
        today = datetime.utcnow().date().isoformat()
        self.assertIn(f'min="{today}"'.encode(), page.data)

        past_date = (datetime.utcnow().date() - timedelta(days=1)).isoformat()
        response = self.client.post(
            "/hr/job/new",
            data={
                "title": "Past Deadline Role",
                "description": "Test role",
                "qualifications": "",
                "required_experience": "0",
                "available_positions": "1",
                "application_deadline": past_date,
                "status": "published",
                "assigned_manager_id": "",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertIsNone(Job.query.filter_by(title="Past Deadline Role").first())

    def test_hr_can_set_and_edit_vacancy_organisation(self):
        self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
        )
        response = self.client.post(
            "/hr/job/new",
            data={
                "title": "Company Branded Role",
                "company": "Vacancy Company",
                "description": "Build software with Python",
                "qualifications": "",
                "required_experience": "0",
                "available_positions": "1",
                "application_deadline": "",
                "status": "published",
                "assigned_manager_id": "",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            job = Job.query.filter_by(title="Company Branded Role").one()
            self.assertEqual(job.company, "Vacancy Company")
            job_id = job.id

        response = self.client.get("/jobs")
        self.assertIn(b"Vacancy Company", response.data)
        response = self.client.get(f"/hr/job/{job_id}/edit")
        self.assertIn(b'value="Vacancy Company"', response.data)

        self.client.post(
            f"/hr/job/{job_id}/edit",
            data={
                "title": "Company Branded Role",
                "company": "Updated Vacancy Company",
                "description": "Build software with Python",
                "qualifications": "",
                "required_experience": "0",
                "available_positions": "1",
                "application_deadline": "",
                "status": "published",
                "assigned_manager_id": "",
            },
        )
        with app.app_context():
            self.assertEqual(db.session.get(Job, job_id).company, "Updated Vacancy Company")

    def test_hr_cannot_delete_job_with_applications(self):
        self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        with app.app_context():
            candidate = Candidate(name="Deleted Applicant", email="deleted@example.com")
            db.session.add(candidate)
            db.session.flush()
            application = Application(
                job_id=self.assigned_job_id,
                candidate_id=candidate.id,
                status="Submitted",
            )
            db.session.add(application)
            db.session.commit()
            application_id = application.id

        response = self.client.post(
            f"/hr/job/{self.assigned_job_id}/delete",
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertIsNotNone(db.session.get(Job, self.assigned_job_id))
            self.assertIsNotNone(db.session.get(Application, application_id))
            self.assertIsNotNone(Candidate.query.filter_by(
                email="deleted@example.com"
            ).first())

    def test_manager_can_access_only_assigned_vacancies(self):
        response = self.client.post(
            "/manager/login",
            data={"username": "test-manager", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get(f"/manager/job/{self.assigned_job_id}").status_code, 200
        )
        self.assertEqual(
            self.client.get(f"/manager/job/{self.unassigned_job_id}").status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/hr/job/{self.assigned_job_id}").status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/fairness/job/{self.assigned_job_id}").status_code, 403
        )

    def test_hr_dashboard_can_delete_empty_jobs_and_cancel_jobs_with_applications(self):
        with app.app_context():
            empty_job = Job(
                title="Empty vacancy",
                description="No applicants yet",
                created_by=self.hr_id,
            )
            candidate = Candidate(name="Applicant", email="applicant@example.com")
            db.session.add_all([empty_job, candidate])
            db.session.flush()
            db.session.add(Application(
                job_id=self.assigned_job_id,
                candidate_id=candidate.id,
            ))
            db.session.commit()
            empty_job_id = empty_job.id

        self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
        )
        dashboard = self.client.get("/hr/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Delete vacancy", dashboard.data)
        self.assertIn(b"Cancel vacancy", dashboard.data)

        deleted = self.client.post(f"/hr/job/{empty_job_id}/delete")
        self.assertEqual(deleted.status_code, 302)
        self.assertEqual(
            self.client.post(f"/hr/job/{self.unassigned_job_id}/delete").status_code,
            403,
        )
        with app.app_context():
            self.assertIsNone(db.session.get(Job, empty_job_id))

        rejected_delete = self.client.post(f"/hr/job/{self.assigned_job_id}/delete")
        self.assertEqual(rejected_delete.status_code, 302)
        with app.app_context():
            self.assertIsNotNone(db.session.get(Job, self.assigned_job_id))
            self.assertEqual(
                db.session.query(Application)
                .filter_by(job_id=self.assigned_job_id)
                .count(),
                1,
            )

        cancelled = self.client.post(f"/hr/job/{self.assigned_job_id}/close")
        self.assertEqual(cancelled.status_code, 302)
        with app.app_context():
            self.assertEqual(
                db.session.get(Job, self.assigned_job_id).status,
                "closed",
            )
            self.assertEqual(
                db.session.query(Application)
                .filter_by(job_id=self.assigned_job_id)
                .count(),
                1,
            )

    def test_hr_assignment_and_fairness_access(self):
        response = self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get(f"/fairness/job/{self.assigned_job_id}").status_code, 200
        )
        self.assertEqual(
            self.client.get(f"/fairness/job/{self.unassigned_job_id}").status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/hr/job/{self.assigned_job_id}/edit").status_code, 200
        )

    def test_application_form_collects_gender_without_ethnicity(self):
        with app.app_context():
            candidate = Candidate(name="Fairness Test", email="fairness@example.com")
            db.session.add(candidate)
            db.session.flush()
            account = CandidateAccount(
                candidate_id=candidate.id,
                email=candidate.email,
                password=generate_password_hash("CandidatePassword123!"),
            )
            db.session.add(account)
            db.session.commit()

        self.client.post(
            "/candidate/login",
            data={
                "email": "fairness@example.com",
                "password": "CandidatePassword123!",
            },
        )
        response = self.client.get(f"/apply/{self.assigned_job_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="date_of_birth"', response.data)
        self.assertIn(b'name="application_letter"', response.data)
        self.assertIn(b'name="transcripts"', response.data)
        self.assertIn(b"multiple", response.data)
        self.assertIn(b"Gender self-description", response.data)
        self.assertNotIn(b"ethnicity", response.data.lower())
        self.assertNotIn(b"race", response.data.lower())

    @patch("app.generate_questions", return_value={"hr": [], "technical": []})
    @patch("app.summarize_resume", return_value="Resume summary")
    @patch("app.skill_gap", return_value={"matched_skills": [], "missing_skills": []})
    @patch("app.compute_ats_score", return_value={
        "ats_score": 72.0,
        "semantic_score": 70.0,
        "keyword_score": 75.0,
        "experience_score": 70.0,
        "verdict": "Good match",
        "scoring_version": "test",
        "scoring_weights": {},
    })
    @patch("app.parse_resume", return_value={
        "experience_years": 0,
        "raw_text": "Resume text",
        "skills": [],
        "education": [],
    })
    def test_application_uploads_documents_and_requires_oral_test(
        self, parse_resume, score_resume, match_skills, summarize, questions
    ):
        with app.app_context():
            candidate = Candidate(name="Applicant", email="applicant@example.com")
            db.session.add(candidate)
            db.session.flush()
            db.session.add(CandidateAccount(
                candidate_id=candidate.id,
                email=candidate.email,
                password=generate_password_hash("CandidatePassword123!"),
            ))
            db.session.commit()

        with tempfile.TemporaryDirectory() as upload_dir:
            with patch("app.UPLOAD_DIR", upload_dir):
                client = app.test_client()
                client.post(
                    "/candidate/login",
                    data={
                        "email": "applicant@example.com",
                        "password": "CandidatePassword123!",
                    },
                )
                invalid_response = client.post(
                    f"/apply/{self.assigned_job_id}",
                    data={"date_of_birth": "2099-01-01"},
                )
                self.assertEqual(invalid_response.status_code, 302)
                with app.app_context():
                    self.assertEqual(
                        Application.query.filter_by(
                            job_id=self.assigned_job_id
                        ).count(),
                        0,
                    )
                response = client.post(
                    f"/apply/{self.assigned_job_id}",
                    data={
                        "date_of_birth": "1998-06-15",
                        "resume": (BytesIO(b"resume"), "resume.txt"),
                        "application_letter": (BytesIO(b"letter"), "letter.pdf"),
                        "transcripts": [
                            (BytesIO(b"transcript"), "transcript.pdf"),
                            (BytesIO(b"certificate"), "certificate.png"),
                        ],
                    },
                    content_type="multipart/form-data",
                    follow_redirects=True,
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Required candidate assessment", response.data)
                with app.app_context():
                    candidate = Candidate.query.filter_by(
                        email="applicant@example.com"
                    ).one()
                    application = Application.query.filter_by(
                        candidate_id=candidate.id,
                        job_id=self.assigned_job_id,
                    ).one()
                    self.assertEqual(
                        candidate.date_of_birth.isoformat(), "1998-06-15"
                    )
                    self.assertTrue(application.oral_test_required)
                    self.assertEqual(
                        ApplicationDocument.query.filter_by(
                            application_id=application.id,
                            document_type="application_letter",
                        ).count(),
                        1,
                    )
                    self.assertEqual(
                        ApplicationDocument.query.filter_by(
                            application_id=application.id,
                            document_type="transcript_or_certificate",
                        ).count(),
                        2,
                    )
                    document = ApplicationDocument.query.filter_by(
                        application_id=application.id,
                        document_type="application_letter",
                    ).one()
                    document_id = document.id
                    application_id = application.id
                document_response = client.get(
                    f"/applications/{application_id}/documents/{document_id}"
                )
                self.assertEqual(document_response.status_code, 200)
                self.assertEqual(document_response.data, b"letter")
                document_response.close()
                self.assertEqual(client.get(f"/results/{application_id}").status_code, 302)
                unauthorized_client = app.test_client()
                unauthorized_client.post(
                    "/hr/login",
                    data={
                        "username": "other-hr",
                        "password": "GoodPassword123!",
                    },
                )
                self.assertEqual(
                    unauthorized_client.get(
                        f"/applications/{application_id}/documents/{document_id}"
                    ).status_code,
                    403,
                )

    def test_oral_test_scores_out_of_50_and_is_required_for_results(self):
        with app.app_context():
            candidate = Candidate(name="Oral Candidate", email="oral@example.com")
            db.session.add(candidate)
            db.session.flush()
            db.session.add(CandidateAccount(
                candidate_id=candidate.id,
                email=candidate.email,
                password=generate_password_hash("CandidatePassword123!"),
            ))
            application = Application(
                job_id=self.assigned_job_id,
                candidate_id=candidate.id,
                status="Submitted",
                oral_test_required=True,
            )
            db.session.add(application)
            db.session.commit()
            application_id = application.id

        client = app.test_client()
        client.post(
            "/candidate/login",
            data={"email": "oral@example.com", "password": "CandidatePassword123!"},
        )
        response = client.get(f"/results/{application_id}")
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/oral-test/{application_id}", response.location)

        answers = [{"transcript": "A complete answer to this question."} for _ in range(5)]
        response = client.post(
            f"/oral-test/{application_id}/submit",
            json={"answers": answers[:-1]},
        )
        self.assertEqual(response.status_code, 400)
        with patch("utils.matcher.semantic_similarity", return_value=0.8):
            response = client.post(
                f"/oral-test/{application_id}/submit",
                json={"answers": answers},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["score_out_of_50"], 40.0)
        self.assertEqual(client.get(f"/results/{application_id}").status_code, 200)
        with app.app_context():
            saved_application = Application.query.get(application_id)
            self.assertEqual(saved_application.oral_test_score, 40.0)
            self.assertEqual(saved_application.ats_score, 0.0)
        response = client.post(
            f"/oral-test/{application_id}/submit",
            json={"answers": answers},
        )
        self.assertEqual(response.status_code, 409)

    def test_hr_candidate_performance_excel_contains_dob_and_oral_mark(self):
        from openpyxl import load_workbook

        with app.app_context():
            candidate = Candidate(
                name="Excel Candidate",
                email="excel@example.com",
                date_of_birth=datetime.strptime("1995-02-03", "%Y-%m-%d").date(),
            )
            db.session.add(candidate)
            db.session.flush()
            application = Application(
                job_id=self.assigned_job_id,
                candidate_id=candidate.id,
                ats_score=74.5,
                status="Shortlisted",
                oral_test_score=41.0,
                oral_test_completed_at=datetime(2026, 1, 2, 12, 0),
                oral_test_required=True,
            )
            db.session.add(application)
            db.session.commit()

        hr_client = app.test_client()
        hr_client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
        )
        response = hr_client.get(
            f"/hr/job/{self.assigned_job_id}/candidate-performance.xlsx"
        )
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.data), read_only=True)
        worksheet = workbook["Candidate Performance"]
        rows = list(worksheet.values)
        workbook.close()
        self.assertIn("Date of birth", rows[0])
        self.assertIn("Oral communication mark / 50", rows[0])
        self.assertEqual(rows[1][0], "Excel Candidate")
        self.assertEqual(rows[1][2], "1995-02-03")
        self.assertEqual(rows[1][6], 41.0)
        self.assertEqual(
            hr_client.get(
                f"/hr/job/{self.unassigned_job_id}/candidate-performance.xlsx"
            ).status_code,
            403,
        )

    def test_admin_can_create_manager_and_hr_can_assign_matching_company(self):
        self.client.post(
            "/admin/login",
            data={"username": "test-admin", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        response = self.client.post(
            "/admin/line-managers",
            data={
                "username": "new-manager",
                "email": "new-manager@example.com",
                "company": "Example Co",
                "password": "StrongPassword123!",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        with app.app_context():
            manager = HRUser.query.filter_by(username="new-manager").one()
            manager_id = manager.id
            self.assertEqual(manager.role, "manager")

        self.client.post(
            "/hr/login",
            data={"username": "test-hr", "password": "GoodPassword123!"},
            follow_redirects=True,
        )
        response = self.client.post(
            f"/hr/job/{self.assigned_job_id}/edit",
            data={
                "title": "Assigned",
                "description": "Assigned role",
                "qualifications": "",
                "required_experience": "0",
                "available_positions": "1",
                "application_deadline": "",
                "status": "published",
                "assigned_manager_id": str(manager_id),
            },
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertEqual(
                Job.query.get(self.assigned_job_id).assigned_manager_id, manager_id
            )

        self.client.post(
            "/manager/login",
            data={"username": "new-manager", "password": "StrongPassword123!"},
        )
        self.assertEqual(
            self.client.get(f"/manager/job/{self.assigned_job_id}").status_code, 200
        )

    def test_admin_can_manage_accounts_and_disabled_users_cannot_log_in(self):
        admin_client = app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "test-admin", "password": "GoodPassword123!"},
        )
        response = admin_client.post(
            "/admin/users/hr",
            data={
                "username": "managed-hr",
                "email": "managed-hr@example.com",
                "company": "Example Co",
                "password": "ManagedPassword123!",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        with app.app_context():
            managed_hr = HRUser.query.filter_by(username="managed-hr").one()
            managed_hr_id = managed_hr.id

        staff_client = app.test_client()
        self.assertEqual(
            staff_client.post(
                "/hr/login",
                data={"username": "managed-hr", "password": "ManagedPassword123!"},
            ).status_code,
            302,
        )
        admin_client.post(f"/admin/users/staff/{managed_hr_id}/toggle")
        self.assertEqual(staff_client.get("/hr/dashboard").status_code, 302)
        response = staff_client.post(
            "/hr/login",
            data={"username": "managed-hr", "password": "ManagedPassword123!"},
            follow_redirects=True,
        )
        self.assertIn(b"Invalid credentials", response.data)

        admin_client.post(
            "/admin/users/candidate",
            data={
                "name": "Managed Candidate",
                "email": "managed-candidate@example.com",
                "phone": "",
                "password": "CandidatePassword123!",
            },
        )
        candidate_client = app.test_client()
        self.assertEqual(
            candidate_client.post(
                "/candidate/login",
                data={
                    "email": "managed-candidate@example.com",
                    "password": "CandidatePassword123!",
                },
            ).status_code,
            302,
        )
        with app.app_context():
            candidate_account = CandidateAccount.query.filter_by(
                email="managed-candidate@example.com"
            ).one()
            candidate_account_id = candidate_account.id
        admin_client.post(
            f"/admin/users/candidate/{candidate_account_id}/toggle"
        )
        self.assertEqual(candidate_client.get("/candidate/dashboard").status_code, 302)
        with app.app_context():
            self.assertFalse(CandidateAccount.query.get(candidate_account_id).is_active)
            admin_logs = AuditLog.query.filter_by(admin_id=self.admin_id).count()
            self.assertGreaterEqual(admin_logs, 3)
        admin_client.post(
            f"/admin/users/candidate/{candidate_account_id}/toggle"
        )
        self.assertEqual(
            candidate_client.post(
                "/candidate/login",
                data={
                    "email": "managed-candidate@example.com",
                    "password": "CandidatePassword123!",
                },
            ).status_code,
            302,
        )

    def test_admin_can_edit_jobs_and_review_global_applications(self):
        with app.app_context():
            selected_candidate = Candidate(
                name="Already Selected", email="selected@example.com"
            )
            target_candidate = Candidate(
                name="Review Candidate", email="review@example.com"
            )
            db.session.add_all([selected_candidate, target_candidate])
            db.session.flush()
            filled_application = Application(
                job_id=self.assigned_job_id,
                candidate_id=selected_candidate.id,
                status="Selected",
            )
            target_application = Application(
                job_id=self.assigned_job_id,
                candidate_id=target_candidate.id,
                status="Submitted",
            )
            db.session.add_all([filled_application, target_application])
            db.session.commit()
            target_application_id = target_application.id

        admin_client = app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "test-admin", "password": "GoodPassword123!"},
        )
        self.assertEqual(admin_client.get("/admin/jobs").status_code, 200)
        self.assertEqual(admin_client.get("/admin/applications").status_code, 200)
        self.assertEqual(
            admin_client.get(
                f"/admin/jobs/{self.assigned_job_id}/edit"
            ).status_code,
            200,
        )
        self.assertEqual(
            admin_client.get(f"/results/{target_application_id}").status_code, 200
        )

        response = admin_client.post(
            f"/admin/jobs/{self.assigned_job_id}/edit",
            data={
                "title": "Admin Updated Vacancy",
                "description": "Updated role for testing",
                "qualifications": "Relevant experience",
                "required_experience": "1",
                "available_positions": "1",
                "application_deadline": "",
                "status": "closed",
            },
        )
        self.assertEqual(response.status_code, 302)
        response = admin_client.post(
            f"/admin/applications/{target_application_id}/status",
            data={"status": "Selected", "reason": "Admin override after review"},
        )
        self.assertEqual(response.status_code, 302)

        with app.app_context():
            job = Job.query.get(self.assigned_job_id)
            application = Application.query.get(target_application_id)
            history = ApplicationStatusHistory.query.filter_by(
                application_id=target_application_id
            ).one()
            decision = SelectionDecision.query.filter_by(
                application_id=target_application_id
            ).one()
            log = AuditLog.query.filter_by(
                entity_type="application",
                entity_id=target_application_id,
                action="application.status_overridden",
            ).one()
            self.assertEqual(job.title, "Admin Updated Vacancy")
            self.assertEqual(job.status, "closed")
            self.assertEqual(application.status, "Selected")
            self.assertIsNone(history.changed_by)
            self.assertEqual(history.changed_by_admin_id, self.admin_id)
            self.assertIsNone(decision.hr_id)
            self.assertEqual(decision.admin_id, self.admin_id)
            self.assertEqual(log.admin_id, self.admin_id)
            self.assertEqual(
                Notification.query.filter_by(
                    application_id=target_application_id,
                    notification_type="decision",
                ).count(),
                1,
            )
        self.assertEqual(admin_client.get("/admin/audit").status_code, 200)
        self.assertEqual(admin_client.get("/admin/analytics").status_code, 200)

    def test_admin_application_override_requires_reason(self):
        with app.app_context():
            candidate = Candidate(name="No Reason", email="no-reason@example.com")
            db.session.add(candidate)
            db.session.flush()
            application = Application(
                job_id=self.assigned_job_id,
                candidate_id=candidate.id,
                status="Submitted",
            )
            db.session.add(application)
            db.session.commit()
            application_id = application.id

        self.client.post(
            "/admin/login",
            data={"username": "test-admin", "password": "GoodPassword123!"},
        )
        response = self.client.post(
            f"/admin/applications/{application_id}/status",
            data={"status": "Rejected", "reason": ""},
            follow_redirects=True,
        )
        self.assertIn(b"Enter a reason", response.data)
        with app.app_context():
            self.assertEqual(Application.query.get(application_id).status, "Submitted")
            self.assertEqual(
                ApplicationStatusHistory.query.filter_by(
                    application_id=application_id
                ).count(),
                0,
            )

    @patch("app.send_password_reset_email", return_value=True)
    def test_staff_reset_links_are_one_time_and_invalidate_sessions(self, send_email):
        test_cases = (
            ("test-hr", "hr", "/hr/login", "hr/dashboard", "hr@example.com"),
            ("test-manager", "manager", "/manager/login", "manager/dashboard", "manager@example.com"),
        )
        for username, role, login_path, dashboard_path, email in test_cases:
            with app.app_context():
                staff = HRUser.query.filter_by(username=username).one()
                staff.email = email
                db.session.commit()

            client = app.test_client()
            client.post(
                login_path,
                data={"username": username, "password": "GoodPassword123!"},
            )
            response = client.post(
                "/staff/password-reset",
                data={"email": email},
                follow_redirects=True,
            )
            self.assertIn(b"If that work email belongs", response.data)
            reset_url = send_email.call_args.args[1]
            reset_path = urlsplit(reset_url).path
            response = client.post(
                reset_path,
                data={"password": "NewStrongPassword456!"},
                follow_redirects=True,
            )
            self.assertIn(b"Your password has been reset", response.data)
            self.assertEqual(client.get(f"/{dashboard_path}").status_code, 302)
            self.assertEqual(
                client.get(reset_path, follow_redirects=True).status_code, 200
            )
            self.assertIn(b"invalid or expired", client.get(reset_path, follow_redirects=True).data)
            self.assertEqual(
                client.post(
                    login_path,
                    data={"username": username, "password": "NewStrongPassword456!"},
                ).status_code,
                302,
            )

    @patch.dict(os.environ, {
        "SMTP_HOST": "smtp.example.com",
        "SMTP_USER": "mailer@example.com",
        "SMTP_PASSWORD": "test-smtp-password",
    })
    @patch("app.send_password_reset_email", return_value=True)
    def test_admin_reset_links_are_one_time_and_invalidate_sessions(self, send_email):
        with app.app_context():
            admin = AdminUser.query.filter_by(username="test-admin").one()
            admin.email = "admin@example.com"
            db.session.commit()

        client = app.test_client()
        client.post(
            "/admin/login",
            data={"username": "test-admin", "password": "GoodPassword123!"},
        )
        response = client.post(
            "/admin/password-reset",
            data={"email": "admin@example.com"},
            follow_redirects=True,
        )
        self.assertIn(b"If that email belongs to an admin account", response.data)
        reset_url = send_email.call_args.args[1]
        reset_path = urlsplit(reset_url).path

        response = client.post(
            reset_path,
            data={"password": "NewStrongPassword456!"},
            follow_redirects=True,
        )
        self.assertIn(b"Your password has been reset", response.data)
        self.assertEqual(client.get("/admin/dashboard").status_code, 302)
        self.assertIn(
            b"invalid or expired",
            client.get(reset_path, follow_redirects=True).data,
        )
        self.assertEqual(
            client.post(
                "/admin/login",
                data={"username": "test-admin", "password": "NewStrongPassword456!"},
            ).status_code,
            302,
        )
        self.assertEqual(client.get("/admin/dashboard").status_code, 200)

    @patch.dict(os.environ, {
        "SMTP_HOST": "",
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
    })
    def test_admin_reset_reports_missing_recovery_configuration(self):
        response = self.client.post(
            "/admin/password-reset",
            data={"email": "admin@example.com"},
            follow_redirects=True,
        )
        self.assertIn(b"Admin password recovery is not configured", response.data)

    @patch.dict(os.environ, {
        "ADMIN_LOCAL_PASSWORD_RESET": "1",
        "ADMIN_USERNAME": "test-admin",
    }, clear=False)
    def test_local_admin_reset_generates_single_use_link_only_for_loopback(self):
        response = self.client.post(
            "/admin/password-reset",
            data={"method": "local"},
        )
        self.assertIn(b"Your reset link is ready", response.data)
        link_prefix = b'href="/admin/password-reset/'
        link_start = response.data.index(link_prefix) + len(b'href="')
        link_end = response.data.index(b'"', link_start)
        reset_path = response.data[link_start:link_end].decode()

        response = self.client.post(
            reset_path,
            data={"password": "NewStrongPassword456!"},
            follow_redirects=True,
        )
        self.assertIn(b"Your password has been reset", response.data)

        blocked_client = app.test_client()
        response = blocked_client.post(
            "/admin/password-reset",
            data={"method": "local"},
            environ_base={"REMOTE_ADDR": "192.168.1.25"},
            follow_redirects=True,
        )
        self.assertIn(b"only available from this computer", response.data)

    @patch.dict(os.environ, {
        "ADMIN_LOCAL_PASSWORD_RESET": "1",
        "ADMIN_USERNAME": "test-admin",
    }, clear=False)
    def test_local_create_account_replaces_credentials_once(self):
        response = self.client.get("/admin/login")
        self.assertIn(b"Create account", response.data)
        response = self.client.post(
            "/admin/create-account",
            data={
                "username": "replacement-admin",
                "password": "ReplacementPassword123!",
                "password_confirm": "ReplacementPassword123!",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Admin account updated", response.data)
        with app.app_context():
            admins = AdminUser.query.all()
            self.assertEqual(len(admins), 1)
            self.assertEqual(admins[0].username, "replacement-admin")
            self.assertTrue(admins[0].local_account_setup_used)

        fresh_client = app.test_client()
        response = fresh_client.post(
            "/admin/login",
            data={
                "username": "replacement-admin",
                "password": "ReplacementPassword123!",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(fresh_client.get("/admin/dashboard").status_code, 200)

        response = self.client.get("/admin/login")
        self.assertNotIn(b"Create account", response.data)
        response = self.client.get("/admin/create-account", follow_redirects=True)
        self.assertIn(b"already been used", response.data)

        blocked_client = app.test_client()
        self.assertEqual(
            blocked_client.get(
                "/admin/create-account",
                environ_base={"REMOTE_ADDR": "192.168.1.25"},
            ).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
