import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf
import scope_analyzer as sa
import query_rewriter as qr


def candidate(fragment="p15_1", subject="민법", topic="소멸시효", keyword="소멸시효", quote="소멸시효의 중단"):
    return {"subject":subject,"topic":topic,"keywords":[keyword],
            "fragment_id":fragment,"evidence_quote":quote}


def mock_scope(topic="소멸시효", subject="민법", page=15, status="ready_for_review"):
    return {"schema_version":sa.SCOPE_VERSION,"status":status,
            "topics":[{"topic_id":sa.topic_id(subject,topic),"subject":subject,"topic":topic,
                       "keywords":[topic],"pages":[page],"evidence":[{"page":page,"quote":"private PDF evidence"}]}]}


class ScopeTests(unittest.TestCase):
    def document(self):
        return sa.Document("notes.pdf",20,[sa.Page(15,"소멸시효의 중단에 관한 요건을 정리한다.",True),
                                         sa.Page(16,"",False)])

    def test_page_range_and_bounds(self):
        self.assertEqual(sa.parse_pages("1-3,3,5",10),[1,2,3,5])
        for bad in ("0","1-11","3-1","1,abc","1,,3"):
            with self.assertRaises(ValueError):
                sa.parse_pages(bad,10)
        with self.assertRaises(ValueError):
            sa.parse_pages(None,147,30)

    def test_real_pdf_extraction_and_scan_warning(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"sample.pdf"
            with pymupdf.open() as doc:
                doc.new_page().insert_text((70,70),"Momentum and impulse: conservation of momentum.")
                doc.new_page()
                doc.save(str(p))
            document=sa.extract_pdf(p,page_spec="1-2")
            report=sa.preflight(document,sa.make_batches(document))
            self.assertEqual(report["readable_pages"],[1])
            self.assertEqual(report["unreadable_pages"],[2])
            self.assertEqual(report["planned_chat_calls"],1)

    def test_large_page_split_coverage_and_bounds(self):
        content="x"*7300
        doc=sa.Document("test.pdf",1,[sa.Page(1,content,True)])
        batches=sa.make_batches(doc,2000)
        self.assertGreater(len(batches),1)
        self.assertTrue(all(sum(len(f.text) for f in b)<=2000 for b in batches))
        fs=[f for b in batches for f in b]
        reconstructed=fs[0].text+"".join(f.text[120:] for f in fs[1:])
        self.assertEqual(reconstructed,content)

    def test_quote_and_keyword_must_be_grounded(self):
        batch=sa.make_batches(self.document())[0]
        valid,rejected,_=sa.validate_batch({"items":[candidate(),
            candidate(quote="판례가 존재한다"),candidate(fragment="p99_1"),
            candidate(keyword="가짜 용어"),candidate(subject="형법")],"overflow":False},batch)
        self.assertEqual(len(valid),1)
        self.assertEqual(valid[0]["pages"],[15])
        self.assertEqual(sum(rejected.values()),4)
        self.assertEqual(rejected["unmatched_evidence"],1)

    def test_evidence_must_include_keyword(self):
        batch=sa.make_batches(self.document())[0]
        valid,rejected,_=sa.validate_batch({"items":[candidate(quote="요건을 정리한다")],"overflow":False},batch)
        self.assertFalse(valid)
        self.assertEqual(rejected["evidence_without_keyword"],1)

    def test_analysis_explicit_client_and_partial_status(self):
        fake=MagicMock()
        with patch.object(sa,"call_structured",return_value=({"items":[candidate()],"overflow":False},{"prompt_tokens":17,"completion_tokens":10})) as call:
            out=sa.analyze_scope(fake,"test-model",self.document())
        self.assertIs(call.call_args.args[0],fake)
        self.assertEqual(out["status"],"partial")
        self.assertTrue(out["requires_confirmation"])
        self.assertEqual(out["topics"][0]["subject"],"민법")
        self.assertEqual(out["usage"]["prompt_tokens"],17)
        self.assertNotIn("text",out["document"])

    def test_zero_readable_and_call_cap_no_api(self):
        empty=sa.Document("blank.pdf",1,[sa.Page(1,"",False)])
        huge=sa.Document("long.pdf",1,[sa.Page(1,"a"*8000,True)])
        with patch.object(sa,"call_structured") as call:
            with self.assertRaises(ValueError):
                sa.analyze_scope(None,"test",empty)
            with self.assertRaises(ValueError):
                sa.analyze_scope(None,"test",huge,batch_chars=2000,max_batches=1)
            call.assert_not_called()

    def test_overflow_reported(self):
        doc=sa.Document("test.pdf",1,[sa.Page(15,"소멸시효의 중단에 관한 요건을 정리한다.",True)])
        with patch.object(sa,"call_structured",return_value=({"items":[candidate()],"overflow":True},{})):
            result=sa.analyze_scope(MagicMock(),"test",doc)
        self.assertEqual(result["status"],"partial")

    def test_output_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"out.json"
            sa.write_json(path,{"test":1})
            with self.assertRaises(ValueError):
                sa.write_json(path,{"test":2})
            self.assertEqual(json.loads(path.read_text()),{"test":1})
            sa.write_json(path,{"test":3},True)
            self.assertEqual(json.loads(path.read_text()),{"test":3})


class RewriteTests(unittest.TestCase):
    def test_offline_plan_no_llm(self):
        with patch.object(qr,"call_structured") as call:
            out=qr.build_retrieval_plan(mock_scope())
        call.assert_not_called()
        self.assertEqual(out["api_calls"],0)
        self.assertEqual(out["topics"][0]["subject"],"민법")
        self.assertTrue(out["topics"][0]["eligible_only"])
        self.assertEqual(out["query_embedding_model"],"solar-embedding-2-query")

    def test_rewriter_only_gets_labels_not_evidence(self):
        scope=mock_scope()
        tid=scope["topics"][0]["topic_id"]
        with patch.object(qr,"call_structured",return_value=({"items":[{"topic_id":tid,"queries":["소멸시효 중단 요건","행성 공전 주기"]}]},{})) as call:
            result=qr.build_retrieval_plan(scope,client=MagicMock(),model="test")
        payload=call.call_args.args[3]
        self.assertNotIn("private PDF evidence",json.dumps(payload))
        self.assertEqual(result["total_queries"],2)
        self.assertEqual(result["rejected_rewrites"]["missing_scope_anchor"],1)
        self.assertTrue(all("소멸시효" in q["query"] for q in result["topics"][0]["queries"]))
        self.assertEqual(result["topics"][0]["subject"],"민법")

    def test_partial_scope_requires_explicit_approval(self):
        with self.assertRaises(ValueError):
            qr.build_retrieval_plan(mock_scope(status="partial"))
        self.assertEqual(qr.build_retrieval_plan(mock_scope(status="partial"),allow_partial=True)["total_queries"],1)

    def test_subject_filters_and_unclassified(self):
        scope=mock_scope()
        scope["topics"].extend(mock_scope("운동량","물리")["topics"])
        scope["topics"].extend(mock_scope("불분명",sa.UNKNOWN)["topics"])
        result=qr.build_retrieval_plan(scope,subject="물리")
        self.assertEqual([t["subject"] for t in result["topics"]],["물리"])
        result=qr.build_retrieval_plan(scope)
        self.assertEqual(len(result["skipped_topics"]),1)

    def test_forged_id_rejected(self):
        scope=mock_scope()
        scope["topics"][0]["topic_id"]="fake"
        with self.assertRaises(ValueError):
            qr.build_retrieval_plan(scope)

    def test_cross_topic_model_injection_dropped(self):
        scope=mock_scope()
        with patch.object(qr,"call_structured",return_value=({"items":[{"topic_id":"other","queries":["물리 운동"]}]},{})):
            result=qr.build_retrieval_plan(scope,client=MagicMock(),model="test")
        self.assertEqual(result["total_queries"],1)
        self.assertEqual(result["rejected_rewrites"]["unknown_topic"],1)

    def test_limits_precede_paid_call(self):
        scope=mock_scope()
        scope["topics"].extend(mock_scope("운동량","물리")["topics"])
        with patch.object(qr,"call_structured") as call:
            with self.assertRaises(ValueError):
                qr.build_retrieval_plan(scope,client=MagicMock(),model="test",max_topics=1)
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
