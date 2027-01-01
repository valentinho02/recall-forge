# RecallForge iPhone 네이티브 기상 알람

기존 웹/PWA에서 앱이 닫혀 있을 때 소리가 나지 않는 문제를 해결하기 위한 **iOS 26 이상 전용 앱**입니다. 기존 FastAPI 서버, 로그인, 문제 은행, 키워드 채점 및 반복 학습을 그대로 사용하면서 AlarmKit으로 iPhone의 시스템 알람 데몬에 직접 등록합니다. 단순 Web Push나 백그라운드 타이머가 아닙니다.

## Mac과 iPhone에서 설치하기

1. 기존 AWS SSH에서 서버 웹 코드 배포:

   ```bash
   cd ~/recall-forge
   git pull --ff-only origin release/pwa-v2
   sudo docker compose --env-file .env.production -f compose.production.yml up -d --build
   curl -fsS https://recallforge-study.duckdns.org/healthz
   ```

2. iPhone iOS 26 이상, Mac에 Xcode 26 이상을 설치합니다. **Mac의 로컬 터미널**에서 (AWS SSH가 아닙니다):

   ```bash
   git clone --branch release/pwa-v2 https://github.com/valentinho02/recall-forge.git ~/recall-forge-ios
   open ~/recall-forge-ios/ios/RecallForge.xcodeproj
   ```

   이미 위 디렉터리를 만든 경우 `git -C ~/recall-forge-ios pull --ff-only origin release/pwa-v2` 후 프로젝트를 엽니다. 비공개 저장소면 로그인된 GitHub 클라이언트 또는 본인 인증을 이용합니다.

3. iPhone을 Mac에 연결하고 신뢰합니다. Xcode Settings → Accounts에서 본인의 Apple 계정에 로그인합니다. 프로젝트의 RecallForge 타깃 → Signing & Capabilities → Automatically manage signing 활성화 → Team을 본인의 팀으로 선택합니다. Bundle Identifier 충돌이 있다면 본인 전용 고유 식별자로 변경합니다.
4. iPhone을 실행 대상으로 선택하고 Xcode의 Run(▶, Command-R)을 누릅니다. iPhone에서 요구하는 경우 Settings → Privacy & Security → Developer Mode를 켜고 재시동합니다. 앱을 열어 기존 RecallForge 계정으로 로그인합니다. Safari/PWA의 쿠키와 네이티브 앱 세션은 별개입니다.

## 반드시 실제 기기에서 검증

- 앱 상단의 **30초 테스트**를 눌러 알람 권한을 허용합니다. "30초 후 시스템 알람" 메시지가 보이면 앱을 종료하고 화면을 잠근 뒤 무음/집중 모드에서 대기합니다. 이 테스트는 인터넷 연결이나 학습 문제 없이 AlarmKit 자체를 검사합니다.
- 기기 알람 음량은 사용자가 설정에서 조절해야 합니다. 시스템 볼륨 0을 앱에서 강제로 변경할 수 없습니다. 이어폰을 사용하지 않는 상태에서 안전한 음량으로 테스트합니다.
- 문제 알람에서 원하는 시각·반복 요일·과목·문제 수를 설정하고 **iPhone 시스템 알람 등록됨** 표시를 확인합니다. 등록 실패나 권한 거부 상태에서는 서버 예약만 저장될 수 있으며 기기 알람으로 믿으면 안 됩니다.
- 2분 뒤의 실제 문제 알람을 예약한 후 강제 종료하고 잠급니다. 울리면 잠금 화면의 **문제 풀기**를 눌러 앱을 열고, 오답 → 받아쓰기 → 완료를 확인합니다. 반복 알람은 다음 주기까지 유지되어야 합니다.
- 무음 모드, 집중 모드, 앱 강제 종료, 네트워크 OFF, 다음 주기, 취소/삭제, 권한 거부를 각각 확인합니다. 앱을 숨기거나 시스템에서 앱 잠금을 설정하면 기종/OS 동작이 다를 수 있으므로 검증합니다.
- iOS의 시스템 중지 버튼 및 물리 버튼은 차단할 수 없습니다. 시스템에서 소리를 끈 뒤에도 서버의 퀴즈는 미완료 상태입니다. 앱이 열리면 AlarmKit 대신 네이티브 AVAudioPlayer를 사용하여 문제 완료까지 알람을 재생할 수 있습니다. 비상 중단은 유지합니다. 시스템 알람이 실제로 소리 나는 동안에는 이 앱 내 소리를 중복으로 틀지 않습니다.
- 기기 알람은 앱 종료 후에도 동작하도록 AlarmKit이 보관합니다. 앱을 열어 둔 채 WebAudio를 반복하는 방식이 아닙니다. 기존 웹/PWA 알람을 다른 기기에서 변경하면 iPhone 앱을 다시 열어 실제 등록 상태를 동기화해야 합니다. 반복 알람은 기기 시간대를 따르므로 시간대가 바뀌면 서버 예약도 편집하고 다시 동기화합니다. 퀴즈 문제를 불러오고 채점하려면 인터넷이 필요합니다.
- 무료 Apple Personal Team은 개발용 프로비저닝이 7일에 만료되므로 장기 기상 알람 용도로 쓰려면 재설치 또는 유료 Apple Developer Program의 적절한 배포 경로(TestFlight, App Store 등)를 고려해야 합니다. TestFlight 자체도 테스트 빌드 만료가 존재합니다.

## 구현과 검증 경계

- `NativeAlarms.swift`: AlarmKit 고정/주간 예약, 권한, UUID 등록 검증, 서버 상태 동기화, 정답 완료 후 정지, 앱 내 네이티브 재생.
- `RecallForgeApp.swift`: 신뢰된 HTTPS RecallForge 서버만 여는 WKWebView, 출처 검증된 브리지, 네이티브 30초 테스트.
- `RecallForgeAlarm.caf`: 직접 합성한 6.3초 IMA4 CAF 경고음; 앱에 내장되어 오프라인에서도 사용 가능.
- GitHub Actions의 macOS 빌드는 **서명 없는 컴파일 검증**이다. 본인 Apple 계정 서명·설치와 iPhone 실기기 음향/잠금 동작은 이 빌드로 검증할 수 없다.

Apple 문서:
- [AlarmKit 예약 및 권한](https://developer.apple.com/documentation/AlarmKit/scheduling-an-alarm-with-alarmkit)
- [AlarmKit WWDC](https://developer.apple.com/videos/play/wwdc2025/230/)
- [Developer Mode](https://developer.apple.com/documentation/xcode/enabling-developer-mode-on-a-device/)
- [Personal Team 제약](https://developer.apple.com/help/account/basics/about-your-developer-account/)
