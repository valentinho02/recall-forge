import unittest
from unittest.mock import MagicMock, patch
from contextlib import nullcontext
from threading import Event
import numpy as np
import httpx
from fastapi.testclient import TestClient
import scope_web
from accounts import Account
from pdf_automation import digest, issue_token, machine_account, import_hash
from personal_pdf import generation_batches, retrieve_document, generate_cards, prepare_document
from scope_analyzer import Document,Page
from pdf_reader_quality import native_agrees
from pdf_bridge import submit

class AutomationTest(unittest.TestCase):
    def test_token_hash_and_scope(self):
        conn=MagicMock()
        owner=Account("alice","alice",True)
        token=issue_token(conn,owner)
        self.assertTrue(token.startswith("rf_pdf_"))
        self.assertEqual(conn.execute.call_args.args[1],("alice",digest(token)))
        conn.execute.reset_mock()
        self.assertIsNone(machine_account(conn,"Bearer other"))
        conn.execute.assert_not_called()
        conn.execute.return_value.fetchone.return_value={"username":"alice","user_id":"alice","key_saved":True}
        self.assertEqual(machine_account(conn,"Bearer "+token),owner)
        self.assertEqual(conn.execute.call_args.args[1],(digest(token),))
        self.assertNotEqual(import_hash("a","study","s","c","물리",20),import_hash("a","study","s","c","물리",30))

    def test_machine_route_uses_only_scoped_credentials(self):
        try:
            import api
        except ModuleNotFoundError as exc:
            if exc.name=="psycopg": self.skipTest("Local psycopg dependency unavailable")
            raise
        client=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
        api.app.dependency_overrides[api.require_account]=lambda:Account("browser","browser",True)
        self.addCleanup(api.app.dependency_overrides.clear)
        conn=MagicMock()
        machine=Account("alice","alice",True)
        with patch.object(api,"db_connect",return_value=nullcontext(conn)), \
             patch.object(api,"active_corpus",return_value="corpus"), \
             patch.object(scope_web,"machine_account",return_value=None) as auth:
            self.assertEqual(client.post("/api/import/pdf?confirmed=true",content=b"%PDF-test",headers={"Content-Type":"application/pdf"}).status_code,401)
            auth.return_value=machine
            self.assertEqual(client.post("/api/import/pdf",content=b"%PDF-test",headers={"Content-Type":"application/pdf"}).status_code,400)
            with patch.object(scope_web,"reserve_import",return_value=({"job_id":"a"*32,"filename":"doc.pdf","state":"ready","result":{"created":5}},False)), \
                 patch.object(scope_web,"run_direct_pdf") as run:
                r=client.post("/api/import/pdf?confirmed=true",content=b"%PDF-test",headers={"Content-Type":"application/pdf"})
                self.assertEqual(r.status_code,202,r.text)
                self.assertTrue(r.json()["replayed"])
                run.assert_not_called()
            with patch.object(scope_web,"get_import",return_value=None) as get:
                self.assertEqual(client.get("/api/import/jobs/"+"a"*32).status_code,404)
                self.assertEqual(get.call_args.args[1],"alice")

    def test_rag_retrieves_before_generation_and_rejects_unrelated_anchor(self):
        doc=Document("memory.pdf",3,[Page(i,f"Source page {i}: " + "address mapping protects process memory. "*30,True) for i in range(1,4)])
        chunks=prepare_document(doc,"alice","study","study","corpus","운영체제",20,"memory.pdf")[2]
        batches=generation_batches(chunks,20)
        self.assertEqual(len(batches),3)
        vec=np.zeros((3,1024),dtype=np.float32);vec[:,0]=1
        with patch("personal_pdf.vectorize",return_value=(vec,{"requests":1})) as embed:
            contexts,usage=retrieve_document(None,chunks,vec,batches,"운영체제")
        self.assertEqual(embed.call_args.args[2],"solar-embedding-2-query")
        for batch,context in zip(batches,contexts):
            self.assertEqual(len(context),2)
            self.assertFalse({c["chunk_id"] for c in batch}&{c["chunk_id"] for c in context})
        def model(client,model,prompt,payload,schema,**kwargs):
            self.assertTrue(payload["retrieval_context"])
            return {"items":[]},{}
        with patch("personal_pdf.call_json",side_effect=model):
            generate_cards(None,chunks,20,"study","corpus","gen","qa",[],retrieval=contexts)

    def test_native_comparison_detects_missing_text_and_changed_number(self):
        native="The given address is 4096. The logical memory page contains bytes and instructions and information."
        self.assertTrue(native_agrees(native,native))
        self.assertFalse(native_agrees(native,native.replace("4096","4097")))
        self.assertFalse(native_agrees(native,"The given address is 4096."))

    def test_bridge_upload_uses_binary_pdf_and_explicit_consent(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"lecture.pdf";p.write_bytes(b"%PDF-fixture")
            def handler(request):
                self.assertEqual(request.headers["authorization"],"Bearer example")
                self.assertEqual(request.url.params["confirmed"],"true")
                self.assertEqual(request.url.params["count"],"50")
                self.assertEqual(request.content,b"%PDF-fixture")
                return httpx.Response(202,json={"job_id":"a"*32,"state":"running"})
            with httpx.Client(base_url="https://example.test",transport=httpx.MockTransport(handler),headers={"Authorization":"Bearer example"}) as client:
                self.assertEqual(submit(client,p,"",50)["state"],"running")

if __name__=="__main__":
    unittest.main()
