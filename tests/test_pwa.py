import json
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
import api

ROOT=Path(__file__).resolve().parents[1]/"web"
class PWA(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(api.app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50000))
    def test_install_assets(self):
        r=self.client.get("/manifest.webmanifest")
        self.assertEqual(r.status_code,200)
        m=r.json()
        self.assertEqual(m["start_url"],"/")
        self.assertEqual(m["display"],"standalone")
        for icon in m["icons"]:
            self.assertEqual(self.client.get(icon["src"]).status_code,200)
        self.assertIn("manifest.webmanifest", self.client.get("/").text)
        html=self.client.get("/").text
        self.assertIn('src="math.js"',html)
        self.assertIn('src="install.js"',html)
        self.assertIn('src="alarm.js"',html)
        self.assertIn("no-cache",self.client.get("/alarm.js").headers["cache-control"])
        self.assertIn('viewport-fit=cover',html)
        self.assertIn('id="installDialog"',html)
        self.assertIn('data-nav="personal"',html)
        install=self.client.get("/install.js")
        self.assertEqual(install.status_code,200)
        self.assertIn("no-cache",install.headers["cache-control"])
        math=self.client.get("/math.js")
        self.assertEqual(math.status_code,200)
        self.assertIn("no-cache",math.headers["cache-control"])
        self.assertIn("no-cache",self.client.get("/sw.js").headers["cache-control"])
    def test_offline_page_and_header(self):
        r=self.client.get("/offline.html")
        self.assertEqual(r.status_code,200)
        self.assertIn("인터넷 연결",r.text)
        self.assertIn("Content-Security-Policy",r.headers)
    def test_cross_site_still_rejected(self):
        self.assertEqual(self.client.post("/api/personal/weak",json={"confirmed":True},
                             headers={"Origin":"https://other.example"}).status_code,403)
if __name__=="__main__":
    unittest.main()
