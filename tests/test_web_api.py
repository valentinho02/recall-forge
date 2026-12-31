"""Mock boundary tests; does not perform network calls or DB writes."""
import unittest
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

import api
from accounts import Account
from review_scheduler import now_utc

QID = "q_demo"
VERSION = "a" * 64


class WebAPI(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app, base_url="http://127.0.0.1:8000",
                                 client=("127.0.0.1", 50000))
        self.row = dict(question_id=QID, subject="민법", question_text="기간은 ____이다.",
                        answer="6개월", difficulty="medium", review_status="draft",
                        question_scope="shared", learner_due_at=None, last_rating=None)
        self.conn = MagicMock()
        self.conn.execute.return_value.fetchone.return_value = None
        api.app.dependency_overrides[api.require_account] = lambda: Account("inho", "inho", True)
        self.addCleanup(api.app.dependency_overrides.clear)
        for name, value in {
            "settings": ("test", "study"),
            "active_corpus": "corpus",
            "fetch_question": self.row,
            "input_hash": VERSION,
            "preflight": None,
            "user_card": None,
            "check_question_access": None,
            "get_existing_event": None,
            "check_due": None,
            "read_cards": [self.row],
            "user_upstage_client": None,
            "read_api_key": "fake-account-key",
            "store_practice_result": None,
            "evaluate_answer": {"verdict": "correct"},
            "record_review": {"recorded": True, "verdict": "correct", "reference_answer": "6개월"},
        }.items():
            p = patch.object(api, name, return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        p = patch.object(api, "db_connect", side_effect=lambda: nullcontext(self.conn))
        p.start()
        self.addCleanup(p.stop)
        self.user_upstage_client.return_value = nullcontext(MagicMock())

    def body(self, **extra):
        return {"question_id": QID, "question_version": VERSION, "attempt_id": str(uuid4()),
                "answer": "여섯 달", "self_rating": "hard", **extra}

    def test_frontend_served(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("RecallForge", r.text)

    def test_dashboard_uses_existing_statistics(self):
        summary = {"available_questions": 1, "new": 1, "due_reviews": 0}
        self.conn.execute.return_value.fetchall.return_value = []
        with patch.object(api, "stats_for", return_value=summary), \
             patch.object(api, "weak_questions", return_value=[]), \
             patch.object(api, "history", return_value=[]):
            r = self.client.get("/api/dashboard")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["stats"], {**summary, "accuracy_reset_at_kst": None})
        self.assertEqual(len(r.json()["activity"]), 7)
        self.assertEqual(r.json()["user"], "inho")

    def test_accuracy_reset_requires_confirmation_and_uses_owner(self):
        with patch.object(api,"reset_accuracy",return_value=now_utc()) as reset:
            for bad in ({"confirmed":False},{"confirmed":True,"user_id":"other"},{"confirmed":"true"}):
                self.assertEqual(self.client.post("/api/stats/reset-accuracy",json=bad).status_code,422)
            reset.assert_not_called()
            r=self.client.post("/api/stats/reset-accuracy",json={"confirmed":True})
            self.assertEqual(r.status_code,200,r.text)
            self.assertTrue(r.json()["reset"])
            reset.assert_called_once_with(self.conn,"study","corpus","inho","test")
            self.user_upstage_client.assert_not_called()
            api.grading_lock.acquire()
            try:
                self.assertEqual(self.client.post("/api/stats/reset-accuracy",json={"confirmed":True}).status_code,409)
            finally:
                api.grading_lock.release()

    def test_queue_answer_hidden(self):
        r = self.client.get("/api/queue")
        self.assertEqual(r.status_code, 200)
        q = r.json()["questions"][0]
        self.assertNotIn("answer", q)
        self.assertNotIn("evidence", q)
        self.assertEqual(q["question_version"], VERSION)

    def test_future_card_not_due(self):
        self.row["learner_due_at"] = now_utc() + timedelta(days=1)
        self.assertEqual(self.client.get("/api/queue").json()["questions"], [])

    def test_correct_goes_through_semantic_evaluator_and_scheduler(self):
        r = self.client.post("/api/reviews", json=self.body())
        self.assertEqual(r.status_code, 200, r.text)
        self.user_upstage_client.assert_called_once_with("fake-account-key")
        self.evaluate_answer.assert_called_once()
        self.assertEqual(self.evaluate_answer.call_args.args[3], "여섯 달")
        self.assertTrue(self.evaluate_answer.call_args.kwargs["allow_draft"])
        self.record_review.assert_called_once()
        self.assertEqual(self.record_review.call_args.args[2:4], ("inho", "test"))
        self.assertEqual(self.record_review.call_args.args[5], "hard")

    def test_no_client_grade_or_user(self):
        for data in (self.body(verdict="correct"), self.body(user_id="other")):
            r = self.client.post("/api/reviews", json=data)
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("여섯 달", r.text)
        self.evaluate_answer.assert_not_called()

    def test_stale_version_no_charge(self):
        r = self.client.post("/api/reviews", json=self.body(question_version="b"*64))
        self.assertEqual(r.status_code, 409)
        self.evaluate_answer.assert_not_called()

    def test_existing_attempt_replayed(self):
        self.get_existing_event.return_value = {"recorded": True, "verdict": "correct"}
        r = self.client.post("/api/reviews", json=self.body())
        self.assertTrue(r.json()["idempotent_replay"])
        self.evaluate_answer.assert_not_called()
        self.record_review.assert_not_called()

    def test_uncertain_not_recorded(self):
        self.evaluate_answer.return_value = dict(verdict="uncertain", reason="검토", feedback="검토",
                                                 reference_answer="6개월")
        r = self.client.post("/api/reviews", json=self.body())
        self.assertFalse(r.json()["recorded"])
        self.record_review.assert_not_called()

    def test_cross_site_rejected(self):
        r = self.client.post("/api/reviews", json=self.body(),
                             headers={"Origin": "https://other.example"})
        self.assertEqual(r.status_code, 403)
        self.evaluate_answer.assert_not_called()

    def test_not_due_no_charge(self):
        self.check_due.side_effect = ValueError("not due")
        r = self.client.post("/api/reviews", json=self.body())
        self.assertEqual(r.status_code, 409)
        self.evaluate_answer.assert_not_called()

    def test_missing_key_never_uses_global_key(self):
        self.read_api_key.return_value = None
        r = self.client.post("/api/reviews", json=self.body())
        self.assertEqual(r.status_code, 409)
        self.user_upstage_client.assert_not_called()
        self.record_review.assert_not_called()

    def test_provider_auth_error_is_not_user_login_failure_or_grade(self):
        class AuthenticationError(Exception):
            status_code=401
        self.evaluate_answer.side_effect=AuthenticationError("secret provider body")
        r=self.client.post("/api/reviews",json=self.body())
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.headers["X-RecallForge-Error"],"upstage_auth")
        self.assertIn("Upstage",r.json()["detail"])
        self.assertNotIn("secret",r.text)
        self.record_review.assert_not_called()
        self.store_practice_result.assert_not_called()
        self.assertTrue(api.grading_lock.acquire(blocking=False))
        api.grading_lock.release()

    def test_upstream_rate_limit_error_is_distinct_and_does_not_record(self):
        class RateLimitError(Exception):
            status_code=429
        self.evaluate_answer.side_effect=RateLimitError("fixture")
        r=self.client.post("/api/reviews",json=self.body())
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.headers["X-RecallForge-Error"],"upstage_quota")
        self.record_review.assert_not_called()

    def test_upstream_timeout_is_distinct_and_does_not_record(self):
        class APITimeoutError(Exception):
            pass
        self.evaluate_answer.side_effect=APITimeoutError("fixture")
        r=self.client.post("/api/reviews",json=self.body())
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.headers["X-RecallForge-Error"],"upstage_connection")
        self.record_review.assert_not_called()

    def test_topic_filter_and_metadata(self):
        self.row["heading"] = "소멸시효"
        other = {**self.row, "question_id": "q_other", "heading": "계약"}
        self.read_cards.return_value = [self.row, other]
        topics = self.client.get("/api/topics").json()["topics"]
        self.assertEqual(len(topics), 2)
        self.assertNotIn("answer", topics[0])
        self.assertNotIn("question_text", topics[0])
        topic = next(t for t in topics if t["name"] == "계약")
        r = self.client.get("/api/queue", params={"topic": topic["id"], "subject": "민법"})
        self.assertEqual([q["question_id"] for q in r.json()["questions"]], ["q_other"])

    def test_subject_catalog_retains_unplayable_source_subjects(self):
        self.row["heading"] = "민법총칙"
        self.conn.execute.return_value.fetchall.side_effect = [
            [{"subject":"민법","chunks":34,"eligible_chunks":34,"review_chunks":0},
             {"subject":"화학","chunks":81,"eligible_chunks":1,"review_chunks":80},
             {"subject":"디자인보호법","chunks":24,"eligible_chunks":0,"review_chunks":24}],
            [{"subject":"민법","generated":1,"shared_drafts":1,"personal_drafts":0},
             {"subject":"화학","generated":2,"shared_drafts":2,"personal_drafts":0}],
        ]
        r=self.client.get("/api/topics")
        self.assertEqual(r.status_code,200,r.text)
        data=r.json()
        by={x["subject"]:x for x in data["subjects"]}
        self.assertEqual(set(by),{"민법","화학","디자인보호법"})
        self.assertEqual(by["민법"]["total"],1)
        self.assertEqual(by["화학"]["total"],0)
        self.assertEqual(by["화학"]["shared_drafts"],2)
        self.assertEqual(by["디자인보호법"]["eligible_chunks"],0)
        self.assertEqual([t["subject"] for t in data["topics"]],["민법"])
        self.assertNotIn("answer",str(data))

    def test_catalog_does_not_count_future_as_due(self):
        self.row["learner_due_at"]=now_utc()+timedelta(days=1)
        r=self.client.get("/api/topics")
        self.assertEqual(r.status_code,200,r.text)
        subject=r.json()["subjects"][0]
        self.assertEqual((subject["total"],subject["due"],subject["new"],subject["future"]),(1,0,0,1))

    def test_practice_can_include_future_cards(self):
        self.row["learner_due_at"] = now_utc() + timedelta(days=2)
        r = self.client.get("/api/queue?practice=true")
        self.assertEqual(len(r.json()["questions"]), 1)

    def test_practice_does_not_update_schedule(self):
        self.evaluate_answer.return_value = {"verdict":"correct","reason":"ok",
            "feedback":"good","reference_answer":"6개월"}
        r = self.client.post("/api/reviews", json=self.body(practice=True))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["practice"])
        self.assertFalse(r.json()["recorded"])
        self.record_review.assert_not_called()
        self.check_due.assert_not_called()
        self.store_practice_result.assert_called_once()

    def test_private_routes_require_login(self):
        api.app.dependency_overrides.clear()
        for url in ("/api/dashboard","/api/topics","/api/queue","/api/auth/me"):
            self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.post("/api/reviews", json=self.body()).status_code, 401)
        self.user_upstage_client.assert_not_called()

    def test_set_and_remove_key_returns_only_status(self):
        with patch.object(api,"save_api_key") as save, patch.object(api,"delete_api_key") as delete:
            secret = "fake-upstage-key-123456"
            r = self.client.put("/api/account/api-key",json={"api_key":secret})
            self.assertEqual(r.json(), {"api_key_saved":True})
            self.assertNotIn(secret,r.text)
            self.assertEqual(save.call_args.args[1].user_id,"inho")
            self.assertEqual(save.call_args.args[2],secret)
            self.assertEqual(self.client.delete("/api/account/api-key").json(),{"api_key_saved":False})
            delete.assert_called_once()

    def test_login_sets_http_only_cookie_and_never_returns_key(self):
        with patch.object(api, "authenticate", return_value=Account("inho","inho",True)), \
             patch.object(api, "create_session", return_value="a"*43):
            r = self.client.post("/api/auth/login",json={"username":"inho","password":"example-test-secret"})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json(),{"username":"inho","api_key_saved":True,"study_session_supported":True})
        self.assertIn("HttpOnly",r.headers["set-cookie"])
        self.assertIn("SameSite=strict",r.headers["set-cookie"])
        self.assertNotIn("example-test-secret",r.text)

    def test_practice_cache_cannot_be_read_by_other_account(self):
        self.conn.execute.return_value.fetchone.return_value = {
            "user_id":"other", "collection":"study","mode":"test","question_id":QID,
            "question_version":VERSION,"answer_hash":"z","result":{"reference_answer":"private"}}
        r=self.client.post("/api/reviews",json=self.body(practice=True))
        self.assertEqual(r.status_code,409)
        self.assertNotIn("private",r.text)
        self.evaluate_answer.assert_not_called()

    def test_provider_failure_no_record(self):
        self.evaluate_answer.side_effect = RuntimeError("simulated provider error")
        r = self.client.post("/api/reviews", json=self.body())
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("simulated", r.text)
        self.record_review.assert_not_called()


if __name__ == "__main__":
    unittest.main()
