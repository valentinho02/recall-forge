import json
import unittest
from unittest.mock import patch, MagicMock

import rag_question_generator as rag
import review_scheduler as scheduler
from scope_analyzer import topic_id

TOPIC="소멸시효의 중단"
SUBJ="민법"
BASE=f"{SUBJ} {TOPIC}"
TID=topic_id(SUBJ,TOPIC)
EVIDENCE="소멸시효의 중단은 법률에 정해진 요건을 모두 충족하는 경우 발생한다."
ROW={"chunk_id":"chunk_test","subject":SUBJ,"source":"study.pdf","page":15,"pages":[15],
     "heading":"소멸시효","text":EVIDENCE,"metadata":{},"needs_review":False,
     "eligible_for_auto_quiz":True,"similarity":0.8}
ITEM={"evidence":EVIDENCE,"answer":"법률에 정해진 요건","concept":TOPIC,
      "difficulty":"medium","extra_evidence":""}

def plan():
    return {"schema_version":rag.PLAN_VERSION,"collection":"study","scope_status":"partial",
            "query_embedding_model":rag.UPSTAGE_QUERY,"passage_embedding_model":rag.UPSTAGE_PASSAGE,
            "dimensions":rag.DIM,"topics":[{"topic_id":TID,"subject":SUBJ,"topic":TOPIC,
            "scope_pages":[2],"top_k":5,"eligible_only":True,"queries":[
                {"kind":"lexical","query":BASE},
                {"kind":"llm_rewrite","query":BASE+" | "+TOPIC},
                {"kind":"llm_rewrite","query":BASE+" | 소멸시효 중단 요건"}]}]}

def topic():
    return rag.select_topics(plan(),allow_partial=True)[0]

def gen_data(**extra):
    return {"decision":"generate","relationship":"direct","source_chunk_id":"chunk_test",
            "reason":"근거에 있음","candidate":ITEM,**extra}

def sources():
    return rag.fuse_results(topic(),[[ROW]],min_similarity=0.35,max_sources=4)

class PlanTests(unittest.TestCase):
    def test_dedup_redundant_query(self):
        t=topic()
        self.assertEqual(len(t["effective_queries"]),2)
        self.assertEqual(rag.preview([t])["maximum_chat_calls"],2)

    def test_requires_confirmation_for_partial(self):
        with self.assertRaises(ValueError):rag.select_topics(plan())

    def test_wrong_model_dimension_and_subject_rejected(self):
        for key,val in [("dimensions",1536),("query_embedding_model","wrong"),("passage_embedding_model","wrong")]:
            p=plan();p[key]=val
            with self.assertRaises(ValueError):rag.validate_plan(p,allow_partial=True)
        p=plan();p["topics"][0]["queries"][0]["query"]="물리 운동량"
        with self.assertRaises(ValueError):rag.validate_plan(p,allow_partial=True)

    def test_rrf_dedup_and_filter(self):
        other={**ROW,"chunk_id":"wrong","subject":"물리"}
        unsafe={**ROW,"chunk_id":"unsafe","needs_review":True}
        irrelevant={**ROW,"chunk_id":"low","similarity":0.2}
        second={**ROW,"chunk_id":"second","similarity":0.85}
        results=rag.fuse_results(topic(),[[ROW,ROW,other,unsafe,irrelevant,second],[ROW,second]],
                                 min_similarity=0.35,max_sources=4)
        self.assertEqual([r["chunk_id"] for r in results],["chunk_test","second"])
        self.assertEqual(results[0]["hits"],2)
        self.assertEqual(results[0]["pages"],[15]) # not uploaded scope page 2

