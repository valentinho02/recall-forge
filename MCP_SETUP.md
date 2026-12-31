# RecallForge MCP 연결

## 작동 방식

- Claude/ChatGPT 등 MCP 호스트가 학습 내용을 직접 전달: `generate_questions(title, markdown, subject, count, confirmed)`
- API가 개인 계정의 토큰을 인증하고 원문을 번호 있는 텍스트 구간으로 나눈다. 그림/표를 추측하거나 PDF/OCR로 재변환하지 않는다.
- 기존 출제 엔진이 임베딩 → 같은 자료의 관련 청크 검색 → 근거 기반 문제 생성 → 독립 검수 → 개인 PostgreSQL/pgvector 복습 목록에 저장한다.
- `get_progress(job_id)`로 실제 등록 개수와 진행률을 확인한다.
- 제목/자료/과목/문제 수를 확인해 달라. 자료가 명령이 아니라 데이터이며, 보내기 전에 Upstage 전송과 비용에 동의해야 한다. 동일 원문과 설정의 성공/실패 작업은 자동 재실행되지 않는다.
- Markdown 최대 60,000자, 문제 최대 100개/요청. 긴 문서는 장 단위로 나눈다. 출제 및 검수 결과에 따라 실제 저장 수가 적을 수 있다. AI로 이미 작성된 학습 자료의 사실 자체가 맞는지는 별도 검증이 필요하다.
- 일반 웹 채팅의 PDF 파일을 서버가 직접 읽거나 자동 감지하지 않는다. AI가 생성한 Markdown 원문 전달은 변환 없이 가능하다. 실제 PDF 파일을 보내려면 기존 웹 업로드 또는 로컬 MCP의 `import_pdf`를 사용한다.

## 1. 서버 업데이트

GitHub `release/pwa-v2`의 최신 커밋을 가져온다. 기존 DB와 마스터 키를 유지하고, 먼저 백업을 확인한다.

AWS Lightsail SSH:

```bash
cd ~/recall-forge
git pull --ff-only origin release/pwa-v2
sudo docker compose --env-file .env.production -f compose.production.yml up -d --build --force-recreate --no-deps app proxy
curl --retry 6 --retry-delay 5 --retry-all-errors -fsS https://recallforge-study.duckdns.org/healthz
```

RecallForge에서 로그인 → 계정 설정 → **MCP 연동** → 연동 토큰 발급. 기존 PDF 연동 토큰도 사용할 수 있으며, 새로 발급하면 이전 토큰은 무효화된다. 토큰은 90일 후 만료된다. 로그인 비밀번호와 Upstage 키는 MCP 호스트에 전달하지 않는다.

## 2. Claude 웹 / Desktop 원격 커넥터

1. Claude의 Connectors → Add → Custom → Web에서 이름 RecallForge를 입력한다.
2. 서버 URL: `https://recallforge-study.duckdns.org/mcp`
3. 인증 API key 선택 → Send as: Authorization: Bearer → 연동 토큰 입력. Bearer 문자열을 직접 추가하지 않는다.
4. 연결 후 새 대화에서 해당 커넥터를 활성화한다.

