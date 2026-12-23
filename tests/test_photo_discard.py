import base64
import io
import os
import unittest
from contextlib import nullcontext
from unittest.mock import patch,Mock
from uuid import uuid4
from PIL import Image
from fastapi import HTTPException
from photo_web import validate_photo,solve_photo,PhotoUpload

def example_image():
    stream=io.BytesIO()
    Image.new("RGB",(32,32),"white").save(stream,format="PNG")
    return stream.getvalue()

class PhotoValidationTests(unittest.TestCase):
    def test_identity_preserved_and_invalid_formats_rejected(self):
        raw=example_image()
        self.assertEqual(validate_photo(base64.b64encode(raw).decode()),(raw,"image/png"))
        for value in ("***",base64.b64encode(b"<svg/>").decode()):
            with self.assertRaises(HTTPException):validate_photo(value)
        with self.assertRaises(ValueError):
            PhotoUpload(subject="math",image="a",consent=False)

    def test_ocr_and_independent_verification(self):
        response=Mock()
        response.json.return_value={"content":{"markdown":"What is 2 + 2?"},"elements":[]}
        with patch("photo_web.httpx.post",return_value=response) as request,patch("photo_web.call_json",
            side_effect=[({"solvable":True,"answer":"4","explanation":"2 plus 2 equals 4"},{}),
                         ({"agree":True,"reason":"verified"}, {})]) as chat:
            sol=solve_photo("fake",lambda _:nullcontext(Mock()),example_image(),"image/png","math")
            self.assertEqual(sol["answer"],"4")
            self.assertEqual(chat.call_count,2)
            self.assertEqual(request.call_args.kwargs["files"]["document"][1],example_image())
        with patch("photo_web.httpx.post",return_value=response),patch("photo_web.call_json",
            side_effect=[({"solvable":True,"answer":"5","explanation":"wrong"},{}),({"agree":False,"reason":"wrong"}, {})]):
            self.assertEqual(solve_photo("fake",lambda _:nullcontext(Mock()),example_image(),"image/png","math")["answer"],"")
        response.json.return_value={"content":{"markdown":"Use the following figure"},"elements":[{"category":"figure"}]}
        with patch("photo_web.httpx.post",return_value=response),patch("photo_web.call_json") as chat:
            self.assertEqual(solve_photo("fake",lambda _:nullcontext(Mock()),example_image(),"image/png","math")["answer"],"")
            chat.assert_not_called()

