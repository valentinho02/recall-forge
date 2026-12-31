import unittest
from atomic_question_benchmark import benchmark
from atomic_question_engine import validated_goals, indexed_items
from concept_quality import make_concept_card, PREVIOUS_VERSION
import test_personal_pdf as fixture
from question_generator import CandidateError

class AtomicBenchmark(unittest.TestCase):
    def test_labeled_form_examples(self):
        self.assertEqual(benchmark()["mismatches"],[])

    def test_new_compound_rejected_but_old_card_still_valid(self):
        chunk=fixture.PrivatePdf().chunks()[0]
        item={**fixture.CONCEPT,"question":"FIFO, OPT, LRU의 교체 기준을 각각 설명하고, 프레임 3개와 4개일 때 폴트 횟수를 비교하시오."}
        old=make_concept_card(chunk,item,"study","corpus","fixture",version=PREVIOUS_VERSION)
        self.assertEqual(old["prompt_version"],PREVIOUS_VERSION)
        with self.assertRaisesRegex(CandidateError,"compound_question"):
            make_concept_card(chunk,item,"study","corpus","fixture")

    def test_planner_rejects_fabricated_evidence_and_unknown_chunk(self):
        chunk=fixture.PrivatePdf().chunks()[0]
        cid=chunk["chunk_id"]
        good={"chunk_id":cid,"objective":"가상 메모리 크기 관계","evidence":fixture.CONCEPT["evidence"],"kind":"definition"}
        items=[{**good,"evidence":"This text is not present in the anchor source."},
               {**good,"chunk_id":"forged"},good]
        self.assertEqual(len(validated_goals({"items":items},{cid:chunk},3,{})),1)
