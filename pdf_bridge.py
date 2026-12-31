"""Send a generated PDF to RecallForge without sharing an account password or Upstage key.

Use send from a custom Claude/OpenAI document generator after saving its output.
Use watch for PDFs downloaded by the browser into a dedicated folder.
"""
from __future__ import annotations
import argparse
import getpass
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

import httpx

MAX_BYTES=20*1024*1024


def submit(client, path, subject, count):
    if not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("PDF must be nonempty and no larger than 20 MB.")
    data=path.read_bytes()
    if not 0 < len(data) <= MAX_BYTES or b"%PDF-" not in data[:1024]:
        raise ValueError("Invalid PDF.")
    params={"filename":path.name[:150],"subject":subject,"count":count,"confirmed":"true"}
    for _ in range(120):
        response=client.post("/api/import/pdf",params=params,headers={"Content-Type":"application/pdf"},content=data)
        if response.status_code==409 and "다른 분석 또는 채점" in response.text:
            time.sleep(5)
            continue
        response.raise_for_status()
        return response.json()
    raise RuntimeError("Server busy. Try again later.")


def wait(client, job):
    while job["state"]=="running":
        time.sleep(3)
        response=client.get("/api/import/jobs/"+job["job_id"])
        response.raise_for_status()
        job=response.json()
        print(f'{job.get("filename","PDF")}: {job.get("progress_percent",0)}%',flush=True)
    if job["state"]!="ready":
        raise RuntimeError(job.get("message","Import failed; check RecallForge before retrying."))
    result=job["result"]
    print(f'{result.get("subject","PDF")}: {result["created"]}/{result["requested"]} questions registered.',flush=True)
    for warning in result.get("warnings",[]):
        print(warning,flush=True)
    return result


def send(client,path,subject,count):
    print(f"Uploading {path.name}",flush=True)
    return wait(client,submit(client,path,subject,count))


def watch(client,folder,subject,count):
    """Only the chosen folder, no recursive scan, wait for stable file size/mtime."""
    if not folder.is_dir():
        raise ValueError("Choose an existing dedicated PDF folder.")
    seen={}
    handled={}
    print(f"Watching {folder}. Existing and new PDFs here will be imported. Ctrl+C stops.",flush=True)
    while True:
        present={}
        for path in sorted(folder.iterdir()):
            if path.suffix.lower()!=".pdf" or path.is_symlink() or not path.is_file():
                continue
            try:
                info=path.stat()
                stamp=(info.st_size,info.st_mtime_ns)
            except OSError:
                continue
            present[path]=stamp
            if seen.get(path)!=stamp or handled.get(path)==stamp:
                continue
            # Do not silently retry ambiguous failure. Server has durable receipts
            # keyed by the exact bytes and settings if this watcher is restarted.
            handled[path]=stamp
            try:
                send(client,path,subject,count)
            except (httpx.HTTPError,ValueError,RuntimeError,OSError) as exc:
                print(f"{path.name}: {type(exc).__name__}; check import history before retrying.",file=sys.stderr,flush=True)
                if isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code in (401,403):
                    raise
        seen=present
        handled={p:s for p,s in handled.items() if p in present}
        time.sleep(3)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("send","watch"))
    parser.add_argument("path",type=Path)
    parser.add_argument("--url",default="https://recallforge-study.duckdns.org")
    parser.add_argument("--subject",default="")
    parser.add_argument("--count",type=int,default=50,choices=range(1,101),metavar="1-100")
    parser.add_argument("--confirm",action="store_true",help="Consent to sending PDFs to Upstage and paying API costs")
    args=parser.parse_args()
    u=urlsplit(args.url)
    if (u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment):
        parser.error("Use the exact HTTPS origin of your RecallForge server.")
    if not args.confirm:
        parser.error("Explicit --confirm required for PDF upload and paid API processing.")
    token=os.environ.get("RECALLFORGE_PDF_TOKEN") or getpass.getpass("RecallForge PDF import token: ")
    if not token.startswith("rf_pdf_"):
        parser.error("Invalid token. Create one in RecallForge account settings.")
    with httpx.Client(base_url=args.url.rstrip("/"),headers={"Authorization":"Bearer "+token},
                      timeout=60,follow_redirects=False,trust_env=False) as client:
        try:
            if args.command=="send":
                send(client,args.path,args.subject,args.count)
            else:
                watch(client,args.path,args.subject,args.count)
        except KeyboardInterrupt:
            print("\nStopped. Already accepted imports may still be running.")
        except (httpx.HTTPError,ValueError,RuntimeError,OSError) as exc:
            print(f"Import not confirmed: {type(exc).__name__}. Check RecallForge import history.",file=sys.stderr)
            return 1
    return 0

if __name__=="__main__":
    raise SystemExit(main())
