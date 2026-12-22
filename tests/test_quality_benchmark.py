import unittest
from quality_benchmark import run_cases

class BenchmarkTests(unittest.TestCase):
    def fixture(self):
        return [{"case_id":"fixture/"+str(i),"subject":"물리","kind":"test",
                 "row":{"id":i},"answer":"fixture","expected":expected}
                for i,expected in enumerate(["correct","partial","incorrect"])]

    def test_match_and_mismatch(self):
        cases=self.fixture()
        report=run_cases(cases,lambda row,answer:{"verdict":cases[row["id"]]["expected"]})
        self.assertTrue(report["pass"])
        self.assertEqual(report["matched_cases"],3)
        self.assertFalse(report["review_history_written"])
        report=run_cases(cases,lambda row,answer:{"verdict":"correct"})
        self.assertFalse(report["pass"])
        self.assertEqual(report["matched_cases"],1)
        self.assertEqual(report["confusion_matrix"]["incorrect"]["correct"],1)

    def test_api_failure_stops_without_leaking(self):
        calls=[]
        def evaluator(row,answer):
            calls.append(row["id"])
            raise RuntimeError("secret token")
        report=run_cases(self.fixture(),evaluator)
        self.assertEqual(calls,[0])
        self.assertEqual(report["unrun_cases"],2)
        self.assertFalse(report["pass"])
        self.assertNotIn("secret token",str(report))
