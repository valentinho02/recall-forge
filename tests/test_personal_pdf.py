import unittest, os
from unittest.mock import patch
from uuid import uuid4
from urllib.parse import urlsplit
from contextlib import nullcontext
from scope_analyzer import Document, Page
from personal_pdf import prepare_document, generate_cards, run_direct_pdf, init_personal_pdf
from question_generator import valid_candidate, candidate_ranges
from question_refiner import SCORE_WEIGHTS
from review_scheduler import check_question_access
from weak_question_generator import merge_sources

TEXT = "Virtual memory allows a process to use a logical address space larger than physical memory."
ITEM = {"evidence":TEXT,"answer":"logical address space","concept":"Virtual memory",
        "difficulty":"medium","extra_evidence":""}
DOC = Document("systems.pdf",1,[Page(1,TEXT,True)])
QA = {"action":"keep","requires_human_review":False,"issues":[],"reason":"Grounded",
      "scores_before":SCORE_WEIGHTS,"scores_after":SCORE_WEIGHTS,"candidate":ITEM}

CONCEPT = {"question":"가상 메모리를 이용하는 프로세스에서 논리 주소 공간과 물리 메모리 크기는 어떤 관계에 있을 수 있는가?",
    "answer":"논리 주소 공간이 물리 메모리보다 클 수 있다.",
    "concept":"가상 메모리","difficulty":"medium","evidence":TEXT,
    "explanation":"가상 메모리를 사용하면 물리 메모리보다 큰 논리 주소 공간을 사용할 수 있다."}

def fake_chat(client,model,prompt,payload,schema,**kwargs):
    if model=="gen" or "sources" in payload:
        return {"items":[{"chunk_id":payload["sources"][0]["chunk_id"],**CONCEPT}]},{}
    return {"items":[{"question_id":c["question_id"],"pass":True,"score":96,
        **{k:True for k in ("standalone","grounded","unique_answer","meaningful","notation_safe")},
        "reason":"명확한 원문 근거"} for c in payload["items"]]},{}

class PrivatePdf(unittest.TestCase):
    def chunks(self, owner="alice", mode="study"):
        return prepare_document(DOC,owner,mode,"study","corpus","운영체제",3,"systems.pdf")[2]

    def test_identity_and_source_provenance(self):
        a,b = self.chunks(),self.chunks("bob")
        self.assertNotEqual(a[0]["chunk_id"],b[0]["chunk_id"])
        self.assertNotEqual(a[0]["chunk_id"],self.chunks(mode="test")[0]["chunk_id"])
        self.assertEqual(a,self.chunks())
        ca,cb = [valid_candidate(c,candidate_ranges(c),ITEM,"study","corpus","fixture")
                 for c in [a[0],b[0]]]
        self.assertNotEqual(ca["fingerprint"],cb["fingerprint"])
        self.assertEqual(ca["evidence_pages"],[1])
        self.assertEqual(ca["question_text"].replace("____",ca["answer"]),TEXT)

    def test_grounded_generation_and_real_qa_validator(self):
        from answer_evaluator import preflight
        with patch("personal_pdf.call_json",side_effect=fake_chat):
            cards,fail,calls=generate_cards(None,self.chunks(),3,"study","corpus","gen","qa",[])
        self.assertEqual(len(cards),1)
        self.assertEqual(cards[0]["quality_score"],96)
        self.assertEqual(calls,2)
        self.assertEqual(fail,{})
        self.assertEqual(cards[0]["question_type"],"short_answer")
        self.assertIsNone(preflight({**self.chunks()[0],**cards[0]}))
        self.assertIsNotNone(preflight({**self.chunks()[0],**cards[0],"evidence_start":1}))

    def test_ungrounded_and_low_quality_are_not_saved(self):
        def bad(client,model,prompt,payload,schema,**kwargs):
            if model=="gen":
                return {"items":[{"chunk_id":payload["sources"][0]["chunk_id"],**CONCEPT,
                                  "question":"Highly simple ____ (RISC)"}]},{}
            self.fail("Invalid question must not reach QA")
        with patch("personal_pdf.call_json",side_effect=bad):
            cards,fail,calls=generate_cards(None,self.chunks(),1,"study","corpus","gen","qa",[])
            self.assertEqual(cards,[])
            self.assertEqual(calls,1)
        def reject(*args,**kwargs):
            result,usage=fake_chat(*args,**kwargs)
            if args[1]=="qa":
                result["items"][0]["standalone"]=False
            return result,usage
        with patch("personal_pdf.call_json",side_effect=reject):
            cards,fail,calls=generate_cards(None,self.chunks(),1,"study","corpus","gen","qa",[])
            self.assertEqual(cards,[])
            self.assertEqual(fail,{"quality_review_required":1})

    def test_invalid_pdf_limits_and_selection(self):
        with self.assertRaises(ValueError):
            prepare_document(Document("blank",1,[Page(1,"",False)]),"a","study","s","c","",5,"blank")
        with self.assertRaises(ValueError):
            prepare_document(DOC,"a","study","s","c","운영체제",31,"x")
        with self.assertRaises(ValueError):
            prepare_document(DOC,"a","study","s","c","전체",1,"x")

    def test_weak_retrieval_and_access_boundary(self):
        parent=self.chunks()[0]
        foreign=self.chunks("bob")[0]
        result={**foreign,"text":foreign["content"],"similarity":.9}
        self.assertEqual(len(merge_sources(parent,[result],3)),1)
        with self.assertRaises(ValueError):
            check_question_access(None,{**parent,"question_scope":"personal"},"bob","study")
        with self.assertRaises(ValueError):
            check_question_access(None,{**parent,"question_scope":"shared"},"alice","study")

