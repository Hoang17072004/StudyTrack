import os
import unittest
from datetime import datetime
from unittest.mock import patch


_test_environment = {
    "FLASK_SECRET_KEY": "test-secret-key-that-is-at-least-32-characters",
    "DB_NAME": "test_database",
    "DB_USER": "test_user",
    "DB_PASSWORD": "test_password",
    "PUBLIC_BASE_URL": "http://localhost:5000",
}
_previous_environment = {
    key: os.environ.get(key) for key in _test_environment
}
for key, value in _test_environment.items():
    if not os.environ.get(key):
        os.environ[key] = value
try:
    import app as app_module
finally:
    for key, value in _previous_environment.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

from flask.sessions import SecureCookieSessionInterface


class FakeCursor:
    def __init__(self):
        self.one = None
        self.rows = []

    def execute(self, query, params=()):
        del params
        normalized = " ".join(query.split())
        self.one = None
        self.rows = []
        self.rowcount = 0
        if normalized.startswith("SELECT role FROM users"):
            self.one = {"role": FakeDatabase.role}
        elif normalized.startswith("SELECT * FROM attempts"):
            self.one = {
                "id": "attempt-1",
                "user_oid": "admin-1",
                "course_id": "sc-300",
                "mode": FakeDatabase.attempt_mode,
                "status": "in_progress",
                "deadline_at": None,
                "questions": [
                    {
                        "id": "q1",
                        "domain": "Identity",
                        "question": "Choose the correct option.",
                        "choices": ["Incorrect", "Correct"],
                        "correct": [1],
                        "explanation": "The second option is correct.",
                    }
                ],
                "answers": {},
            }
        elif "FROM organization_members AS member" in normalized:
            self.one = {
                "oid": "member-1",
                "display_name": "Sample Member",
                "email": "member@example.com",
                "role": "user",
                "created_at": datetime(2026, 1, 1),
            }
        elif normalized.startswith("SELECT c.id, c.title"):
            self.rows = [
                {
                    "id": "sc-300",
                    "title": "SC-300",
                    "completed_attempts": 1,
                    "active_attempts": 1,
                    "best_score": 800,
                    "last_activity_at": datetime(2026, 1, 2),
                }
            ]
        elif normalized.startswith("SELECT id, course_id, total_count, answers"):
            self.rows = [
                {
                    "id": "active-1",
                    "course_id": "sc-300",
                    "total_count": 4,
                    "answers": '{"0": [1]}',
                }
            ]
        elif normalized.startswith("SELECT a.id, a.mode, a.status"):
            self.rows = [
                {
                    "id": "active-1",
                    "mode": "mock",
                    "status": "in_progress",
                    "started_at": datetime(2026, 1, 2),
                    "ended_at": None,
                    "score": None,
                    "correct_count": None,
                    "total_count": 4,
                    "title": "SC-300",
                }
            ]
        elif normalized.startswith("DELETE FROM token_caches"):
            pass
        elif normalized.startswith("UPDATE attempts SET answers"):
            self.rowcount = 1
        else:
            raise AssertionError(f"Unexpected query: {normalized}")

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.rows

    def close(self):
        pass

    def close(self):
        pass


class FakeDatabase:
    role = "admin"
    attempt_mode = "full"

    def __enter__(self):
        self.cursor = FakeCursor()
        return self.cursor

    def __exit__(self, *_):
        return False


class AdminProfileTests(unittest.TestCase):
    def setUp(self):
        self.original_interface = app_module.app.session_interface
        self.original_config = {
            key: app_module.app.config.get(key)
            for key in ("TESTING", "TRUSTED_HOSTS", "SESSION_COOKIE_SECURE")
        }
        app_module.app.session_interface = SecureCookieSessionInterface()
        app_module.app.config.update(
            TESTING=True,
            TRUSTED_HOSTS=["localhost"],
            SESSION_COOKIE_SECURE=False,
        )
        FakeDatabase.role = "admin"
        FakeDatabase.attempt_mode = "full"

    def tearDown(self):
        app_module.app.session_interface = self.original_interface
        app_module.app.config.update(self.original_config)

    def create_client(self):
        client = app_module.app.test_client()
        with client.session_transaction() as state:
            state["user"] = {
                "oid": "admin-1",
                "tenant_id": "tenant-1",
                "role": "admin",
            }
            state["_csrf_token"] = "valid-token"
        return client

    def test_admin_can_view_profile_and_current_attempt_progress(self):
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.get("/admin/users/member-1")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Sample Member", response.data)
        self.assertIn(b"SC-300", response.data)
        self.assertIn(b"25%", response.data)

    def test_non_admin_cannot_view_profile(self):
        FakeDatabase.role = "user"
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.get("/admin/users/member-1")

        self.assertEqual(response.status_code, 403)

    def test_member_can_view_own_account(self):
        client = self.create_client()
        with client.session_transaction() as state:
            state["user"] = {
                "oid": "member-1",
                "tenant_id": "tenant-1",
                "role": "user",
            }
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.get("/account")

        self.assertEqual(response.status_code, 200)
        self.assertIn("TÀI KHOẢN CỦA TÔI".encode("utf-8"), response.data)
        self.assertIn(b"Sample Member", response.data)

    def test_full_practice_checks_one_answer_immediately(self):
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.post(
                "/attempts/attempt-1/check",
                json={"question_index": 0, "selected": [1]},
                headers={"X-CSRF-Token": "valid-token"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["is_correct"])
        self.assertEqual(response.json["correct_choices"], [1])
        self.assertIn("explanation", response.json)

    def test_practice_page_offers_per_question_check_without_embedded_answers(self):
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.get("/attempts/attempt-1")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="check-answer"', response.data)
        self.assertNotIn(b'"correct":[1]', response.data)

    def test_mock_page_hides_per_question_check_and_correct_answers(self):
        FakeDatabase.attempt_mode = "mock"
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.get("/attempts/attempt-1")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'id="check-answer"', response.data)
        self.assertNotIn(b'"correct":[1]', response.data)

    def test_mock_exam_does_not_expose_per_question_feedback(self):
        FakeDatabase.attempt_mode = "mock"
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.post(
                "/attempts/attempt-1/check",
                json={"question_index": 0, "selected": [1]},
                headers={"X-CSRF-Token": "valid-token"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("correct_choices", response.json)

    def test_stale_logout_csrf_token_redirects_for_retry(self):
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None):
            response = client.post("/logout", data={"csrf_token": "stale-token"})

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/dashboard"))
        with client.session_transaction() as state:
            self.assertIn("_flashes", state)

    def test_valid_logout_clears_cache_and_redirects_to_microsoft(self):
        client = self.create_client()
        with patch.object(app_module, "ensure_schema", lambda: None), patch.object(
            app_module, "Database", FakeDatabase
        ):
            response = client.post("/logout", data={"csrf_token": "valid-token"})

        self.assertEqual(response.status_code, 302)
        self.assertIn("oauth2/v2.0/logout", response.location)


if __name__ == "__main__":
    unittest.main()
