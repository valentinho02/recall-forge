import unittest
from question_generator import formula_text_safe, valid_candidate, candidate_ranges, CandidateError
class QualityTests(unittest.TestCase):
    def test_preserve_valid_science_notation(self):
        for text in ("F = m(a + b)", "H₂O", "v² = v₀² + 2as", r"\\frac{m}{V}"):
            self.assertTrue(formula_text_safe(text),text)
    def test_reject_obvious_extraction_damage(self):
        for text in ("m(a+b", "H\ufffdO", "F=\ue000", "x+[a)", "a}"):
            self.assertFalse(formula_text_safe(text),text)
    def test_formula_guard_applied_to_new_science_question(self):
        text="물체의 힘은 질량과 가속도를 곱한 값이며 F=m(a+b 이다."
        row={"chunk_id":"c","subject":"물리","source":"fixture.pdf","pages":[1],
             "page":1,"content":text,"metadata":{},"needs_review":False,"eligible_for_auto_quiz":True}
        item={"evidence":text,"answer":"가속도","concept":"힘","difficulty":"easy","extra_evidence":""}
        with self.assertRaisesRegex(CandidateError,"unsafe_science_notation"):
            valid_candidate(row,candidate_ranges(row),item,"study","c","fixture")
if __name__=="__main__":
    unittest.main()