URL=os.getenv("RECALLFORGE_INTEGRATION_DB_URL","")
@unittest.skipUnless(URL,"No dedicated PostgreSQL integration database configured")
class PrivatePdfDatabase(unittest.TestCase):
    def test_end_to_end_isolated_auto_approval_and_replay(self):
        self.assertEqual(urlsplit(URL).path,"/recallforge_ci")
        import numpy as np
        from vector_store import db_connect, init_db, search_chunks, stats
        from question_generator import init_questions, select_chunks
        from question_refiner import init_refinements
        from rag_question_generator import init_tables as init_rag
        from weak_question_generator import init_weak_tables
        from accounts import init_tables, create_account
        from review_scheduler import read_cards
        from api import subject_catalog
        from review_scheduler import now_utc
        import api
        from fastapi.testclient import TestClient
        from cryptography.fernet import Fernet
        from pgvector.psycopg import register_vector
        suffix=uuid4().hex[:10]; collection="pdf_"+suffix; corpus="corpus_"+suffix
        vector=np.array([1.0]+[0.0]*1023,dtype=np.float32)
        with patch.dict(os.environ,{"DATABASE_URL":URL,"RECALLFORGE_MODE":"study",
                                    "RECALLFORGE_COLLECTION":collection,
                                    "RECALLFORGE_MASTER_KEY":Fernet.generate_key().decode()}):
            with db_connect() as conn:
                init_db(conn);init_questions(conn);init_refinements(conn);init_rag(conn)
                init_weak_tables(conn);init_tables(conn);init_personal_pdf(conn)
                conn.execute("INSERT INTO recallforge.collections(name,active_corpus) VALUES(%s,%s)",(collection,corpus))
                owner=create_account(conn,"pdf_a_"+suffix,"fixture-password-123")
                other=create_account(conn,"pdf_b_"+suffix,"fixture-password-123")
            kw=dict(db_connect=db_connect,owner=owner.user_id,mode="study",collection=collection,
                    corpus=corpus,filename="systems.pdf",subject="운영체제",count=3)
            with patch("personal_pdf.call_json",side_effect=fake_chat) as gen, \
                 patch("personal_pdf.vectorize",return_value=(vector.reshape(1,-1),{"requests":1})):
                result=run_direct_pdf(None,DOC,**kw)
                replay=run_direct_pdf(None,DOC,**kw)
            self.assertEqual(result["created"],1)
            self.assertTrue(replay["replayed"]);self.assertEqual(replay["chat_calls"],0)
            self.assertEqual(gen.call_count,2)
            with db_connect() as conn:
                register_vector(conn)
                cards=read_cards(conn,collection,corpus,owner.user_id,"study")
                self.assertEqual(len(cards),1)
                self.assertEqual(cards[0]["personal_review_status"],"approved")
                self.assertEqual(read_cards(conn,collection,corpus,other.user_id,"study"),[])
                self.assertEqual(search_chunks(conn,collection,vector),[])
                self.assertEqual(search_chunks(conn,collection,vector,private_owner=other.user_id),[])
                self.assertEqual(len(search_chunks(conn,collection,vector,private_owner=owner.user_id)),1)
                self.assertEqual(stats(conn,collection)["total_chunks"],0)
                self.assertEqual(select_chunks(conn,collection,corpus,"gen",None,1,False),[])
                self.assertEqual([x["subject"] for x in subject_catalog(conn,collection,corpus,owner.user_id,"study",cards,now_utc())],["운영체제"])
                self.assertEqual(subject_catalog(conn,collection,corpus,other.user_id,"study",[],now_utc()),[])
            a,b=[TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000)) for _ in range(2)]
            for client,username in ((a,"pdf_a_"+suffix),(b,"pdf_b_"+suffix)):
                self.assertEqual(client.post("/api/auth/login",json={"username":username,"password":"fixture-password-123"}).status_code,200)
            qid=result["questions"][0]["question_id"]
            self.assertEqual(a.get("/api/queue?subject=운영체제").json()["questions"][0]["question_id"],qid)
            self.assertEqual(b.get("/api/queue?subject=운영체제").json()["questions"],[])
            self.assertNotEqual(b.get(f"/api/personal/{qid}/preview").status_code,200)