URL=os.getenv("RECALLFORGE_INTEGRATION_DB_URL","")
@unittest.skipUnless(URL,"No dedicated PostgreSQL integration database configured")
class PhotoDatabaseTests(unittest.TestCase):
    def test_shared_original_ai_grade_and_personal_discard(self):
        from urllib.parse import urlsplit
        self.assertEqual(urlsplit(URL).path,"/recallforge_ci")
        from vector_store import db_connect,init_db,stats,search_chunks
        from question_generator import init_questions
        from question_refiner import init_refinements
        from rag_question_generator import init_tables as init_rag
        from weak_question_generator import init_weak_tables
        from accounts import init_tables,create_account,save_api_key
        from cryptography.fernet import Fernet
        from fastapi.testclient import TestClient
        from pgvector.psycopg import register_vector
        import numpy as np
        import api
        suffix=uuid4().hex[:10];coll="photo_"+suffix;corpus="corpus_"+suffix
        with patch.dict(os.environ,{"DATABASE_URL":URL,"RECALLFORGE_MODE":"study",
                 "RECALLFORGE_COLLECTION":coll,"RECALLFORGE_MASTER_KEY":Fernet.generate_key().decode()}):
            with db_connect() as conn:
                init_db(conn);init_questions(conn);init_refinements(conn);init_rag(conn);init_weak_tables(conn);init_tables(conn)
                conn.execute("INSERT INTO recallforge.collections(name,active_corpus) VALUES(%s,%s)",(coll,corpus))
                a=create_account(conn,"photo_a_"+suffix,"fixture-password-123")
                b=create_account(conn,"photo_b_"+suffix,"fixture-password-123")
                for account in (a,b):save_api_key(conn,account,"fixture-key-123456")
            ca,cb=[TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000)) for _ in range(2)]
            guest=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
            for client,username in [(ca,"photo_a_"+suffix),(cb,"photo_b_"+suffix)]:
                self.assertEqual(client.post("/api/auth/login",json={"username":username,"password":"fixture-password-123"}).status_code,200)
            raw=example_image()
            body={"subject":"수학","title":"덧셈","image":base64.b64encode(raw).decode(),"consent":True}
            with patch("photo_web.solve_photo",return_value={"ocr":"2 + 2 = ?","answer":"4","explanation":"2 더하기 2는 4."}) as solve:
                result=ca.post("/api/photos",json=body)
                self.assertEqual(result.status_code,200,result.text)
                qid=result.json()["question_id"];self.assertTrue(result.json()["auto_grade"])
                self.assertTrue(cb.post("/api/photos",json=body).json()["reused"]);solve.assert_called_once()
            endpoint=f"/api/photos/{qid}"
            self.assertEqual(cb.get(endpoint+"/image").content,raw)
            self.assertEqual(guest.get(endpoint+"/image").status_code,401)
            self.assertNotEqual(cb.get(endpoint+"/answer").status_code,200)
            q=cb.get("/api/queue?subject=수학").json()["questions"][0]
            self.assertEqual(q["question_id"],qid);self.assertTrue(q["photo_auto_grade"])
            self.assertNotIn("answer",q);self.assertNotIn("explanation",q)
            payload={"question_version":q["question_version"],"attempt_id":str(uuid4()),"answer":"four"}
            self.assertEqual(cb.post(endpoint+"/review",json={**payload,"verdict":"correct"}).status_code,422)
            with patch("photo_web.call_json",return_value=({"verdict":"correct","reason":"same meaning","feedback":"good"},{})) as grade:
                rr=cb.post(endpoint+"/review",json=payload)
                self.assertEqual(rr.status_code,200,rr.text)
                self.assertTrue(rr.json()["recorded"])
                self.assertTrue(cb.post(endpoint+"/review",json=payload).json()["idempotent_replay"])
                grade.assert_called_once()
            with db_connect() as conn:
                register_vector(conn)
                self.assertEqual(stats(conn,coll)["total_chunks"],0)
                vec=np.array([1.0]+[0.0]*1023,dtype=np.float32)
                self.assertEqual(search_chunks(conn,coll,vec),[])
            self.assertEqual(cb.post(f"/api/questions/{qid}/discard",json={"question_version":q["question_version"]}).status_code,200)
            self.assertEqual(cb.get("/api/queue?practice=true").json()["questions"],[])
            self.assertEqual(ca.get("/api/queue?practice=true").json()["questions"][0]["question_id"],qid)
            self.assertEqual(cb.get("/api/discards").json()["questions"][0]["question_id"],qid)
            self.assertEqual(ca.get("/api/discards").json()["questions"],[])
            self.assertEqual(cb.delete(f"/api/discards/{qid}").status_code,200)
            self.assertEqual(cb.get("/api/queue?practice=true").json()["questions"][0]["question_id"],qid)
            self.assertEqual(cb.get("/api/dashboard").json()["stats"]["correct_count"],1)
            # Unverified photos remain shared and may be self-assessed, never
            # use the AI-solved grade path or change another learner's record.
            with patch("photo_web.solve_photo",return_value={"ocr":"unclear","answer":"","explanation":""}):
                res=ca.post("/api/photos",json={**body,"title":"미확정"})
            self.assertEqual(res.status_code,200,res.text);self.assertFalse(res.json()["auto_grade"])
            q2=cb.get("/api/queue?question_id="+res.json()["question_id"]).json()["questions"][0]
            m=cb.post("/api/photos/"+q2["question_id"]+"/review",json={"question_version":q2["question_version"],"attempt_id":str(uuid4()),"verdict":"incorrect"})
            self.assertEqual(m.status_code,200,m.text);self.assertTrue(m.json()["recorded"])
            self.assertEqual(ca.get("/api/dashboard").json()["stats"]["review_count"],0)
