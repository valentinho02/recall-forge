# RecallForge 1.0 RC — 개인화 빈칸 복습

변리사 학습 자료의 범위를 PDF에서 추출하고, 기존 PostgreSQL/pgvector 자료집을 검색해 빈칸 문제를 생성한다. Upstage의 의미 기반 채점과 FSRS 복습 주기를 결합한 모바일 우선 웹앱이다.

## 로컬 기존 사용자 업그레이드

기존 DB와 사용자 키를 유지한다. 개인별 검수와 학습 이력은 사용자, 모드, 문제 fingerprint 단위로 분리한다. 기존 데이터베이스는 삭제하지 않는다. 업데이트 전 PostgreSQL 백업과 현재 마스터 키 백업을 보관한다.

1. 기존 프로젝트와 다른 디렉터리에 이 브랜치를 clone한다. 기존 파일과 충돌하는 것을 피한다.
2. 원래 사용하던 virtualenv를 활성화하거나 Python 3.12 가상환경을 만든다.
3. 기존 DATABASE_URL/환경 파일을 **로컬에서만** 연결한다. GitHub에 키나 자료를 올리지 않는다.
4. 실행:

```bash
python -m pip install -r requirements.txt
python bootstrap.py
export RECALLFORGE_MODE=test
python -m uvicorn api:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

http://127.0.0.1:8000 접속. 계정을 아직 연결하지 않은 경우 CLI에서 `python accounts.py adopt --legacy-user inho --username inho` (이미 연결한 계정에는 재실행하지 않음). 새 계정은 `python accounts.py create --username 사용자아이디`. 로그인 상태에서 API 키를 설정한다. 사용자 키는 비밀정보이며 채팅이나 GitHub에 붙여넣지 않는다.

## 사용 흐름

- PDF 업로드: 최대 20MB, 최대 10페이지, 범위 분석 최대 4 Chat 호출. 읽을 수 없는 스캔/수식은 자동 추측하지 않는다.
- 범위 선택: 분석된 주제 중 최대 5개. 부분 분석은 누락 경고를 확인해야 한다.
- RAG: 주제/검색 쿼리 재작성 → Upstage 임베딩 → 과목 제한 pgvector 검색 → 근거 검증 → 문제 생성 및 독립 검수. 업로드한 PDF는 출제 범위이며 정답의 사실 근거는 관리자 자료집이다.
- 새 개인 문제는 draft다. study 모드에서 "내 문제 검수"를 통해 원문·정답을 확인한 후 승인해야 복습할 수 있다. 승인/제외는 본인, 현재 모드, 현재 문항 버전에만 적용되며 전역 문제 상태를 바꾸지 않는다.
- 취약 개념에서 추가 출제를 누르면 학습 기록이 충분한 공유 문항 또는 PDF 범위 개인 문항을 자동 선택해 변형 문제를 최대 1개 만든다. 사용자 확인 없는 유료 백그라운드 요청은 없다.
- 복습: 답 의미 채점, FSRS, 불확실한 채점은 기록하지 않음. 자유 복습은 복습 일정에 영향을 주지 않는다.
- test 모드와 study 모드의 기록·배정·승인은 분리된다. 실제 학습은 `RECALLFORGE_MODE=study`로 서버를 재시작한다.
- 자연과학: 원문 수식의 유니코드 첨자·기호를 보존한다. 깨진 문자/불균형 괄호는 출제 후보에서 제외한다. OCR이 깨진 수식을 자동 복원하지 않으며, 관리자 자료집을 원문과 대조해 정제해야 한다. 모델 품질 점수는 사실 검증을 대신하지 않는다.

## PWA 설치

HTTPS로 배포한 뒤 모바일 브라우저에서 홈 화면에 추가한다. 앱 manifest, 아이콘, service worker를 포함한다. 오프라인 시 연결 안내만 제공하며 PDF·답안·API 응답·계정 키는 service worker 캐시에 저장하지 않는다. 실제 휴대폰 및 iOS/Android 설치는 배포 후 검수해야 한다.

## 배포 준비 (아직 실행하지 않음)

`compose.production.yml`은 PostgreSQL+pgvector, FastAPI 단일 worker, Caddy TLS reverse proxy를 정의한다. DB와 앱 포트는 호스트에 공개하지 않는다. production 모드는 HTTPS 정확한 출처, Secure/HttpOnly 쿠키, 키 암호화, 초대 전용 계정 생성, API 비용 호출 동시성 제한을 적용한다.

- 실제 도메인과 DNS, HTTPS 가능한 호스트, 방화벽, 데이터 백업 및 복구 계획이 필요하다.
- `.env.production.example`을 **Git에 없는** `.env.production`으로 복사하고 안전하게 비밀 값을 설정한다. POSTGRES_PASSWORD는 URL-safe 난수. 마스터 키를 데이터베이스와 별도로 백업한다. 기존 DB를 이전할 경우 마스터 키도 동일해야 사용자의 API 키를 복호화할 수 있다.
- 허가된 원본 PDF/정제 자료 및 기존 벡터 DB는 별도의 안전한 경로로 이전한다. Git에 있는 원본 자료를 이미지에 포함하지 않는다.
- 관리자 자료집이 없으면 학습 API가 정상 출제할 수 없다. 기존 환경에서 `pg_dump`와 복원 검증을 거치고, 신규 코퍼스는 기존 `vector_store.py ingest` 절차로 준비한다.
- 배포 시점에 아래 구성의 실제 Docker 빌드, Caddy 설정 검증, DB 복원, HTTPS, 실제 키 및 모바일 동작을 확인한 뒤 사용자에게 제공한다.

```bash
docker compose --env-file .env.production -f compose.production.yml config --quiet
docker compose --env-file .env.production -f compose.production.yml up -d --build
```

공개 회원가입은 기본 비활성화. 관리자 계정 생성/비밀번호 재설정은 app 컨테이너에서 `python accounts.py create --username ...`, `python accounts.py reset-password --username ...`로 수행한다. 실제 서비스 전 이용자에게 PDF 및 답변이 Upstage로 전송되는 점을 안내한다. 다중 worker/다중 서버, 대규모 공개 가입, 장애 복구 자동화, 법령 최신성 검증, OCR 복원 기능은 이번 RC 범위 밖이다.

## 검수

```bash
python -m unittest discover -s tests -v
node --check web/app.js
node --check web/sw.js
```

일반 테스트는 API를 모의 호출하고 데이터베이스를 변경하지 않는다. PostgreSQL 통합 검증은 별도의 **폐기 가능한** `recallforge_ci` DB URL을 RECALLFORGE_INTEGRATION_DB_URL로 설정할 때만 실행된다. 실제 pgvector, 계정 격리, 개인 검수, 의미 채점 mock, FSRS, 재접속/중복 요청 처리를 확인한다. CI는 외부 Upstage 호출 없이 실행하도록 구성했다. 모바일 UI 테스트는 GitHub Actions에서 Playwright Chromium으로 실행하도록 준비했다.

실제 Upstage 키를 사용한 전체 파이프라인, Docker 배포 및 모바일 기기 설치는 배포 전 최종 확인이 필요하다. 이 릴리스는 기존 자료집을 유지한다. 공개 저장소에는 비공개 원본 및 자격증명을 담지 말고, 이미 추적된 파일은 .gitignore 추가만으로 비공개가 되지 않는다는 점을 확인한다.

### 복습 과목이 표시되지 않을 때

홈과 복습 선택에는 활성 벡터 자료집의 모든 과목이 표시된다. 자료 청크 수와 실제 복습 가능한 문제 수는 별도다. 문제 미생성, 공용 문제 승인 필요, 내 문제 검수 필요, 원문 검수 필요를 구분한다. 복습 가능한 문제는 기존 검수·개인 배정·모드 조건을 모두 충족해야 하며, 복습 기한이 남은 카드는 자유 복습으로만 풀 수 있다. 화면에서 PDF 문제 생성 또는 개인 문항 검수로 이동할 수 있다. 공용 draft는 관리자가 원문을 확인하고 기존 question_generator.py review --approve 흐름으로 승인한다. 과목의 표시 자체를 위해 유료 API를 호출하지 않는다.

### 채점 요청이 실패할 때

Upstage 인증 오류(401/403)는 앱 로그인이나 PostgreSQL 오류와 구분한다. 설정에서 본인의 유효한 Upstage API 키를 다시 저장하고, 복습으로 돌아가 기존 답안을 재제출한다. 저장 완료는 키의 인증 성공을 뜻하지 않으며, 실제 채점 성공 시 연결 확인 상태를 표시한다. 인증 거부 시 복습 횟수는 증가하지 않는다. 한도 초과 또는 연결 문제는 별도로 표시한다. 불확실한 전송 오류에서 재시도할 때는 같은 답안과 요청 ID를 유지해 이미 저장된 복습의 중복 기록을 방지한다. 유료 요청을 자동 재시도하지 않는다. 채점 결과 및 세션 횟수는 응답 직후 표시하며, 대시보드 동기화 오류가 있어도 결과를 잃지 않는다.

### 자연과학 수식 표시

브라우저에서 원문 텍스트를 HTML 이스케이프한 후 일부 TeX 표기(첨자, 지수, 분수, 제곱근, 벡터, 합, 그리스 문자)와 명시적인 수식을 네이티브 MathML로 표시한다. 원문/문제/모범답안/채점 요청/DB fingerprint는 변경하지 않는다. 물리·화학·생물·지구과학에서 일반적인 식을 인식하며, 추측이 필요한 표기와 지원하지 않는 TeX는 원문을 유지한다. 완전한 LaTeX 구현이나 손상된 PDF의 수식 복원은 아니다. 외부 스크립트·추가 유료 호출 없이 작동하며, 긴 식은 모바일에서 해당 식 안에서만 가로 스크롤할 수 있다. `node tests/math_render.cjs` 및 모바일 복습 브라우저 테스트에서 검증한다.

### 과목별 원문 품질 검수 (누적 2차)

동일한 원본 학습 자료 버전(408 청크)에 대해 원본 PDF 페이지와 대조한 49개 검수 필요 청크의 **일부 구간**을 복원하고, 8개 과목의 누적 83개 검수 문항 초안을 준비했다. 1차 26개 문항을 유지한 확장 팩이다. 과목별 수는 민법 7, 특허법 7, 상표법 5, 디자인보호법 7, 물리 12, 화학 12, 생물 20, 지구과학 13이다. 안전한 구간을 가진 청크는 153 → 202개로 늘었고, 201개의 검토 필요 청크는 아직 검수 구간이 없으며 별도로 5개 비플래그 청크도 출제에서 제외된다. 나머지 부분까지 모두 검수하거나 법령의 최신성·과학적 사실을 독립적으로 보증한 것은 아니다.

팩에는 PDF나 원문 텍스트가 들어 있지 않으며 활성 corpus ID, 청크/근거 해시, 문자 범위, 정답 범위 및 띄어쓰기 위치만 담는다. 원문·벡터를 바꾸지 않아 재임베딩이나 기존 학습 이력 초기화가 필요 없다.

서버를 끈 상태에서 기존 DB 환경과 컨테이너가 준비되면:

```bash
python quality_improvement.py preview
python quality_improvement.py apply --execute
python question_generator.py stats
```

preview와 apply는 Upstage를 호출하지 않는다. apply는 단일 트랜잭션으로 정확한 원문 구간을 metadata에 추가하고 중복되지 않는 공용 draft를 저장한다. 이미 있는 질문/상태/개인 기록은 수정하지 않는다. 다른 자료 버전 또는 원문 해시 불일치 시 중단한다. 동일 팩 재실행 시 중복 저장하지 않는다. v1 팩에서 v2 팩으로 안전한 검수 범위의 상위집합을 적용할 수 있다. 다른 팩이나 잘못된 메타데이터를 자동 덮어쓰지 않는다. 동일 코퍼스 재-ingest로 검수 metadata가 초기화된 경우 재적용할 수 있다. 오프라인 검증은 원본 청크 JSON이 있을 때 `python quality_improvement.py audit --input /path/to/chunked_data.json`으로 가능하다.

기존 검토 필요 플래그는 남으며 그 중 검수된 구간만 출제 가능하다. stats의 `auto_quiz_candidates`는 원래 플래그 기준이고 `curated_chunks`는 검수 범위를 추가한 청크 수다(검토 필요 청크와 중복). 정확한 사용 가능 범위는 Python 검증에서 결정된다. 검색 임베딩은 청크 전체를 그대로 사용하되 생성·채점은 검수된 원문에만 근거한다. 채점/복습에서 사전 검증에 실패한 기존 문항은 출제되지 않으며 과거 기록은 삭제하지 않는다. preview의 excluded_existing_questions에서 적용 후 예상 실패 사유를 확인한다. `preview --show-pending`은 아직 안전한 구간이 없는 청크의 페이지, 과목, 사유를 보여준다(부분 검수 청크의 미검수 부분은 여전히 제외).

민법 해설의 명시적으로 부정된 인용 법리, 근거 없는 '위 규정' 지시어, 자연과학의 불완전한 분수/제곱근/첨자와 잘린 수치 등을 추가 차단했다. 검수 범위 내 문장은 전체가 evidence가 되어야 한다. 과목별 프롬프트는 조건, 예외, 물리량, 화학종, 세포 내 위치 및 지질 선후관계를 보존하도록 개선했다. 완전한 의미 검증, OCR 복구, 법령 최신성 판단을 보장하지 않는다.

#### 실제 study 모드로 승격

원문 검수를 한 문항도 자동 승인하지 않는다. 담당자가 원문 및 법령/시험 기준, 답안 적합성을 확인한 뒤 개별 승인 명령 또는 다음 일괄 승인 명령을 실행할 수 있다.

```bash
python quality_improvement.py preview --subject 화학 --show
# 위 문항 확인, test 모드에서 직접 풀어본 뒤:
python quality_improvement.py approve --subject 화학 --execute
# 전체 과목을 확인한 경우에만:
python quality_improvement.py approve --execute
```

일괄 승인은 검수 팩에서 나온 정확한 공용 문항(draft, 원문·정답·생성 모델·fingerprint 일치 및 현재 원문 사전 검증 통과)만 대상으로 한다. 이미 승인/거절된 문항, 개인 문항, 다른 AI 생성 문항, 변경된 문항은 건드리지 않는다. `approval_states`에서 ready, already_approved, rejected, not_applied, different_or_personal, source_preflight_failed 수를 확인한다. 승인 후 `approved_now` 확인. 기존 중복 문항은 개별 검수한다. 기존 복습 기록 및 FSRS 상태는 그대로 유지된다. test 모드 인계 후 실제 이용 시 `RECALLFORGE_MODE=study`로 서버를 재시작한다.

#### Upstage 의미 채점 비교 (28개 고정 케이스)

```bash
python quality_benchmark.py plan
python quality_benchmark.py run --subject 화학 --execute --max-calls 3
# 전체 비교를 원할 때만 (최대 28회 유료 호출):
python quality_benchmark.py run --execute --max-calls 28
```

과목별 정답·동의 표현·오답, 일부 복합 정답의 부분정답, 지시문 주입 답안을 비교한다. plan은 호출하지 않으며 run은 기존 환경변수의 UPSTAGE_API_KEY를 사용하여 원문 구간과 합성 테스트 답안을 전송한다. API 호출 실패 시 중단하고 자동 재시도하지 않는다. 모델·혼동행렬·불일치·보고된 토큰 수 등을 출력하며 학습 기록을 저장하지 않는다. 호출 예산이 부족하면 실행 전 중단한다. pass는 28개 고정 테스트 전체 일치 여부이지 모델 정확도의 일반적 보증이 아니다. 사용자 실제 키를 이용한 모델 평가, 전문적인 문항 내용 감수 및 실제 모바일 설치는 여전히 배포 전 확인이 필요하다.

## v2: 개인 PDF 자동 출제

- PDF 화면에서 파일, 최대 10쪽, 과목(선택), 문제 수(1~5)를 지정해 **PDF에서 자동 출제**를 선택한다. 기존 **범위 분석**은 8개 변리사 과목의 공유 자료 검색을 유지한다.
- 일반 PDF는 선택 페이지의 텍스트에서 직접 근거를 선택하고 빈칸을 만든다. 사용자가 지정하지 않은 과목은 Chat API로 분류한다. 원문 검증, 중복 검사, 별도 품질 평가(90점 이상, 사람 검수 불필요) 및 최종 검증을 통과한 문제만 개인 승인되어 복습에 나타난다. 문제 수는 상한이며 보장값이 아니다.
- 원본 파일은 요청 후 폐기하고, 추출 텍스트·임베딩·출처·개인 승인 정보를 PostgreSQL에 보존한다. 개인 청크는 소유 계정만 검색하며 공유 자료 검색에서 제외된다. 취약 문제 검색도 같은 개인 문서로 제한된다. 개인 원문은 공유 활성 corpus에 연결되므로 공유 corpus 교체 전 데이터 이관이 필요하다.
- 최대 20MB, 10쪽, 30,000자, 32청크, Chat 최대 11회, 임베딩 최대 2회(정상 요청, SDK 재시도 별도). 동일 계정/모드/범위/과목/문제 수의 동일 본문은 저장 결과를 재사용한다. 별도 API 키로 실제 문서 기반 검수 품질을 확인한다. 이미지 전용 PDF의 OCR은 이 릴리스에서 자동 수행하지 않는다.
- 기존 DB를 제거하지 말고 배포 전 pg_dump로 백업한다. bootstrap은 private_owner 컬럼과 개인 PDF 실행 이력 테이블을 추가하는 방식이다. 개인 자료는 서버에 저장되며, 문서 전체 삭제 UI는 후속 기능이다.
