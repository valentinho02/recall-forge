import unittest
from datetime import datetime, timezone
from weak_question_generator import eligibility_reason

ROW={"question_scope":"personal","again_count":2,"hard_count":0,"last_rating":"again"}
NOW=datetime.now(timezone.utc)
class WeakPolicy(unittest.TestCase):
    def test_scope_root_eligible_after_struggles(self):
        self.assertIsNone(eligibility_reason(ROW,{"latest":None,"assigned":0,"scope_root":True,"is_remediation":False},"study",2,NOW))
    def test_no_recursive_weak_variant(self):
        self.assertEqual(eligibility_reason(ROW,{"latest":None,"assigned":0,"scope_root":True,"is_remediation":True},"study",2,NOW),"personal_variant_not_a_parent")
    def test_non_scope_personal_denied(self):
        self.assertEqual(eligibility_reason(ROW,{"latest":None,"assigned":0,"scope_root":False,"is_remediation":False},"study",2,NOW),"personal_variant_not_a_parent")
if __name__=="__main__":
    unittest.main()
