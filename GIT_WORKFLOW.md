# RecallForge Git 작업 방법 (VS Code)
 
## 1. Mac에서 최신 버전 열기
기존 프로젝트를 삭제하거나 다시 압축 해제할 필요가 없습니다.
VS Code 통합 터미널에서 실행하세요.

```bash
cd ~/Desktop/recall-forge-release
git status
git switch release/pwa-v2
git pull --ff-only origin release/pwa-v2
code .
```

새 컴퓨터에서만, 동일 이름의 폴더가 없을 때 아래 명령으로 최초 복제합니다.

```bash
cd ~/Desktop
git clone --branch release/pwa-v2 https://github.com/valentinho02/recall-forge.git recall-forge-release
cd recall-forge-release
code .
```

## 2. 직접 수정한 코드를 GitHub에 올리기

배포 브랜치는 `release/pwa-v2`로 유지하며 기본 브랜치 `main`에도 검수된 이력을 반영합니다.
배포 브랜치의 CI가 성공하면 아래처럼 기본 브랜치를 fast-forward 합니다(두 브랜치가 분기한 경우 중단하고 PR로 해결).
```bash
git fetch origin
git push origin origin/release/pwa-v2:main
```
`--force`는 사용하지 않습니다. GitHub 기본 브랜치에서 이력을 볼 수 있습니다.


먼저 수정 내역을 검토하고, 실제 변경한 소스 파일만 선택적으로 추가합니다.

```bash
git status --short
git diff
git add -p
git diff --cached
git commit -m "Describe your change"
git push origin release/pwa-v2
```

새 파일은 `git add -- filename`으로 개별 추가할 수 있습니다.
`.env.production`, `.env`, API 키, master.key, PEM 파일, 개인 PDF, DB 백업은 절대로 커밋하지 않습니다.
작업 중 충돌이 발생하면 강제 push/reset 대신 변경사항을 먼저 확인하세요.

## 3. 서버에서 최신 코드 배포 (Lightsail SSH)
Mac이 아니라 Ubuntu 서버의 터미널에서 실행합니다.
 
```bash
cd ~/recall-forge
git status --short
git switch release/pwa-v2
git pull --ff-only origin release/pwa-v2
sudo docker compose --env-file .env.production -f compose.production.yml up -d --build
sudo docker compose --env-file .env.production -f compose.production.yml ps
curl -fsS https://recallforge-study.duckdns.org/healthz
```

서버의 로컬 변경 사항이 있거나 pull이 실패했다면 중지하고 확인하세요.
기존 DB 볼륨과 암호화 키를 유지하세요. `docker compose down -v`는 사용하지 마세요.
배포 전 GitHub Actions 성공 여부를 확인하고 운영 DB 백업을 보관하세요.

## 4. 배포 후 확인
- 브라우저 새로고침 후 학습 통계에서 정답률 초기화 확인 (실제 초기화는 본인 선택).
- PDF 자동 출제에서 인식, 문제 생성·검수, 저장 단계의 진행률 확인.
- 완료된 작업량을 단계별 가중치로 나타낸 예상 진행률이며, 남은 시간과 동일하지 않습니다.
- 새로고침 시 같은 탭에서 진행 중 작업을 다시 조회합니다. 서버 재시작 시 진행 상태는 사라질 수 있습니다.

## 5. 외부 PDF 자동 출제 업데이트 배포

Mac에서 위 1번 명령으로 최신 코드를 받습니다. Lightsail에서 기존 DB 백업을 확인하고 브랜치를 pull한 뒤, API와 HTTPS 프록시를 함께 재생성해야 합니다(새 PDF 업로드 경로의 본문 한도 반영).

```bash
cd ~/recall-forge
git status --short
git pull --ff-only origin release/pwa-v2
sudo docker compose --env-file .env.production -f compose.production.yml up -d --build --force-recreate app proxy
sudo docker compose --env-file .env.production -f compose.production.yml ps
curl --retry 6 --retry-delay 5 --retry-all-errors -fsS https://recallforge-study.duckdns.org/healthz
```

계정 설정에서 PDF 연동 토큰을 발급받습니다. 토큰을 저장소나 AI 채팅에 입력하지 않습니다. 사용법은 README_RELEASE.md의 외부 PDF 자동 등록 절을 참고하세요.

## MCP 연동
MCP 설정 및 안전한 토큰 입력, Claude/로컬 MCP 클라이언트 사용법은 [MCP_SETUP.md](MCP_SETUP.md)를 참고하세요.
