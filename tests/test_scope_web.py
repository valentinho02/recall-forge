import unittest
from contextlib import nullcontext
from unittest.mock import patch, MagicMock
from pathlib import Path

from fastapi.testclient import TestClient
import pymupdf

import api
import scope_web
from accounts import Account
from scope_analyzer import topic_id

TID=topic_id("민법","소멸시효")
TOPIC={"topic_id":TID,"subject":"민법","topic":"소멸시효","keywords":["소멸시효"],"pages":[1]}
SCOPE={"status":"partial","warnings":["일부 범위 제외"],"document":{"selected_pages":[1]},
       "api_calls":1,"topics":[TOPIC]}

def fixture_pdf():
    with pymupdf.open() as doc:
        p=doc.new_page()
        p.insert_text((72,72),"Civil law and prescription scope test")
        return doc.tobytes()


class ScopeWeb(unittest.TestCase):
    def setUp(self):
        self.who=Account("scope_test","scope_test",True)
        self.client=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
        api.app.dependency_overrides[api.require_account]=lambda:self.who
        self.addCleanup(api.app.dependency_overrides.clear)
        self.conn=MagicMock()
        for name,value in {"settings":("test","study"),"db_connect":nullcontext(self.conn),
                           "active_corpus":"corpus","read_api_key":"owner-key",
                           "user_upstage_client":nullcontext("owner-client")}.items():
            p=patch.object(api,name,return_value=value)
            setattr(self,name,p.start());self.addCleanup(p.stop)
        for name,value in {
            "analyze_scope":SCOPE,"build_retrieval_plan":{"warnings":[],"api_calls":1},
            "select_topics":[TOPIC],"run_generation":{"topics":[{"topic":"소멸시효",
                       "outcome":"created","question_id":"q_scope","reason":"grounded_draft",
                       "quality_score":92,"answer":"private"}],"outcomes":{"created":1},"chat_calls":2},
            "list_assignments":[{"question_id":"q_scope","review_status":"draft",
                    "subject":"민법","question_text":"A ____","scope_topic":"소멸시효"}]
        }.items():
            p=patch.object(scope_web,name,return_value=value)
            setattr(self,name,p.start());self.addCleanup(p.stop)

    def analyze(self, confirmed=True, pages="1", pdf=None):
        return self.client.post("/api/scope/analyze",params={"confirmed":str(confirmed).lower(),"pages":pages},
            content=fixture_pdf() if pdf is None else pdf,headers={"Content-Type":"application/pdf"})

    def generate(self,sid,**opts):
        return self.client.post("/api/scope/generate",json={"scope_id":sid,"topic_ids":[TID],
                                 "confirmed":True,"allow_partial":True,**opts})

    def test_direct_pdf_any_subject_uses_owner_key_and_requires_consent(self):
        args={"pages":"1","subject":"운영체제","count":"3","filename":"systems.pdf"}
        with patch.object(scope_web,"run_direct_pdf",return_value={"created":1,"subject":"운영체제"}) as direct, \
             patch.object(scope_web,"read_full_pdf",return_value=(None,{"parsed_pages":1})):
            def request(confirmed):
                return self.client.post("/api/scope/direct",params={**args,"confirmed":confirmed},
                    content=fixture_pdf(),headers={"Content-Type":"application/pdf"})
            self.assertEqual(request("false").status_code,400)
            direct.assert_not_called()
            r=request("true")
            self.assertEqual(r.status_code,200,r.text)
            self.user_upstage_client.assert_called_once_with("owner-key")
            self.assertEqual(direct.call_args.kwargs["owner"],self.who.user_id)
            self.assertEqual(direct.call_args.kwargs["subject"],"운영체제")
            self.assertEqual(direct.call_args.kwargs["count"],3)

    def test_direct_pdf_quantity_limit(self):
        with patch.object(scope_web,"run_direct_pdf",return_value={"created":0}) as direct, \
             patch.object(scope_web,"read_full_pdf",return_value=(None,{"parsed_pages":1})):
            def req(count):
                return self.client.post(f"/api/scope/direct?confirmed=true&count={count}",
                    content=fixture_pdf(),headers={"Content-Type":"application/pdf"})
            self.assertEqual(req(101).status_code,422)
            direct.assert_not_called()
            self.assertEqual(req(100).status_code,200)
            self.assertEqual(direct.call_args.kwargs["count"],100)

    def test_background_status_is_owner_only(self):
        import time
        from threading import Event
        started,release=Event(),Event()
        result={"created":1,"subject":"운영체제"}
        def read(path,key,*,page_spec,progress):
            progress("reading",10,20)
            progress("inspecting",1,20) # must not go backwards
            started.set()
            if not release.wait(5): raise RuntimeError("test timed out")
            return None,{"parsed_pages":23}
        with patch.object(scope_web,"run_direct_pdf",return_value=result), \
             patch.object(scope_web,"read_full_pdf",side_effect=read):
            try:
                response=self.client.post("/api/scope/direct?confirmed=true&background=true",
                    content=fixture_pdf(),headers={"Content-Type":"application/pdf"})
                self.assertEqual(response.status_code,200,response.text)
                job=response.json()["job_id"]
                self.assertTrue(started.wait(3))
                state=self.client.get("/api/scope/jobs/"+job).json()
                self.assertEqual((state["state"],state["stage"],state["progress_percent"]),("running","reading",22))
                original=self.who
                self.who=Account("other","other_user",True)
                self.assertEqual(self.client.get("/api/scope/jobs/"+job).status_code,404)
                self.who=original
            finally:
                release.set()
            for _ in range(100):
                state=self.client.get("/api/scope/jobs/"+job).json()
                if state["state"]!="running": break
                time.sleep(.01)
            self.assertEqual(state["state"],"ready")
            self.assertEqual(state["progress_percent"],100)
            self.assertEqual(state["result"]["parsed_pages"],23)

    def test_progress_bounds(self):
        self.assertEqual(scope_web.job_percentage("inspecting",0,0),0)
        self.assertEqual(scope_web.job_percentage("generating",1,2),59)
        self.assertEqual(scope_web.job_percentage("saving",100,100),99)

    def test_requires_explicit_consent(self):
        self.assertEqual(self.analyze(False).status_code,400)
        self.analyze_scope.assert_not_called()

    def test_invalid_pdf_and_invalid_range_no_paid_call(self):
        self.assertEqual(self.analyze(pdf=b"not PDF").status_code,422)
        self.assertEqual(self.analyze(pages="2").status_code,422)
        self.analyze_scope.assert_not_called()

    def test_size_limit(self):
        with patch.object(scope_web,"MAX_BYTES",20):
            self.assertEqual(self.analyze().status_code,413)
        self.analyze_scope.assert_not_called()

    def test_account_key_required(self):
        self.read_api_key.return_value=None
        self.assertEqual(self.analyze().status_code,409)
        self.analyze_scope.assert_not_called()

    def test_study_mode_generates_draft_for_personal_review(self):
        self.settings.return_value=("study","study")
        r=self.analyze()
        self.assertEqual(r.status_code,200,r.text)
        r=self.generate(r.json()["scope_id"])
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.run_generation.call_args.args[3:5],("scope_test","study"))

    def test_analyze_uses_own_key_then_generate_once(self):
        r=self.analyze();self.assertEqual(r.status_code,200,r.text)
        self.user_upstage_client.assert_called_once_with("owner-key")
        self.assertEqual(self.analyze_scope.call_args.args[0],"owner-client")
        sid=r.json()["scope_id"]
        self.assertNotIn("evidence",r.text)
        self.assertEqual(self.generate(sid,allow_partial=False).status_code,409)
        self.assertEqual(self.generate(sid,confirmed=False).status_code,400)
        self.run_generation.assert_not_called()
        r=self.generate(sid);self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn("private",r.text)
        self.assertEqual(self.run_generation.call_args.args[0],"owner-client")
        self.assertEqual(self.run_generation.call_args.args[3:5],("scope_test","test"))
        self.assertTrue(self.generate(sid).json()["replayed"])
        self.run_generation.assert_called_once()

    def test_other_user_scope_denied(self):
        r=self.analyze();self.assertEqual(r.status_code,200,r.text)
        self.who=Account("other","other_user",True)
        self.assertEqual(self.generate(r.json()["scope_id"]).status_code,404)
        self.run_generation.assert_not_called()

    def test_corpus_change_denied(self):
        sid=self.analyze().json()["scope_id"]
        self.active_corpus.return_value="different"
        self.assertEqual(self.generate(sid).status_code,409)
        self.run_generation.assert_not_called()

    def test_bad_topic_rejected(self):
        sid=self.analyze().json()["scope_id"]
        self.assertEqual(self.generate(sid,topic_ids=["t_"+"0"*24]).status_code,422)
        self.run_generation.assert_not_called()

    def test_questions_for_current_owner(self):
        r=self.client.get("/api/scope/questions");self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.list_assignments.call_args.args[3:5],("scope_test","test"))
        self.assertEqual(r.json()["questions"][0]["question_id"],"q_scope")

    def test_lock_rejects_parallel_paid_work(self):
        api.grading_lock.acquire()
        try:
            self.assertEqual(self.analyze().status_code,409)
        finally:
            api.grading_lock.release()
        self.analyze_scope.assert_not_called()

if __name__=="__main__":
    unittest.main()