class CandidateTests(unittest.TestCase):
    def test_no_sources_no_chat(self):
        with patch.object(rag,"call_json") as call:
            result=rag.generate_candidate(None,"m","r","study","c",topic(),[],[])
        call.assert_not_called()
        self.assertEqual(result["reason"],"no_eligible_relevant_source")

    def test_unknown_source_rejected(self):
        with patch.object(rag,"call_json",return_value=(gen_data(source_chunk_id="other"),{})) as call:
            result=rag.generate_candidate(None,"m","r","study","c",topic(),sources(),[])
        self.assertEqual(result["reason"],"unknown_or_wrong_subject_source")
        self.assertEqual(call.call_count,1)

    def test_unmatched_evidence_rejected_before_quality(self):
        data=gen_data(candidate={**ITEM,"evidence":"전혀 다른 근거를 여기에 쓴 문장이다."})
        with patch.object(rag,"call_json",return_value=(data,{})) as call:
            result=rag.generate_candidate(None,"m","r","study","c",topic(),sources(),[])
        self.assertEqual(result["outcome"],"blocked")
        self.assertEqual(call.call_count,1)

    def test_quality_keeps_draft_and_uses_reference_page(self):
        card=rag.valid_candidate(sources()[0],rag.candidate_ranges(sources()[0]),ITEM,"study","c","m")
        with patch.object(rag,"call_json",side_effect=[(gen_data(),{}),({}, {})]) as call, \
             patch.object(rag,"validate_assessment",return_value={"status":"ready","proposal":card,
                       "validation_error":None,"score_after":94}):
            result=rag.generate_candidate(MagicMock(),"m","r","study","c",topic(),sources(),[])
        self.assertEqual(result["card"]["review_status"],"draft")
        self.assertEqual(result["card"]["question_scope"],"personal")
        self.assertEqual(result["card"]["evidence_pages"],[15])
        self.assertEqual(result["chat_calls"],2)
        p=call.call_args_list[0].args[3]
        self.assertNotIn("scope_pages",json.dumps(p))
        self.assertEqual(p["scope"],{"subject":SUBJ,"topic":TOPIC})

    def test_quality_gate_blocks(self):
        with patch.object(rag,"call_json",side_effect=[(gen_data(),{}),({}, {})]), \
             patch.object(rag,"validate_assessment",return_value={"status":"blocked","proposal":None,
                       "validation_error":"human_review_required","score_after":50}):
            result=rag.generate_candidate(None,"m","r","study","c",topic(),sources(),[])
        self.assertIsNone(result["card"])
        self.assertEqual(result["outcome"],"blocked")

    def test_actual_refiner_validator_keeps_grounded_candidate(self):
        from question_refiner import SCORE_WEIGHTS,CANDIDATE_KEYS
        qa={"action":"keep","requires_human_review":False,
            "issues":[],"reason":"범위의 직접 요건","scores_before":dict(SCORE_WEIGHTS),
            "scores_after":dict(SCORE_WEIGHTS),"candidate":dict.fromkeys(CANDIDATE_KEYS,"")}
        with patch.object(rag,"call_json",side_effect=[(gen_data(),{}),(qa,{})]):
            result=rag.generate_candidate(None,"m","r","study","c",topic(),sources(),[])
        self.assertIsNotNone(result["card"])
        self.assertEqual(result["quality_score"],100)

    def test_prior_is_idempotent(self):
        self.assertTrue(rag.should_skip({"question_id":"q"},False))
        self.assertTrue(rag.should_skip({"question_id":"q"},True))
        self.assertTrue(rag.should_skip({"question_id":None},False))
        self.assertFalse(rag.should_skip({"question_id":None},True))

class MembershipTests(unittest.TestCase):
    def test_initialization_preserves_weak_and_adds_scope(self):
        conn=MagicMock()
        scheduler.init_review_tables(conn)
        cmds=" ".join(call.args[0] for call in conn.execute.call_args_list)
        self.assertIn("weak_question_assignments",cmds)
        self.assertIn("scope_question_assignments",cmds)
        self.assertIn("personal_question_memberships",cmds)
        self.assertNotIn("DROP TABLE",cmds.upper())

    def test_private_access_requires_membership(self):
        conn=MagicMock()
        row={"question_scope":"personal","review_status":"draft","question_id":"q","collection":"study","corpus_id":"c","fingerprint":"fp"}
        conn.execute.return_value.fetchone.return_value=None
        with self.assertRaises(ValueError):scheduler.check_question_access(conn,row,"other","test")
        self.assertIn("personal_question_memberships",conn.execute.call_args.args[0])
        self.assertEqual(conn.execute.call_args.args[1],("other","test","q","study","c"))
        conn.execute.return_value.fetchone.side_effect=[{"allowed":1},None,None]
        scheduler.check_question_access(conn,row,"inho","test")
        conn.execute.return_value.fetchone.side_effect=[{"allowed":1},None]
        with self.assertRaises(ValueError):scheduler.check_question_access(conn,row,"inho","study")
        conn.execute.return_value.fetchone.side_effect=[{"allowed":1},{"decision":"approved"},None]
        scheduler.check_question_access(conn,row,"inho","study")
        conn.execute.return_value.fetchone.side_effect=[{"allowed":1},{"decision":"rejected"}]
        with self.assertRaises(ValueError):scheduler.check_question_access(conn,row,"inho","test")

    def test_read_cards_uses_membership_view(self):
        conn=MagicMock()
        conn.execute.return_value.fetchall.return_value=[]
        self.assertEqual(scheduler.read_cards(conn,"study","c","inho","test"),[])
        self.assertIn("personal_question_memberships",conn.execute.call_args.args[0])

if __name__=="__main__":
    unittest.main()
