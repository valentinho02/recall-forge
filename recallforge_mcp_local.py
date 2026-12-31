"""Local stdio MCP for Claude Desktop / compatible local MCP clients.

No file watcher. Only the user-selected PDF is read; Markdown is passed through
to the remote RecallForge MCP server. Store the dedicated token in a private
file (not in a shared config or Git).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

import httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from recallforge_mcp import Title, Markdown, Subject, Count, Confirmed, JobID, WRITE, READ, INSTRUCTIONS

MAX_PDF_BYTES=20*1024*1024
DEFAULT_URL="https://recallforge-study.duckdns.org"

def connection():
    url=os.environ.get("RECALLFORGE_URL",DEFAULT_URL).rstrip("/")
    parsed=urlsplit(url)
    if (parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment):
        raise ToolError("RECALLFORGE_URL must be an HTTPS origin.")
    token_path=Path(os.environ.get("RECALLFORGE_MCP_TOKEN_FILE","~/.recallforge/mcp-token")).expanduser()
    try:
        mode=token_path.stat().st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ToolError("연동 토큰 파일의 권한을 chmod 600으로 설정하세요.")
        token=token_path.read_text(encoding="utf-8").strip()
    except OSError:
        raise ToolError("연동 토큰 파일을 확인하세요.") from None
    if not re.fullmatch(r"rf_pdf_[A-Za-z0-9_-]{43}",token):
        raise ToolError("연동 토큰 형식이 올바르지 않습니다.")
    return url,{"Authorization":"Bearer "+token}

def allowed_pdf(path):
    try:
        root=Path(os.environ.get("RECALLFORGE_PDF_ROOT","~/Downloads")).expanduser().resolve(strict=True)
        file=Path(path).expanduser()
        if not file.is_absolute():
            raise ToolError("사용자가 지정한 PDF의 절대 경로가 필요합니다.")
        resolved=file.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved.suffix.lower()!=".pdf" or not resolved.is_file():
            raise ToolError("허용된 폴더의 PDF만 등록할 수 있습니다.")
        if not 0<resolved.stat().st_size<=MAX_PDF_BYTES:
            raise ToolError("PDF는 20MB 이하만 등록할 수 있습니다.")
        return resolved
    except OSError:
        raise ToolError("PDF 파일을 확인하세요.") from None

def http_client(headers=None,timeout=None,auth=None):
    return httpx.AsyncClient(headers=headers,timeout=timeout,auth=auth,follow_redirects=False,trust_env=False)

async def remote_call(name,args):
    url,headers=connection()
    try:
        async with streamablehttp_client(url+"/mcp",headers=headers,httpx_client_factory=http_client) as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                result=await session.call_tool(name,args)
        if result.isError:
            # Remote tool errors are sanitized by the service.
            raise ToolError("RecallForge 요청이 거절됐습니다. 동의·연동 토큰·작업 상태를 확인하세요.")
        if result.structuredContent is None:
            raise ToolError("RecallForge 응답 형식이 올바르지 않습니다.")
        return result.structuredContent
    except ToolError:
        raise
    except Exception:
        raise ToolError("MCP 서버에 연결하지 못했습니다. 주소·토큰·서버 상태를 확인하세요.") from None

server=FastMCP("RecallForge",instructions=INSTRUCTIONS,log_level="WARNING")

@server.tool(annotations=WRITE,structured_output=True)
async def generate_questions(title: Title, markdown: Markdown, subject: Subject="",
                             count: Count=30, confirmed: Confirmed=False) -> dict[str, object]:
    """Register original study Markdown in RecallForge. Ask the user to approve Upstage charges
    and data transmission before setting confirmed=true. Return job_id; check get_progress."""
    if not confirmed:
        raise ToolError("사용자 동의가 필요합니다.")
    return await remote_call("generate_questions",dict(title=title,markdown=markdown,
        subject=subject,count=count,confirmed=confirmed))

@server.tool(annotations=READ,structured_output=True)
async def get_progress(job_id: JobID) -> dict[str, object]:
    """Check progress and the actual number of saved private questions."""
    return await remote_call("get_progress",{"job_id":job_id})

@server.tool(annotations=WRITE,structured_output=True)
async def import_pdf(file_path: str, subject: Subject="", count: Count=30,
                     confirmed: Confirmed=False) -> dict[str, object]:
    """Upload only a local PDF explicitly selected by the user, inside the authorized
    folder (default ~/Downloads). Obtain explicit permission for file transfer and
    Upstage charges. Never infer a path or search unrelated files. Return job_id."""
    if not confirmed:
        raise ToolError("사용자 동의가 필요합니다.")
    url,headers=connection()
    file=allowed_pdf(file_path)
    try:
        with file.open("rb") as handle:
            data=handle.read(MAX_PDF_BYTES+1)
        if len(data)>MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
            raise ToolError("유효한 20MB 이하 PDF가 필요합니다.")
        async with http_client(headers=headers,timeout=90) as client:
            response=await client.post(url+"/api/import/pdf",
                params={"filename":file.name,"subject":subject,"count":count,"confirmed":"true"},
                content=data,headers={"Content-Type":"application/pdf"})
        if response.status_code!=202:
            raise ToolError(f"PDF 등록이 거절됐습니다 (HTTP {response.status_code}).")
        return response.json()
    except ToolError:
        raise
    except Exception:
        raise ToolError("PDF 전송에 실패했습니다. 서버 상태를 확인하세요.") from None

if __name__=="__main__":
    server.run(transport="stdio")
