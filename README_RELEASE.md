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
