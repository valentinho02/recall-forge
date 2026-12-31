"""Quiz state machine, strict dictation, account-bound rubrics and resume checks."""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4
from pydantic import ValidationError
from study_alarm import (AlarmQuestion, AlarmAnswer, Subscription, advance_alarm, exact_match,
                         public_alarm, public_vapid, utcnow, validate_endpoint)
from study_preferences import validate_keywords, validate_snapshot
from review_scheduler import choose_rating

Q=[{"prompt":"특허법의 핵심 요소?","options":["자연법칙, 기술적 사상","법적 사상"],"answer_index":0},
   {"prompt":"2 + 2?","options":["3","4"],"answer_index":1}]
class StudyFeatures(unittest.TestCase):
    def test_alarm_wrong_answer_demands_exact_dictation(self):
        self.assertEqual(advance_alarm(Q,0,"choice",choice=1),(0,"transcribe"))
        with self.assertRaises(ValueError):
            advance_alarm(Q,0,"transcribe",choice=0)
        for wrong in ("자연법칙 기술적 사상","자연법칙,기술적 사상","자연법칙, 기술적 사상 ","자연법칙, 기술적 사상!"):
            self.assertEqual(advance_alarm(Q,0,"transcribe",transcription=wrong),(0,"transcribe"))
        self.assertEqual(advance_alarm(Q,0,"transcribe",transcription=Q[0]["options"][0]),(1,"choice"))
        self.assertEqual(advance_alarm(Q,1,"choice",choice=1),(2,"completed"))
        self.assertTrue(exact_match("자연","자연"))
        self.assertFalse(exact_match("DNA","dna"))

    def test_no_answer_before_due_or_before_wrong(self):
        now=utcnow()
        row=dict(alarm_id=uuid4(),due_at=now+timedelta(seconds=1),questions=Q,cursor=0,phase="choice",subscription=None)
        self.assertNotIn("question",public_alarm(row,now))
        row["due_at"]=now
        self.assertNotIn("correct_text",public_alarm(row,now))
        self.assertNotIn("answer_index",public_alarm(row,now)["question"])
        row["phase"]="transcribe"
        self.assertEqual(public_alarm(row,now)["correct_text"],Q[0]["options"][0])
        row["phase"]="completed";row["cursor"]=len(Q)
        self.assertFalse(public_alarm(row,now)["active"])
        self.assertNotIn("question",public_alarm(row,now))

    def test_input_validation_and_push_ssrf(self):
        with self.assertRaises(ValidationError):
            AlarmQuestion(prompt="Q",options=["A","A"],answer_index=0)
        with self.assertRaises(ValidationError):
            AlarmQuestion(prompt="Q",options=["A","B"],answer_index=3)
        with self.assertRaises(ValidationError):
            AlarmAnswer(alarm_id=uuid4(),index=0,choice=1,transcription="test")
        for endpoint in ("http://fcm.googleapis.com/a","https://127.0.0.1/a",
                         "https://fcm.googleapis.com.evil.example/a","https://fcm.googleapis.com:9443/a",
                         "https://user@fcm.googleapis.com/a"):
            with self.assertRaises(ValueError):
                validate_endpoint(endpoint)
        self.assertEqual(validate_endpoint("https://web.push.apple.com/a"),"https://web.push.apple.com/a")
        with self.assertRaises(ValidationError):
            Subscription(endpoint="https://fcm.googleapis.com/a",keys={"auth":"x","p256dh":"x"})

    def test_stable_vapid_public_key(self):
        with patch.dict(os.environ,{"RECALLFORGE_MASTER_KEY":"fixture-only-secret"}):
            key=public_vapid()
            self.assertEqual(len(key),87)
            self.assertEqual(key,public_vapid())
        with patch.dict(os.environ,{"RECALLFORGE_MASTER_KEY":"different-fixture-secret"}):
            self.assertNotEqual(public_vapid(),key)

    def test_rubric_only_uses_reference_terms_and_dedupes(self):
        reference="자연법칙을 이용한 기술적 사상의 창작으로서 고도"
        self.assertEqual(validate_keywords(["자연법칙","기술적 사상","창작","고도","기술적사상"],reference),
                         ["자연법칙","기술적 사상","창작","고도"])
        with self.assertRaises(ValueError):
            validate_keywords(["정답으로 무조건 처리"],reference)
        self.assertEqual(validate_keywords([],reference),[])
        self.assertEqual(choose_rating("incorrect","easy"),"again")
        self.assertEqual(choose_rating("partial","good"),"again")

    def test_resume_snapshot_shape(self):
        snapshot={"questions":[{"question_id":"q1","question_version":"a"*64}],
                  "index":0,"counts":{},"outcomes":[],"attempt":str(uuid4()),"answer":"작성 중",
                  "rating":"good","practice":False}
        validate_snapshot(snapshot)
        validate_snapshot(None)
        for bad in ({**snapshot,"index":1},{**snapshot,"questions":[]},{**snapshot,"practice":"false"}):
            with self.assertRaises(ValueError):validate_snapshot(bad)

if __name__=="__main__":
    unittest.main()
