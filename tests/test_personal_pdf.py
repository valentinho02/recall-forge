import unittest, os
from unittest.mock import patch
from uuid import uuid4
from urllib.parse import urlsplit
from contextlib import nullcontext
from scope_analyzer import Document, Page
from personal_pdf import prepare_document, generate_cards, run_direct_pdf, init_personal_pdf, QA_FLAGS, MAX_QUESTIONS, MAX_REFILL_BATCHES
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

def fixture_reply(payload, candidates):
    phase=payload["phase"]
    if phase=="plan":
        items=[]
        for chunk in payload["sources"]:
            for c in candidates:
                if c["evidence"] in chunk["text"] and c["concept"] not in payload["attempted_goals"]:
                    items.append({"chunk_id":chunk["chunk_id"],"objective":c["concept"],
                                  "evidence":c["evidence"],"kind":"definition"})
        return {"items":items[:payload["quota"]]},{}
    if phase in ("generate","repair"):
        return {"items":[{"goal_id":g["goal_id"],**{k:c[k] for k in ("question","answer","difficulty","explanation")}}
            for g in payload["goals"] for c in candidates if c["concept"]==g["objective"]]},{}
    if phase=="solve":
        # An independent fixture lookup by stem, never by reference answer.
        assert all(set(i)=={"question_id","question","source"} for i in payload["items"])
        return {"items":[{"question_id":i["question_id"],"solvable":True,"deliverable_count":1,
            "answer":next(c["answer"] for c in candidates if c["question"]==i["question"]),
            "reason":"원문 근거"} for i in payload["items"]]},{}
    assert phase=="validate"
    return {"items":[{"question_id":c["question_id"],"pass":True,"score":96,
        **{k:True for k in QA_FLAGS},"reason":"명확한 원문 근거"} for c in payload["items"]]},{}

