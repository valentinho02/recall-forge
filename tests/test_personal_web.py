import unittest
from contextlib import nullcontext
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
import api
import personal_web as pw
from accounts import Account

QID="q_mock"
VERSION="a"*64
ROW={"question_id":QID,"subject":"민법","question_text":"기간은 ____이다.",
     "answer":"테스트용 답","evidence":"테스트용 원문","evidence_pages":[1],"source":"fixture.pdf",
     "fingerprint":"fp","collection":"study","corpus_id":"c","question_scope":"personal","review_status":"draft"}

class PersonalWeb(unittest.TestCase):
    def setUp(self):
        self.conn=MagicMock()
        self.client=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
        self.account=Account("tester","tester",True)
        self.client.app.dependency_overrides[api.require_account]=lambda:self.account
        self.addCleanup(api.app.dependency_overrides.clear)
        for n,v in {"settings":("study","study"),"db_connect":nullcontext(self.conn),
                    "active_corpus":"c","read_api_key":"own-key","user_upstage_client":nullcontext("own-client")}.items():
            p=patch.object(api,n,return_value=v);setattr(self,n,p.start());self.addCleanup(p.stop)
        for n,v in {"fetch_question":ROW,"input_hash":VERSION,"require_personal_membership":None,
                    "personal_decision":None,"preflight":None,"lock_corpus":None,
                    "choose_targets":([ROW],{}),"retrieve_sources":[],
                    "visible_questions":[],"generate_candidate":{},
                    "save_result":{"outcome":"created","question_id":"q_new","concept":"개념"}}.items():
            p=patch.object(pw,n,return_value=v);setattr(self,n,p.start());self.addCleanup(p.stop)

    def decision(self,**changes):
        return self.client.post("/api/personal/"+QID+"/decision",
                                json={"question_version":VERSION,"decision":"approved",**changes})

    def test_preview_owner_only(self):
        r=self.client.get("/api/personal/"+QID+"/preview")
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["answer"],ROW["answer"])
        self.require_personal_membership.assert_called_with(self.conn,ROW,"tester","study")
        self.require_personal_membership.side_effect=ValueError()
        self.assertEqual(self.client.get("/api/personal/"+QID+"/preview").status_code,404)

    def test_decision_scoped_to_owner_version(self):
        r=self.decision()
        self.assertEqual(r.status_code,200,r.text)
        sql,args=self.conn.execute.call_args.args
        self.assertIn("personal_question_decisions",sql)
        self.assertNotIn("UPDATE recallforge.questions",sql)
        self.assertEqual(args,("tester","study",QID,"fp","study","c","approved"))

    def test_client_cannot_choose_other_user(self):
        self.assertEqual(self.decision(user_id="other").status_code,422)

    def test_stale_or_bad_source_rejected(self):
        self.assertEqual(self.decision(question_version="f"*64).status_code,409)
        self.preflight.return_value="bad_source"
        self.assertEqual(self.decision().status_code,422)

    def test_weak_uses_only_account_key(self):
        r=self.client.post("/api/personal/weak",json={"confirmed":True,"limit":1})
        self.assertEqual(r.status_code,200,r.text)
        self.user_upstage_client.assert_called_once_with("own-key")
        self.retrieve_sources.assert_called_once()
        self.assertEqual(self.retrieve_sources.call_args.kwargs["client"],"own-client")
        self.assertEqual(self.generate_candidate.call_args.args[0],"own-client")
        self.choose_targets.assert_called_once_with(self.conn,"study","c","tester","study",None,2,1)

    def test_weak_no_consent_or_key(self):
        self.assertEqual(self.client.post("/api/personal/weak",json={"confirmed":False}).status_code,400)
        self.read_api_key.return_value=None
        self.assertEqual(self.client.post("/api/personal/weak",json={"confirmed":True}).status_code,409)
        self.generate_candidate.assert_not_called()

    def test_weak_no_candidate_no_paid_call(self):
        self.choose_targets.return_value=([],{})
        self.assertEqual(self.client.post("/api/personal/weak",json={"confirmed":True}).json()["selected"],0)
        self.user_upstage_client.assert_not_called()

    def test_weak_limit(self):
        self.assertEqual(self.client.post("/api/personal/weak",json={"confirmed":True,"limit":30}).status_code,422)

if __name__=="__main__":
    unittest.main()
