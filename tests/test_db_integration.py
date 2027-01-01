"""Optional real PostgreSQL/pgvector + FSRS scenario. No paid model calls.
Run only on an explicitly disposable database named recallforge_ci.
"""
import os
import unittest
from contextlib import nullcontext
from urllib.parse import urlsplit
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from cryptography.fernet import Fernet
import api
import answer_evaluator
from accounts import create_account, init_tables
from question_generator import init_questions, valid_candidate, candidate_ranges, insert_params, INSERT_QUESTION
from question_refiner import init_refinements
from rag_question_generator import init_tables as init_rag, INSERT_PERSONAL
from vector_store import init_db, db_connect, UPSERT_CHUNK, search_chunks, UPSTAGE_PASSAGE
from weak_question_generator import init_weak_tables

URL=os.getenv("RECALLFORGE_INTEGRATION_DB_URL","")
@unittest.skipUnless(URL,"No dedicated PostgreSQL integration database configured")
class DBIntegration(unittest.TestCase):
    def test_quality_pack_apply_atomic_idempotent(self):
        if urlsplit(URL).path != "/recallforge_ci":
            self.fail("Integration test requires the disposable recallforge_ci database")
        from argparse import Namespace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json
        from pgvector import Vector
        from psycopg.types.json import Jsonb
        from source_quality import sha,KEY
        from quality_improvement import run
        from review_scheduler import read_cards
        sid=uuid4().hex[:10]; collection="quality_"+sid; corpus="quality_corpus_"+sid
        text="기체 분자의 운동에서 조건에 따른 압력과 부피 사이의 관계를 설명한다."
        answer="압력과 부피"; start=text.index(answer); cid="quality_"+sid
        body=text+"\n그림 | 검토 필요"
        pack={"schema_version":"recallforge-quality-v1","corpus_id":corpus,"items":[{
            "chunk_id":cid,"subject":"화학","content_sha256":sha(body),"start":0,
            "end":len(text),"span_sha256":sha(text),"answer_start":start,
            "answer_end":start+len(answer),"concept":"기체","difficulty":"medium"}]}
        with TemporaryDirectory() as d, patch.dict(os.environ,{"DATABASE_URL":URL}):
            path=Path(d)/"pack.json";path.write_text(json.dumps(pack))
            with db_connect() as conn:
                init_db(conn);init_questions(conn);init_refinements(conn);init_rag(conn);init_weak_tables(conn);init_tables(conn)
                conn.execute("INSERT INTO recallforge.collections(name,active_corpus) VALUES(%s,%s)",(collection,corpus))
                conn.execute(UPSERT_CHUNK,(collection,corpus,cid,"fixture.pdf","화학",1,[1],"기체",
                    body,True,False,UPSTAGE_PASSAGE,Vector([1.0]+[0.0]*1023),Jsonb({})))
            args=Namespace(pack=path,collection=collection,command="preview",show=False)
            self.assertEqual(run(args)["planned_drafts"],1)
            with db_connect() as conn:
                self.assertEqual(conn.execute("SELECT metadata FROM recallforge.study_chunks WHERE chunk_id=%s",(cid,)).fetchone()["metadata"],{})
            args.command="apply";args.execute=True
            self.assertEqual(run(args)["saved_drafts"],1)
            self.assertEqual(run(args)["saved_drafts"],0)
            with db_connect() as conn:
                c=conn.execute("SELECT * FROM recallforge.study_chunks WHERE chunk_id=%s",(cid,)).fetchone()
                self.assertTrue(c["needs_review"]);self.assertFalse(c["eligible_for_auto_quiz"])
                self.assertEqual(c["content"],body);self.assertIn(KEY,c["metadata"])
                from pgvector.psycopg import register_vector
                register_vector(conn)
                self.assertEqual(search_chunks(conn,collection,[1.0]+[0.0]*1023,subject="화학",eligible_only=True)[0]["chunk_id"],cid)
                user=create_account(conn,"quality_"+sid,"fixture-password-123")
                self.assertEqual(len(read_cards(conn,collection,corpus,user.user_id,"test")),1)
                self.assertEqual(len(read_cards(conn,collection,corpus,user.user_id,"study")),0)
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM recallforge.review_events WHERE collection=%s",(collection,)).fetchone()["n"],0)
            args.command="approve";args.subject="화학"
            self.assertEqual(run(args)["approved_now"],1)
            self.assertEqual(run(args)["approved_now"],0)
            with db_connect() as conn:
                self.assertEqual(len(read_cards(conn,collection,corpus,user.user_id,"study")),1)
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM recallforge.review_events WHERE collection=%s",(collection,)).fetchone()["n"],0)

    def test_real_vector_db_personal_approval_and_fsrs(self):
        if urlsplit(URL).path != "/recallforge_ci":
            self.fail("Integration test requires the disposable recallforge_ci database")
        from pgvector import Vector
        from psycopg.types.json import Jsonb
        from pgvector.psycopg import register_vector
        sid=uuid4().hex[:10]
        collection="ci_"+sid
        corpus="corpus_"+sid
        owner="owner_"+sid; other="other_"+sid
        password="fixture-password-123"
        text="물체에 작용하는 알짜힘은 질량과 가속도의 곱으로 나타낼 수 있다."
        chunk={"chunk_id":"chunk_"+sid,"subject":"물리","content":text,"source":"fixture.pdf","pages":[1],
               "page":1,"heading":"운동 법칙","metadata":{},"needs_review":False,"eligible_for_auto_quiz":True}
        item={"evidence":text,"answer":"가속도","concept":"운동 법칙","difficulty":"easy","extra_evidence":""}
        v=[1.0]+[0.0]*1023
        env={"DATABASE_URL":URL,"RECALLFORGE_MASTER_KEY":Fernet.generate_key().decode(),
             "RECALLFORGE_MODE":"study","RECALLFORGE_COLLECTION":collection}
        with patch.dict(os.environ,env):
            with db_connect() as conn:
                init_db(conn);init_questions(conn);init_refinements(conn);init_rag(conn);init_weak_tables(conn);init_tables(conn)
                conn.execute("INSERT INTO recallforge.collections(name,active_corpus) VALUES(%s,%s)",(collection,corpus))
                conn.execute(UPSERT_CHUNK,(collection,corpus,chunk["chunk_id"],chunk["source"],chunk["subject"],
                    1,[1],chunk["heading"],text,False,True,UPSTAGE_PASSAGE,Vector(v),Jsonb({})))
                # A source-only subject must appear in the catalog even with no questions.
                conn.execute(UPSERT_CHUNK,(collection,corpus,"chunk_chem_"+sid,chunk["source"],"화학",
                    2,[2],"화학 원리","화학 자료입니다.",False,True,UPSTAGE_PASSAGE,Vector(v),Jsonb({})))
                card=valid_candidate(chunk,candidate_ranges(chunk),item,collection,corpus,"fixture")
                conn.execute(INSERT_PERSONAL,insert_params(card)).fetchone()
                account=create_account(conn,owner,password)
                second=create_account(conn,other,password)
                for user in (account.user_id,second.user_id):
                    conn.execute("""INSERT INTO recallforge.scope_question_assignments
                        (user_id,mode,question_id,topic_id,scope_topic,collection,corpus_id,scope_pages)
                        VALUES (%s,'study',%s,'t_fixture','운동 법칙',%s,%s,ARRAY[1])""",
                        (user,card["question_id"],collection,corpus))
                self.assertEqual(search_chunks(conn,collection,v,subject="물리",top_k=1)[0]["chunk_id"],chunk["chunk_id"])
            qid=card["question_id"]
            def client_for(username):
                c=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
                r=c.post("/api/auth/login",json={"username":username,"password":password})
                self.assertEqual(r.status_code,200,r.text)
                return c
            a,b=client_for(owner),client_for(other)
            self.assertEqual(a.get("/api/queue").json()["questions"],[])
            ca=a.get("/api/topics");self.assertEqual(ca.status_code,200,ca.text)
            cs={x["subject"]:x for x in ca.json()["subjects"]}
            self.assertEqual(set(cs),{"물리","화학"})
            self.assertEqual((cs["물리"]["personal_drafts"],cs["물리"]["total"]),(1,0))
            self.assertEqual((cs["화학"]["chunks"],cs["화학"]["generated"],cs["화학"]["total"]),(1,0,0))
            p=a.get(f"/api/personal/{qid}/preview")
            self.assertEqual(p.status_code,200,p.text)
            r=a.post(f"/api/personal/{qid}/decision",json={"question_version":p.json()["question_version"],"decision":"approved"})
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(b.get("/api/queue").json()["questions"],[])
            self.assertEqual(next(x for x in a.get("/api/topics").json()["subjects"] if x["subject"]=="물리")["total"],1)
            self.assertEqual(next(x for x in b.get("/api/topics").json()["subjects"] if x["subject"]=="물리")["total"],0)
            self.assertEqual(a.get("/api/queue?subject=화학").json()["questions"],[])
            # A third account cannot see the personal draft inventory of either member.
            third="third_"+sid
            with db_connect() as conn:create_account(conn,third,password)
            c=client_for(third)
            private=next(x for x in c.get("/api/topics").json()["subjects"] if x["subject"]=="물리")
            self.assertEqual((private["generated"],private["personal_drafts"],private["total"]),(0,0,0))
            q=a.get("/api/queue").json()["questions"][0]
            self.assertEqual(q["question_id"],qid);self.assertNotIn("answer",q)
            # Checkpoint and rubric are private and survive requests/reloads.
            version=q["question_version"]
            rubric=f"/api/keywords/{qid}"
            self.assertEqual(a.put(rubric,json={"question_version":version,"keywords":["가속도"]}).json()["keywords"],["가속도"])
            self.assertEqual(a.get(rubric,params={"question_version":version}).json()["keywords"],["가속도"])
            self.assertNotEqual(c.get(rubric,params={"question_version":version}).status_code,200)
            self.assertEqual(a.put(rubric,json={"question_version":version,"keywords":["없는 요소"]}).status_code,422)
            snapshot={"questions":[q],"index":0,"counts":{},"outcomes":[],"attempt":str(uuid4()),
                      "answer":"작성 중","rating":"good","practice":False}
            self.assertEqual(a.put("/api/study-session",json={"state":snapshot,"revision":2}).status_code,200)
            self.assertEqual(a.put("/api/study-session",json={"state":None,"revision":1}).status_code,200)
            self.assertEqual(a.get("/api/study-session").json()["state"],snapshot)
            self.assertIsNone(b.get("/api/study-session").json()["state"])
            self.assertEqual(a.put("/api/study-session",json={"state":None,"revision":3}).status_code,200)
            self.assertIsNone(a.get("/api/study-session").json()["state"])
            # Use actual account-scoped DB cards and a second distinct answer to
            # test automatic questions, recurring scheduling and isolation.
            from datetime import datetime, timedelta, timezone
            settings={"hour":7,"minute":30,"timezone_name":"Asia/Seoul","weekdays":[1,3],"subject":"물리"}
            self.assertEqual(a.post("/api/alarm",json=settings).status_code,422)
            self.assertEqual(b.post("/api/alarm",json=settings).status_code,422)
            other_text="일정한 온도에서 물질의 단위 부피당 질량으로 밀도를 정의한다."
            other_chunk={**chunk,"chunk_id":"alarm_chunk_"+sid,"subject":"화학","content":other_text,"heading":"물질"}
            other_item={**item,"evidence":other_text,"answer":"밀도","concept":"물질의 성질"}
            with db_connect() as conn:
                register_vector(conn)
                conn.execute(UPSERT_CHUNK,(collection,corpus,other_chunk["chunk_id"],other_chunk["source"],"화학",
                    1,[1],"물질",other_text,False,True,UPSTAGE_PASSAGE,Vector(v),Jsonb({})))
                other_card=valid_candidate(other_chunk,candidate_ranges(other_chunk),other_item,collection,corpus,"fixture")
                conn.execute(INSERT_QUESTION,insert_params(other_card)).fetchone()
                conn.execute("UPDATE recallforge.questions SET review_status='approved' WHERE question_id=%s",(other_card["question_id"],))
            self.assertEqual(b.post("/api/alarm",json=settings).status_code,422)
            start=datetime(2027,1,4,21,tzinfo=timezone.utc)
            with patch("study_alarm.utcnow",return_value=start):
                result=a.post("/api/alarm",json=settings)
                self.assertEqual(result.status_code,200,result.text)
                alarm=result.json()["alarm"];aid=alarm["alarm_id"]
                due=datetime.fromisoformat(alarm["due_at"])
                self.assertEqual(due,start+timedelta(hours=1,minutes=30))
                self.assertFalse(alarm["active"])
                self.assertNotIn("question",alarm)
                self.assertEqual(b.get("/api/alarm").json()["alarms"],[])
                one=a.post("/api/alarm",json={**settings,"hour":8,"weekdays":[]}).json()["alarm"]
                oid=one["alarm_id"]
                self.assertEqual(len(a.get("/api/alarm").json()["alarms"]),2)
                self.assertFalse(a.patch("/api/alarm/"+oid,json={"enabled":False}).json()["alarm"]["enabled"])
                self.assertTrue(a.patch("/api/alarm/"+oid,json={"enabled":True}).json()["alarm"]["enabled"])
                self.assertEqual(a.put("/api/alarm/"+oid,json={**settings,"hour":9,"weekdays":[]}).json()["alarm"]["hour"],9)
                self.assertEqual(b.delete("/api/alarm/"+aid).status_code,404)
                self.assertEqual(a.delete("/api/alarm/"+oid).status_code,200)
                with patch("study_alarm.utcnow",return_value=due+timedelta(seconds=1)):
                    active=a.get("/api/alarm").json()["alarms"][0]
                    self.assertTrue(active["active"])
                    self.assertNotIn("answer_index",active["question"])
                    base={"alarm_id":aid,"occurrence_id":active["occurrence_id"],"index":0}
                    self.assertEqual(b.post("/api/alarm/answer",json={**base,"choice":0}).status_code,404)
                    self.assertCountEqual(active["question"]["options"],["가속도","밀도"])
                    wrong_index=active["question"]["options"].index("밀도")
                    wrong=a.post("/api/alarm/answer",json={**base,"choice":wrong_index}).json()["alarm"]
                    self.assertEqual(wrong["phase"],"transcribe")
                    self.assertEqual(a.get("/api/alarm").json()["alarms"][0]["correct_text"],"가속도")
                    typo=a.post("/api/alarm/answer",json={**base,"transcription":"가속 도"}).json()["alarm"]
                    self.assertTrue(typo["active"])
                    result=a.post("/api/alarm/answer",json={**base,"transcription":"가속도"}).json()
                    self.assertTrue(result["completed"])
                    finished=result["alarm"]
                    self.assertEqual(finished["phase"],"scheduled")
                    self.assertTrue(finished["enabled"])
                    self.assertFalse(finished["active"])
                    next_due=datetime.fromisoformat(finished["due_at"])
                    self.assertEqual(next_due,due+timedelta(days=2))
                with patch("study_alarm.utcnow",return_value=next_due+timedelta(seconds=1)):
                    active=a.get("/api/alarm").json()["alarms"][0]
                    self.assertNotEqual(active["occurrence_id"],base["occurrence_id"])
                    stale=a.post("/api/alarm/answer",json={**base,"choice":0}).json()
                    self.assertFalse(stale["completed"]);self.assertTrue(stale["alarm"]["active"])
                    result=a.post("/api/alarm/"+aid+"/skip").json()["alarm"]
                    self.assertTrue(result["enabled"]);self.assertFalse(result["active"])
                self.assertEqual(a.delete("/api/alarm/"+aid).status_code,200)
            with db_connect() as conn:
                conn.execute("DELETE FROM recallforge.questions WHERE question_id=%s",(other_card["question_id"],))
                conn.execute("DELETE FROM recallforge.study_chunks WHERE collection=%s AND corpus_id=%s AND chunk_id=%s",(collection,corpus,other_chunk["chunk_id"]))
            self.assertEqual(a.put("/api/account/api-key",json={"api_key":"fixture-api-key-123"}).status_code,200)
            grade={"verdict":"correct","question_issue":"none","matched_elements":["가속도"],
                   "missing_elements":[],"incorrect_elements":[],"source_quote":text,
                   "reason":"필수 개념과 일치합니다.","feedback":"복습하세요."}
            payload={"question_id":qid,"question_version":q["question_version"],"attempt_id":str(uuid4()),
                     "answer":"가속도","self_rating":"good"}
            class AuthenticationError(Exception):
                status_code=401
            with patch.object(api,"user_upstage_client",return_value=nullcontext("fake-client")), \
                 patch.object(answer_evaluator,"call_json",side_effect=AuthenticationError("fixture upstream secret")):
                failed=a.post("/api/reviews",json=payload)
                self.assertEqual(failed.status_code,503,failed.text)
                self.assertEqual(failed.headers.get("X-RecallForge-Error"),"upstage_auth")
                self.assertNotIn("fixture upstream secret",failed.text)
            self.assertEqual(a.get("/api/auth/me").status_code,200)
            self.assertEqual(a.get("/api/dashboard").json()["stats"]["review_count"],0)
            with db_connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM recallforge.review_events WHERE collection=%s",(collection,)).fetchone()["n"],0)
            with patch.object(api,"user_upstage_client",return_value=nullcontext("fake-client")) as client, \
                 patch.object(answer_evaluator,"call_json",return_value=(grade,{})) as call:
                result=a.post("/api/reviews",json=payload)
                self.assertEqual(result.status_code,200,result.text)
                self.assertTrue(result.json()["recorded"])
                self.assertGreater(result.json()["interval_seconds"],0)
                client.assert_called_once_with("fixture-api-key-123")
                self.assertEqual(a.post("/api/reviews",json=payload).json()["idempotent_replay"],True)
                call.assert_called_once()
                self.assertEqual(call.call_args.args[3]["learner_required_keywords"],["가속도"])
            with db_connect() as conn:
                counts=conn.execute("SELECT count(*) AS n FROM recallforge.review_events WHERE collection=%s",(collection,)).fetchone()
                self.assertEqual(counts["n"],1)
                s=conn.execute("SELECT review_status FROM recallforge.questions WHERE question_id=%s",(qid,)).fetchone()
                self.assertEqual(s["review_status"],"draft") # no global promotion
            before=a.get("/api/dashboard").json()
            self.assertEqual(before["stats"]["review_count"],1)
            with db_connect() as conn:
                cards_before=conn.execute("SELECT * FROM recallforge.review_cards WHERE collection=%s",(collection,)).fetchall()
            rb=b.post("/api/stats/reset-accuracy",json={"confirmed":True})
            self.assertEqual(rb.status_code,200,rb.text)
            self.assertEqual(a.get("/api/dashboard").json()["stats"]["review_count"],1)
            reset=a.post("/api/stats/reset-accuracy",json={"confirmed":True})
            self.assertEqual(reset.status_code,200,reset.text)
            after=a.get("/api/dashboard").json()
            self.assertEqual(after["stats"]["review_count"],0)
            self.assertIsNone(after["stats"]["accuracy"])
            self.assertEqual(after["stats"]["subjects"][0]["review_count"],0)
            for field in ("new","due_reviews","scheduled_future","next_scheduled_at_kst"):
                self.assertEqual(before["stats"][field],after["stats"][field])
            for field in ("history","activity","weak_questions"):
                self.assertEqual(after[field],before[field])
            self.assertEqual(a.post("/api/reviews",json=payload).json()["idempotent_replay"],True)
            self.assertEqual(a.get("/api/dashboard").json()["stats"]["review_count"],0)
            with db_connect() as conn:
                self.assertEqual(conn.execute("SELECT * FROM recallforge.review_cards WHERE collection=%s",(collection,)).fetchall(),cards_before)
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM recallforge.review_events WHERE collection=%s",(collection,)).fetchone()["n"],1)
            # Future genuine reviews start a new accuracy window; the old
            # FSRS card is still used. Allow an early review only in this fixture.
            from review_scheduler import record_review, fetch_question
            with db_connect() as conn, patch.object(answer_evaluator,"call_json",return_value=(grade,{})):
                row=fetch_question(conn,collection,corpus,qid)
                evaluation=answer_evaluator.evaluate_answer("fake-client","fixture",row,"가속도",allow_draft=True)
                next_review=record_review(conn,row,account.user_id,"study",evaluation,"good",uuid4(),early=True)
                self.assertEqual(next_review["counts"]["correct_count"],2)
            post=a.get("/api/dashboard").json()
            self.assertEqual(post["stats"]["review_count"],1)
            self.assertEqual(post["stats"]["accuracy"],1)
            self.assertEqual(len(post["history"]),2)
            a.post("/api/auth/logout")
            self.assertEqual(a.get("/api/dashboard").status_code,401)
            self.assertEqual(client_for(owner).get("/api/dashboard").json()["stats"]["review_count"],1)
if __name__=="__main__":
    unittest.main()
