import unittest
from datetime import timedelta
from unittest.mock import MagicMock
from review_scheduler import accuracy_rows, stats_for, now_utc

class AccuracyStats(unittest.TestCase):
    def test_only_recent_exact_versions_and_no_card_mutation(self):
        now=now_utc()
        row={"question_id":"q","fingerprint":"v2","subject":"물리",
             "learner_due_at":now+timedelta(days=1),"correct_count":9,
             "partial_count":1,"incorrect_count":5,"again_count":5,"hard_count":1}
        conn=MagicMock()
        conn.execute.return_value.fetchone.return_value={"reset_at":now}
        conn.execute.return_value.fetchall.return_value=[
            {"question_id":"q","question_fingerprint":"v1","correct_count":999},
            {"question_id":"q","question_fingerprint":"v2","correct_count":1,
             "partial_count":0,"incorrect_count":1,"again_count":1,"hard_count":0}]
        rows,cutoff=accuracy_rows(conn,"study","corpus","owner","study",[row])
        self.assertEqual(cutoff,now)
        self.assertEqual(conn.execute.call_args.args[1],("owner","study","study","corpus",now))
        stats=stats_for(rows,now)
        self.assertEqual((stats["accuracy"],stats["review_count"],stats["scheduled_future"]),(0.5,2,1))
        self.assertEqual(row["correct_count"],9)
        conn.execute.return_value.fetchall.return_value=[]
        fresh,_=accuracy_rows(conn,"study","corpus","owner","study",[row])
        self.assertIsNone(stats_for(fresh,now)["accuracy"])
        conn.execute.return_value.fetchone.return_value=None
        unchanged,cutoff=accuracy_rows(conn,"study","corpus","owner","study",[row])
        self.assertEqual(unchanged,[row])
        self.assertIsNone(cutoff)
