"""Quiz state machine, strict dictation, account-bound rubrics and resume checks."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from random import Random
from unittest.mock import patch
from uuid import uuid4
from pydantic import ValidationError
from study_alarm import (AlarmQuestion, AlarmAnswer, Subscription, advance_alarm, exact_match,
                         public_alarm, public_vapid, utcnow, validate_endpoint,
                         AlarmCreate, next_alarm_time, build_quiz)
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
        row=dict(alarm_id=uuid4(),occurrence_id=uuid4(),due_at=now+timedelta(seconds=1),questions=Q,cursor=0,
                 phase="choice",subscription=None,enabled=True,label="아침",hour=7,minute=0,timezone_name="Asia/Seoul",
                 weekdays=[0,1,2,3,4],subject="",question_count=2,last_notice=None,legacy=False)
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
            AlarmAnswer(alarm_id=uuid4(),occurrence_id=uuid4(),index=0,choice=1,transcription="test")
        for endpoint in ("http://fcm.googleapis.com/a","https://127.0.0.1/a",
                         "https://fcm.googleapis.com.evil.example/a","https://fcm.googleapis.com:9443/a",
                         "https://user@fcm.googleapis.com/a"):
            with self.assertRaises(ValueError):
                validate_endpoint(endpoint)
        self.assertEqual(validate_endpoint("https://web.push.apple.com/a"),"https://web.push.apple.com/a")
        with self.assertRaises(ValidationError):
            Subscription(endpoint="https://fcm.googleapis.com/a",keys={"auth":"x","p256dh":"x"})

    def test_wall_clock_repeat_and_one_shot(self):
        # Monday 06:00 KST: choose today's 07:00; after it choose tomorrow / next selected day.
        now=datetime(2027,1,3,21,tzinfo=timezone.utc)
        today=datetime(2027,1,3,22,tzinfo=timezone.utc)
        self.assertEqual(next_alarm_time(now,7,0,"Asia/Seoul",[]),today)
        self.assertEqual(next_alarm_time(today,7,0,"Asia/Seoul",[]),today+timedelta(days=1))
        self.assertEqual(next_alarm_time(today,7,0,"Asia/Seoul",[0,2]),today+timedelta(days=2))
        self.assertEqual(next_alarm_time(today,7,0,"Asia/Seoul",[0]),today+timedelta(days=7))
        self.assertEqual(AlarmCreate(hour=7,minute=0).question_count,1)
        for invalid in ({"hour":24},{"weekdays":[0,0]},{"weekdays":[True]},{"weekdays":[7]},
                        {"timezone_name":"bad-zone"},{"questions":Q}):
            with self.assertRaises(ValidationError):
                AlarmCreate(**({"hour":7,"minute":0}|invalid))

    def test_easy_automatic_choices(self):
        def card(i,answer,difficulty="easy",subject="특허법",**extra):
            return dict(question_id=str(i),question_text="용어 "+str(i)+"의 의미는 ____이다.",answer=answer,
                        subject=subject,difficulty=difficulty,question_type="cloze",evidence=answer,**extra)
        rows=[card(1,"자연법칙",last_verdict="correct"),card(2,"창작성"),card(3,"특허권자","medium"),
              card(4,"선출원주의","hard"),card(5,"가속도",subject="물리"),
              card(6,"자연 법칙"),card(7,"법률효과","easy",subject="민법")]
        quiz=build_quiz(rows,"특허법",1,Random(7))
        self.assertEqual(len(quiz),1)
        q=quiz[0]
        self.assertEqual(q["question_id"],"1")
        self.assertEqual(q["options"][q["answer_index"]],"자연법칙")
        self.assertEqual(len(q["options"]),4)
        self.assertNotIn("자연 법칙",q["options"])
        self.assertEqual(build_quiz([rows[0]],"",1),[])
        self.assertEqual(build_quiz(rows,"화학",1),[])
        self.assertNotIn("4",{q["question_id"] for q in build_quiz(rows,"특허법",10,Random(9))})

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