def fake_chat(client,model,prompt,payload,schema,**kwargs):
    return fixture_reply(payload,[CONCEPT])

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
        self.assertEqual(calls,5)
        self.assertEqual(fail,{"no_grounded_goal":1})
        self.assertEqual(cards[0]["question_type"],"short_answer")
        self.assertIsNone(preflight({**self.chunks()[0],**cards[0]}))
        self.assertIsNotNone(preflight({**self.chunks()[0],**cards[0],"evidence_start":1}))

    def test_ungrounded_and_low_quality_are_not_saved(self):
        def bad(client,model,prompt,payload,schema,**kwargs):
            phase=payload["phase"]
            if phase in ("generate","repair"):
                return {"items":[{"goal_id":payload["goals"][0]["goal_id"],
                                  **CONCEPT,"question":"Highly simple ____ (RISC)"}]},{}
            self.assertEqual(phase,"plan","Invalid question must not reach solver or QA")
            return fake_chat(client,model,prompt,payload,schema,**kwargs)
        with patch("personal_pdf.call_json",side_effect=bad):
            cards,fail,calls=generate_cards(None,self.chunks(),1,"study","corpus","gen","qa",[])
            self.assertEqual(cards,[])
            self.assertEqual(fail["invalid_candidate"],2)
        def reject(*args,**kwargs):
            payload=args[3]
            result,usage=fake_chat(*args,**kwargs)
            if payload["phase"]=="validate":
                result["items"][0]["standalone"]=False
            return result,usage
        with patch("personal_pdf.call_json",side_effect=reject):
            cards,fail,calls=generate_cards(None,self.chunks(),1,"study","corpus","gen","qa",[])
            self.assertEqual(cards,[])
            self.assertEqual(fail["quality_review_required"],1)
            self.assertEqual(fail["duplicate"],1)

    def test_blind_solver_cannot_see_reference_and_repair_must_pass_fresh_checks(self):
        phases=[]
        repaired={**CONCEPT,"question":"가상 메모리에서 물리 메모리 용량보다 큰 논리 주소 공간을 사용할 수 있는가?"}
        def fake(*args,**kwargs):
            payload=args[3];phase=payload["phase"];phases.append(phase)
            result,usage=fixture_reply(payload,[repaired] if "repair" in phases else [CONCEPT])
            if phase=="solve" and "repair" not in phases:
                result["items"][0]["deliverable_count"]=2
            if phase=="validate":
                self.assertEqual(payload["items"][0]["blind_answer"],repaired["answer"])
            return result,usage
        with patch("personal_pdf.call_json",side_effect=fake):
            cards,fail,calls=generate_cards(None,self.chunks(),1,"study","corpus","gen","qa",[])
        self.assertEqual(phases,["plan","generate","solve","repair","solve","validate"])
        self.assertEqual(fail["independent_solution_failed"],1)
        self.assertEqual(cards[0]["question_text"],repaired["question"])

    def test_blind_numeric_conflict_and_missing_or_duplicate_verdicts_fail(self):
        from atomic_question_engine import blind_pass, indexed_items, qa_pass
        self.assertFalse(blind_pass({"solvable":True,"deliverable_count":1,"answer":"9회"},"10회"))
        self.assertTrue(blind_pass({"solvable":True,"deliverable_count":1,"answer":"9.0회"},"9회"))
        self.assertFalse(blind_pass({"solvable":True,"deliverable_count":True,"answer":"9회"},"9회"))
        self.assertFalse(qa_pass({"pass":True,"score":100,**{k:True for k in QA_FLAGS},"answers_agree":False}))
        self.assertEqual(indexed_items({"items":[{"question_id":"q"},{"question_id":"q"}]},"question_id"),{})

    def test_invalid_pdf_limits_and_selection(self):
        with self.assertRaises(ValueError):
            prepare_document(Document("blank",1,[Page(1,"",False)]),"a","study","s","c","",5,"blank")
        with self.assertRaises(ValueError):
            prepare_document(DOC,"a","study","s","c","운영체제",MAX_QUESTIONS+1,"x")
        with self.assertRaises(ValueError):
            prepare_document(DOC,"a","study","s","c","전체",1,"x")

    def test_v2_card_preflight_remains_valid_and_new_specificity_gate(self):
        from concept_quality import make_concept_card, concept_preflight, LEGACY_VERSION, PREVIOUS_VERSION, VERSION
        from question_generator import CandidateError
        chunk=self.chunks()[0]
        old=make_concept_card(chunk,CONCEPT,"study","corpus","fixture",version=LEGACY_VERSION)
        self.assertIsNone(concept_preflight({**chunk,**old}))
        v3=make_concept_card(chunk,CONCEPT,"study","corpus","fixture",version=PREVIOUS_VERSION)
        self.assertIsNone(concept_preflight({**chunk,**v3}))
        new=make_concept_card(chunk,CONCEPT,"study","corpus","fixture")
        self.assertEqual(new["prompt_version"],VERSION)
        self.assertIsNone(concept_preflight({**chunk,**new}))
        self.assertNotEqual(old["fingerprint"],new["fingerprint"])
        with self.assertRaises(CandidateError):
            make_concept_card(chunk,{**CONCEPT,"question":"가상 메모리에서 아래 설명을 참고하여 어떤 조건을 판단하는가?"},"study","corpus","fixture")

    def test_more_than_six_candidates_and_refill_after_strict_qa(self):
        sentences=[f"실험 시스템의 작업 유형 T{i:02d}는 계산 결과를 전용 레지스터 R{i:02d}에 저장한다." for i in range(24)]
        document=Document("fixture.pdf",1,[Page(1,"\n".join(sentences),True)])
        chunks=prepare_document(document,"alice","study","study","corpus","컴퓨터 구조",16,"fixture.pdf")[2]
        stages=[]; quotas=[]
        candidates=[{"question":f"실험 시스템의 실행 규약에서 작업 유형 T{i:02d}가 계산한 결과는 어느 전용 레지스터에 저장해야 하는가?",
                     "answer":f"R{i:02d}","concept":f"작업 T{i:02d}의 레지스터",
                     "difficulty":"medium","evidence":sentence,
                     "explanation":f"실험 시스템의 규약은 T{i:02d}에 R{i:02d}를 지정한다."}
                    for i,sentence in enumerate(sentences)]
        def fake_more(client,model,prompt,payload,schema,**kwargs):
            if payload["phase"]=="plan":
                quotas.append(payload["quota"])
                if payload["refill"]:
                    self.assertTrue(payload["attempted_goals"])
                    self.assertTrue(payload["existing_questions"])
            result,usage=fixture_reply(payload,candidates)
            if payload["phase"]=="validate":
                for verdict,item in zip(result["items"],payload["items"]):
                    verdict["specificity"]=item["reference_answer"] not in ("R00","R01")
            return result,usage
        with patch("personal_pdf.call_json",side_effect=fake_more):
            cards,fail,calls=generate_cards(None,chunks,16,"study","corpus","gen","qa",[],lambda *p:stages.append(p))
        self.assertEqual(len(cards),16)
        self.assertEqual(len({c["question_text"] for c in cards}),16)
        self.assertEqual(quotas[0],8)
        self.assertGreater(len(quotas),1)
        self.assertTrue(any(p[0]=="refilling" for p in stages))
        self.assertEqual(fail["quality_review_required"],2)
        self.assertTrue(all(c["answer"] not in ("R00","R01") for c in cards))
        self.assertLessEqual(calls,8*(len(chunks)+MAX_REFILL_BATCHES))

    def test_incomplete_generation_retries_smaller_quota_and_never_bypasses_qa(self):
        quotas=[]
        other={**CONCEPT,"concept":"가상 메모리의 크기 관계","question":"가상 메모리에서 물리 메모리보다 큰 논리 주소 공간이 가능한가?"}
        def fake_truncated(client,model,prompt,payload,schema,**kwargs):
            if payload["phase"]=="generate":
                quotas.append(payload["quota"])
                if len(quotas)==1:
                    raise RuntimeError("모델 응답 미완료: 결과를 확정하지 않습니다.")
            if payload["phase"]=="solve":
                return {"items":[]},{}
            return fixture_reply(payload,[CONCEPT,other])
        with patch("personal_pdf.call_json",side_effect=fake_truncated):
            cards,fail,calls=generate_cards(None,self.chunks(),4,"study","corpus","gen","qa",[])
        self.assertEqual(quotas[:2],[2,1])
        self.assertEqual(cards,[])
        self.assertEqual(fail["incomplete_generation"],1)
        self.assertEqual(fail["independent_solution_failed"],1)

    def test_max_target_and_spread_across_document(self):
        from personal_pdf import select_spread
        self.assertEqual(MAX_QUESTIONS,100)
        self.assertTrue(prepare_document(DOC,"alice","study","study","corpus","운영체제",100,"fixture.pdf")[2])
        def card(page,i):
            return {"evidence_pages":[page],"difficulty":"medium","quality_score":99-i,"question_id":f"{page}-{i}"}
        chosen=select_spread([card(p,i) for p in range(1,11) for i in range(12)],100)
        self.assertEqual(len(chosen),100)
        self.assertEqual({c["evidence_pages"][0] for c in chosen[:10]},set(range(1,11)))
        self.assertEqual(len({c["question_id"] for c in chosen}),100)

    def test_generate_one_hundred_grounded_cards_across_pages(self):
        from personal_pdf import select_spread
        pages=[];facts={}
        for page in range(1,16):
            lines=[]
            for i in range(8):
                code=f"F{page:02d}{i:02d}"
                answer=f"R{page:02d}{i:02d}"
                line=f"합성 검증 시스템에서 작업 {code}의 실행 결과는 전용 레지스터 {answer}에 저장한다."
                lines.append(line);facts[line]=(code,answer)
            pages.append(Page(page,"\n".join(lines),True))
        chunks=prepare_document(Document("fixture.pdf",15,pages),"alice","study","study","corpus","컴퓨터 구조",100,"fixture.pdf")[2]
        candidates=[{"question":f"합성 검증 시스템에서 작업 {code}를 실행한 후 계산 결과를 어느 전용 레지스터에 저장하는가?",
            "answer":a,"concept":f"{code}의 결과 저장 위치","difficulty":"medium","evidence":line,
            "explanation":f"해당 실행 규약은 {code}의 결과를 {a}에 저장하도록 명시한다."}
            for line,(code,a) in facts.items()]
        def generate(client,model,prompt,payload,schema,**kwargs):
            return fixture_reply(payload,candidates)
        with patch("personal_pdf.call_json",side_effect=generate):
            cards,failed,calls=generate_cards(None,chunks,100,"study","corpus","gen","qa",[])
        self.assertEqual(len(cards),100)
        self.assertEqual(len({c["question_id"] for c in cards}),100)
        self.assertEqual({c["evidence_pages"][0] for c in cards},set(range(1,16)))
        self.assertEqual(failed,{})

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
                from pdf_automation import issue_token,revoke_token,machine_account,reserve_import,finish_import,get_import
                token=issue_token(conn,owner)
                self.assertEqual(machine_account(conn,"Bearer "+token).user_id,owner.user_id)
                receipt=uuid4().hex
                first,created=reserve_import(conn,owner.user_id,receipt,"fixture-hash","lecture.pdf")
                self.assertTrue(created)
                finish_import(conn,owner.user_id,receipt,"ready",{"created":1})
                replay,created=reserve_import(conn,owner.user_id,uuid4().hex,"fixture-hash","other.pdf")
                self.assertFalse(created)
                self.assertEqual(replay["job_id"],receipt)
                self.assertEqual(replay["result"]["created"],1)
                self.assertIsNone(get_import(conn,other.user_id,receipt))
                revoke_token(conn,owner)
                self.assertIsNone(machine_account(conn,"Bearer "+token))
            kw=dict(db_connect=db_connect,owner=owner.user_id,mode="study",collection=collection,
                    corpus=corpus,filename="systems.pdf",subject="운영체제",count=3)
            with patch("personal_pdf.call_json",side_effect=fake_chat) as gen, \
                 patch("personal_pdf.vectorize",return_value=(vector.reshape(1,-1),{"requests":1})):
                result=run_direct_pdf(None,DOC,**kw)
                replay=run_direct_pdf(None,DOC,**kw)
            self.assertEqual(result["created"],1)
            self.assertTrue(replay["replayed"]);self.assertEqual(replay["chat_calls"],0)
            self.assertEqual(gen.call_count,5)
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

            # Real FastAPI /mcp -> token -> background worker -> pgvector -> study queue.
            # Model responses are controlled fixtures; the database and protocol are real.
            from accounts import save_api_key
            from time import sleep
            with db_connect() as conn:
                save_api_key(conn,other,"fixture-api-key-only")
                token=issue_token(conn,other)
                owner_token=issue_token(conn,owner)
            headers={"Authorization":"Bearer "+token,"Accept":"application/json, text/event-stream"}
            with patch.object(api,"user_upstage_client",return_value=nullcontext(None)), \
                 patch("personal_pdf.call_json",side_effect=fake_chat) as model, \
                 patch("personal_pdf.vectorize",return_value=(vector.reshape(1,-1),{"requests":1})), \
                 TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000)) as mcp:
                def rpc(method,params,head=headers):
                    response=mcp.post("/mcp",headers=head,json={"jsonrpc":"2.0","id":1,"method":method,"params":params})
                    self.assertEqual(response.status_code,200,response.text)
                    return response.json()["result"]
                rpc("initialize",{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1"}})
                args={"title":"Original notes","markdown":"# Virtual memory\n"+TEXT,"subject":"운영체제","count":1,"confirmed":True}
                rejected=rpc("tools/call",{"name":"generate_questions","arguments":{**args,"confirmed":False}})
                self.assertTrue(rejected["isError"]);self.assertEqual(model.call_count,0)
                submitted=rpc("tools/call",{"name":"generate_questions","arguments":args})
                self.assertFalse(submitted.get("isError",False),submitted)
                job=submitted["structuredContent"]["job_id"]
                for _ in range(150):
                    progress=rpc("tools/call",{"name":"get_progress","arguments":{"job_id":job}})["structuredContent"]
                    if progress["state"]!="running":break
                    sleep(.05)
                self.assertEqual(progress["state"],"ready",progress)
                self.assertEqual(progress["result"]["created"],1)
                self.assertEqual(progress["result"]["source_kind"],"markdown")
                # Wait for worker lock release (receipt commit precedes lock release).
                for _ in range(100):
                    if not api.grading_lock.locked():break
                    sleep(.01)
                calls=model.call_count
                replay=rpc("tools/call",{"name":"generate_questions","arguments":args})["structuredContent"]
                self.assertTrue(replay["replayed"]);self.assertEqual(replay["job_id"],job)
                self.assertEqual(model.call_count,calls)
                denied=rpc("tools/call",{"name":"get_progress","arguments":{"job_id":job}},
                    {**headers,"Authorization":"Bearer "+owner_token})
                self.assertTrue(denied["isError"])
                with db_connect() as conn:
                    revoke_token(conn,other)
                    cards=read_cards(conn,collection,corpus,other.user_id,"study")
                    self.assertEqual(len(cards),1)
                    self.assertEqual(cards[0]["question_id"],progress["result"]["questions"][0]["question_id"])
                self.assertEqual(mcp.post("/mcp",headers=headers,json={}).status_code,401)
