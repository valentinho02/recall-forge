import copy
import unittest

from answer_evaluator import preflight
from quality_improvement import plan, reviewed_display
from question_generator import candidate_ranges, valid_candidate, CandidateError, compact, formula_text_safe
from rag_question_generator import fuse_results
from source_quality import KEY, sha, eligible_sql

def fixture():
    evidence = "기체 분자 운동론에서 특정 조건의 기체 압력은 부피에 반비례한다고 설명한다."
    content = evidence + "\n해석할 수 없는 그림 | 표"
    row = {"chunk_id":"fixture","subject":"화학","content":content,"source":"fixture.pdf",
           "page":1,"pages":[1],"heading":"","needs_review":True,
           "eligible_for_auto_quiz":False,"metadata":{}}
    answer = "부피에 반비례"
    a = evidence.index(answer)
    item={"chunk_id":"fixture","subject":"화학","content_sha256":sha(content),
          "start":0,"end":len(evidence),"span_sha256":sha(evidence),"answer_start":a,
          "answer_end":a+len(answer),"concept":"분자 운동론","difficulty":"medium"}
    pack={"schema_version":"recallforge-quality-v1","corpus_id":"fixture-corpus","items":[item]}
    return row,pack,evidence

class SourceQualityTests(unittest.TestCase):
    def test_reviewed_pack_limits_source_and_preserves_flags(self):
        row,pack,evidence=fixture()
        self.assertFalse(candidate_ranges(row))
        after,overlays,cards=plan([row],"fixture-corpus","study",pack)
        fixed=after[0]
        self.assertTrue(fixed["needs_review"])
        self.assertFalse(fixed["eligible_for_auto_quiz"])
        self.assertEqual(fixed["content"],row["content"])
        self.assertEqual([r.text for r in candidate_ranges(fixed)],[evidence])
        self.assertEqual(cards[0]["review_status"],"draft")
        self.assertIsNone(preflight({**fixed,**cards[0]}))
        self.assertEqual(plan(after,"fixture-corpus","study",pack)[2],cards)
        self.assertNotIn(KEY,row["metadata"])
        item={"evidence":evidence[3:],"answer":"부피에 반비례","concept":"조건",
              "difficulty":"medium","extra_evidence":""}
        with self.assertRaisesRegex(CandidateError,"curated_span_must_be_complete"):
            valid_candidate(fixed,candidate_ranges(fixed),item,"study","fixture-corpus","fixture")
        ranked=fuse_results({"subject":"화학"},[[{**fixed,"text":fixed["content"],"similarity":.8}]],
                            min_similarity=.4,max_sources=4)
        self.assertEqual(len(ranked),1)
        self.assertEqual([r.text for r in candidate_ranges(ranked[0])],[evidence])
    def test_mismatch_rejected_without_mutation(self):
        row,pack,_=fixture()
        with self.assertRaises(ValueError):
            plan([row],"different","study",pack)
        with self.assertRaises(ValueError):
            plan([{**row,"content":row["content"]+"x"}],"fixture-corpus","study",pack)
        fixed=plan([row],"fixture-corpus","study",pack)[0][0]
        broken=copy.deepcopy(fixed);broken["metadata"][KEY]["ranges"][0]["end"] -= 1
        self.assertFalse(candidate_ranges(broken))
        self.assertFalse(candidate_ranges({**fixed,"content":fixed["content"]+"x"}))
    def test_rejected_quote_in_explanation_not_grounding(self):
        # Synthetic proposition, not a legal assertion.
        proposition="채무자가 특정 행위를 했다는 사정만으로 권리를 포기한 것으로 추정된다."
        text=("□□ "+proposition+"( ).\n(×) : [다수의견] ‘"+proposition+
              "’는 법리(이하 ‘추정법리’라 한다)는 타당하지 않다. "
              "의사표시의 존재 여부는 여러 구체적인 사정을 고려하여 판단하여야 한다.")
        c={"chunk_id":"civil","subject":"민법","content":text,"source":"fixture.pdf",
           "page":1,"pages":[1],"metadata":{},"needs_review":False,"eligible_for_auto_quiz":True}
        ranges=candidate_ranges(c)
        self.assertTrue(ranges)
        self.assertFalse(any(compact(proposition) in compact(r.text) for r in ranges))
        with self.assertRaises(CandidateError):
            valid_candidate(c,ranges,{"evidence":proposition,"answer":"추정된다","concept":"의사표시",
              "difficulty":"medium","extra_evidence":""},"study","fixture","fixture")
    def test_math_fragment_guard(self):
        self.assertFalse(formula_text_safe(r"분수 \frac{m}"))
        self.assertTrue(formula_text_safe(r"분수 \frac{m}{V}"))
        text=r"이 문제에서 밀도는 질량과 부피의 관계로 표현되며 식은 \frac{m}{V}이다."
        row={"chunk_id":"c","subject":"물리","content":text,"source":"fixture.pdf",
           "page":1,"pages":[1],"metadata":{},"needs_review":False,"eligible_for_auto_quiz":True}
        item={"evidence":text,"answer":r"\frac{m}","concept":"밀도","difficulty":"medium","extra_evidence":""}
        with self.assertRaisesRegex(CandidateError,"split_latex_expression"):
            valid_candidate(row,candidate_ranges(row),item,"study","fixture","fixture")
    def test_reviewed_whitespace_only(self):
        text="원 문\n문장"
        self.assertEqual(reviewed_display(text,[2]),"원문 문장")
        with self.assertRaises(ValueError): reviewed_display(text,[999])
        with self.assertRaises(ValueError): eligible_sql("x;DELETE")