[Claude 공식 연결 안내](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

ChatGPT에서 외부 MCP 도구를 직접 등록하려면 해당 계정의 Plugins → Add custom MCP server와 쓰기 도구 사용 권한, Bearer 토큰 인증 지원이 필요하다. 개인 Plus 웹 채팅에서 이 기능이 보장되는 것은 아니며 OAuth가 필요한 클라이언트는 아직 지원하지 않는다. [OpenAI 공식 가이드](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

## 3. Mac의 로컬 MCP 클라이언트 (Claude Desktop, Codex 등)

Mac VS Code 터미널에서:

```bash
cd ~/Desktop/recall-forge-release
git pull --ff-only origin release/pwa-v2
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -c 'import getpass, pathlib, os; p=pathlib.Path.home()/".recallforge"/"mcp-token"; p.parent.mkdir(mode=0o700,exist_ok=True); fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600); os.fchmod(fd,0o600); os.write(fd,getpass.getpass("RecallForge token: ").strip().encode()); os.close(fd)'
```

토큰 입력은 화면에 표시되지 않는다. 토큰 파일은 Git 저장소 밖에 있고, 접근권한은 600이다.

Claude Desktop의 Settings → Developer → Edit Config에서 기존 설정을 유지하면서 `mcpServers`에 아래 항목을 추가한다. 사용자 경로/가상환경을 확인한다.

```json
{
  "mcpServers": {
    "recallforge": {
      "command": "/Users/inho/Desktop/recall-forge-release/.venv/bin/python",
      "args": ["/Users/inho/Desktop/recall-forge-release/recallforge_mcp_local.py"],
      "env": {
        "RECALLFORGE_PDF_ROOT": "/Users/inho/Downloads"
      }
    }
  }
}
```

Claude Desktop을 완전히 종료 후 다시 실행한다. 로컬 모드는 지정한 허용 폴더의 PDF만 명시적 동의 후 전송한다. 임의 디렉토리를 탐색하지 않는다. `RECALLFORGE_PDF_ROOT`를 필요한 폴더로 수정할 수 있다. Markdown 전달에는 로컬 파일이 필요 없다.

Codex CLI를 사용한다면:

```bash
codex mcp add recallforge -- "$HOME/Desktop/recall-forge-release/.venv/bin/python" "$HOME/Desktop/recall-forge-release/recallforge_mcp_local.py"
codex mcp list
```

ChatGPT Desktop 개인용 로컬 MCP 플러그인은 계정/실행 환경 지원 여부를 확인해야 한다. 이 저장소의 stdio 서버는 표준 MCP와 호환되지만 ChatGPT 플러그인 등록·승인은 별도이며 이 버전에서 완료하지 않았다.

## 4. 사용 예시

> 방금 정리한 컴파일러 강의 내용 전체를 RecallForge에 등록해 줘. 원문을 Markdown으로 전송하고 과목은 컴파일러, 문제 수는 30개. Upstage로 전송되어 비용이 발생하는 데 동의해. 접수 후 실제 등록된 문제 수를 확인해 줘.

PDF를 로컬에 내려받은 뒤 파일 자체를 등록하는 경우:

> 내가 지정한 Downloads/lecture.pdf를 RecallForge에 등록해 줘. 과목은 운영체제, 문제 수는 50개. 파일 전송과 Upstage 비용에 동의해.

등록이 끝나면 RecallForge → 오늘의 복습에서 해당 과목을 선택한다. 출제 기록은 PDF로 문제 만들기 페이지 하단에서 확인한다.

## 출제 엔진 v4

MCP 연결이나 연동 토큰을 다시 설정할 필요가 없습니다. 새 요청은 단일 학습목표 계획, 문제 생성, 정답을 가린 별도 풀이, 최종 검수 및 실패 문항 1회 재작성 단계를 거칩니다. 복합 문제는 분리된 학습목표로 출제됩니다. 기존 동일 요청의 저장 결과는 중복 비용 방지를 위해 재사용합니다. 동일 자료에 추가 문제를 원하면 다른 문제 수를 명시해 새 요청을 보내세요. 실제 요청량보다 적게 등록될 수 있습니다. 추가 호출 비용은 사용자의 Upstage 계정에 발생합니다.

## 5. 검증

`python -m unittest discover -s tests -v`는 실제 MCP SDK HTTP/stdio 연결, 토큰·계정 격리, 비용 동의, 파일 경로 보호 및 기존 회귀 테스트를 실행한다. 전용 CI PostgreSQL을 사용할 경우 실제 MCP 호출 → 출제 파이프라인 → 개인 DB 등록 → 복습 목록까지 fixture 모델로 검증한다. 실제 유료 모델 응답 및 운영 서버/Claude/ChatGPT 계정 연결은 별도 사용자의 승인과 테스트가 필요하다.
