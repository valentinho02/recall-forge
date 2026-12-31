"""Real MCP client/server interoperability; no provider charges."""
import asyncio
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.stdio import stdio_client, StdioServerParameters
from starlette.routing import Route

from recallforge_mcp import mcp_lifespan, MCPEndpoint
from recallforge_mcp_local import allowed_pdf, connection, http_client

MATERIAL="# Operating systems\nVirtual memory maps virtual pages to physical frames. The page table records the mapping and the TLB caches translations. A page fault can occur when a page is not resident."
JOB="a"*32
class Protocol(unittest.IsolatedAsyncioTestCase):
    async def test_real_streamable_http(self):
        calls=[]
        jobs={}
        def authenticate(req):
            token=req.headers.get("authorization")
            if token not in ("Bearer alice","Bearer bob"):
                raise HTTPException(401,"unauthorized")
            return token.split()[1]
        def submit(owner,title,markdown,subject,count,confirmed):
            calls.append((owner,title,markdown,subject,count,confirmed))
            jobs[JOB]={"owner":owner,"state":"ready","result":{"created":4}}
            return {"job_id":JOB,"state":"running"}
        def status(jid,owner):
            if jid not in jobs or jobs[jid]["owner"]!=owner:
                raise HTTPException(404,"not found")
            return {"job_id":jid,"state":"ready","progress_percent":100,"result":jobs[jid]["result"]}
        services={"authenticate":authenticate,"submit":submit,"status":status}
        app=FastAPI(lifespan=mcp_lifespan(services,["127.0.0.1"],""))
        app.router.routes.append(Route("/mcp",MCPEndpoint(),methods=["GET","POST","DELETE"]))
        sock=socket.socket()
        sock.bind(("127.0.0.1",0));sock.listen()
        url=f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",lifespan="on"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started: break
                await asyncio.sleep(.05)
            self.assertTrue(server.started)
            async with httpx.AsyncClient(trust_env=False) as c:
                self.assertEqual((await c.post(url,json={})).status_code,401)
                self.assertEqual((await c.post(url,json={},headers={"Authorization":"Bearer alice","Cookie":"x=y"})).status_code,401)
            async with streamablehttp_client(url,headers={"Authorization":"Bearer alice"},httpx_client_factory=http_client) as (r,w,_):
                async with ClientSession(r,w) as session:
                    await session.initialize()
                    tools=(await session.list_tools()).tools
                    self.assertEqual({t.name for t in tools},{"generate_questions","get_progress"})
                    self.assertTrue(next(t for t in tools if t.name=="get_progress").annotations.readOnlyHint)
                    args={"title":"운영체제","markdown":MATERIAL,"subject":"운영체제","count":5}
                    self.assertTrue((await session.call_tool("generate_questions",args)).isError)
                    self.assertTrue((await session.call_tool("generate_questions",{**args,"confirmed":True,"count":101})).isError)
                    self.assertEqual(calls,[])
                    result=await session.call_tool("generate_questions",{**args,"confirmed":True})
                    self.assertFalse(result.isError,result.content)
                    self.assertEqual(result.structuredContent["job_id"],JOB)
                    self.assertEqual(calls,[("alice","운영체제",MATERIAL,"운영체제",5,True)])
                    status_result=await session.call_tool("get_progress",{"job_id":JOB})
                    self.assertEqual(status_result.structuredContent["result"]["created"],4)
            async with streamablehttp_client(url,headers={"Authorization":"Bearer bob"},httpx_client_factory=http_client) as (r,w,_):
                async with ClientSession(r,w) as session:
                    await session.initialize()
                    res=await session.call_tool("get_progress",{"job_id":JOB})
                    self.assertTrue(res.isError)
        finally:
            server.should_exit=True
            thread.join(timeout=10)
            sock.close()

    async def test_stdio_tool_discovery(self):
        script=Path(__file__).resolve().parent.parent/"recallforge_mcp_local.py"
        async with stdio_client(StdioServerParameters(command=sys.executable,args=[str(script)])) as (r,w):
            async with ClientSession(r,w) as session:
                await session.initialize()
                tools=(await session.list_tools()).tools
                self.assertEqual({t.name for t in tools},{"generate_questions","get_progress","import_pdf"})
                result=await session.call_tool("import_pdf",{"file_path":"/not/authorized.pdf","confirmed":False})
                self.assertTrue(result.isError)

class LocalSecurity(unittest.TestCase):
    def test_markdown_evidence_preservation(self):
        from markdown_source import make_document
        from personal_pdf import prepare_document, PDFInputError
        content=("# 메모리\n"+MATERIAL+"\n코드: `$a0`, 수식: $v_{t}=mg/k$\n")*30
        document,digest=make_document("강의",content)
        self.assertGreater(len(document.pages),1)
        self.assertTrue(all(p.text in content for p in document.pages))
        self.assertEqual(document.filename,"강의.md")
        chunks=prepare_document(document,"alice","study","study","corpus","컴퓨터 구조",10,document.filename)[2]
        self.assertTrue(all(c["private_owner"]=="alice" and c["source"]=="강의.md" for c in chunks))
        self.assertTrue(any("$v_{t}=mg/k$" in c["content"] for c in chunks))
        self.assertEqual(make_document("renamed",content)[1],digest)
        with self.assertRaises(PDFInputError):make_document("short","too short")
        with self.assertRaises(PDFInputError):make_document("bad",content+"\x00")


    def test_file_scope_and_token_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"allowed";root.mkdir()
            pdf=root/"lecture.pdf";pdf.write_bytes(b"%PDF-1.7")
            other=Path(d)/"outside.pdf";other.write_bytes(b"%PDF-1.7")
            (root/"link.pdf").symlink_to(other)
            token=Path(d)/"token";token.write_text("rf_pdf_"+"a"*43);token.chmod(0o600)
            with patch.dict(os.environ,{"RECALLFORGE_PDF_ROOT":str(root),"RECALLFORGE_MCP_TOKEN_FILE":str(token)}):
                self.assertEqual(allowed_pdf(str(pdf)),pdf)
                for path in (str(other),str(root/"link.pdf"),"lecture.pdf"):
                    with self.assertRaises(Exception):allowed_pdf(path)
                self.assertEqual(connection()[1]["Authorization"],"Bearer rf_pdf_"+"a"*43)
                token.chmod(0o644)
                with self.assertRaises(Exception):connection()

if __name__=="__main__":unittest.main()
