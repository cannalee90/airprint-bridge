# macOS용 AirPrint Bridge

[English](README.md) · [MIT 라이선스](LICENSE)

네트워크 프린터를 아이폰, 아이패드, Mac에서 공유할 수 있습니다. 로그인 상태인 Mac이 Bonjour로 프린터를 알리고 CoreGraphics, ImageIO, libcups로 문서를 PWG Raster로 변환합니다. 가상 머신, 제조사 드라이버, 별도 Python 패키지가 필요 없습니다.

**신뢰할 수 있는 LAN에서만 사용하세요.** 허용 대역의 누구나 작업을 보내거나 취소하고 상태를 볼 수 있습니다. 인증과 전송 암호화가 없습니다. 인터넷에 포트를 노출하지 마세요.

## 내 프린터 호환 여부를 약 10초 안에 확인하기

GitHub에서 **Code → Download ZIP**으로 소스를 받거나 저장소를 복제합니다. 계속 사용할 폴더에 풀고 그 폴더에서 터미널을 엽니다. Python 3.9 이상과 C2x를 지원하는 Clang이 포함된 macOS Command Line Tools가 필요합니다. 설치 전이면 `xcode-select --install`을 먼저 실행합니다.

```sh
/usr/bin/python3 -B setup.py --discover-only
```

번호가 붙은 프린터는 IPP 속성 조회와 호환 검사를 통과했습니다. 이 검사는 인쇄 작업을 보내지 않습니다. 이미 AirPrint를 지원한다는 안내가 나오면 기존 프린터를 먼저 사용해 보세요.

- 같은 사설 IPv4 LAN의 Bonjour `_ipp._tcp`, IPP 2.0, `image/pwg-raster`, 모델명과 고정 프린터 UUID가 필요합니다. USB 전용, 인증 필수, IPPS 전용 프린터는 지원하지 않습니다.
- A4와 Letter, 300 또는 600dpi, 8비트 흑백과 24비트 sRGB 중 프린터가 지원하는 옵션을 사용합니다. 기본 용지와 가장 높은 호환 해상도를 우선하고 양면 지원 여부를 반영합니다. 여백은 기본 용지의 값을 우선하고 없으면 각 방향에서 가장 큰 지원값을 씁니다.
- 선택 속성이 빠지면 일반 프린터 해상도, 그마저 없으면 300dpi를 사용합니다. 용지는 A4, 색상은 흑백, 인쇄는 단면, 여백은 6.35mm를 기본값으로 씁니다. 명시된 지원값과 맞지 않으면 등록하지 않습니다. 급지와 양면 방향, 품질은 실제 출력으로 확인해야 합니다.

## 3분 빠른 시작

1. 프린터를 켜고 Mac을 같은 유선 또는 Wi-Fi 네트워크에 연결합니다. Mac에 로그인한 상태를 유지합니다.
2. `/usr/bin/python3 -B setup.py`를 실행하고 프린터 번호를 입력합니다. 표시된 주소와 허용 대역을 확인하고 `y`를 입력하면 필요한 프로그램을 빌드하고 공유를 시작합니다.
3. macOS가 요청하면 **Python**의 로컬 네트워크 접근을 허용합니다. 안내된 상태 주소에서 온라인 표시를 확인합니다. 아이폰이나 Mac의 인쇄 메뉴에서 공유한 이름을 선택합니다.

설치 전 미리보기는 `/usr/bin/python3 -B setup.py --dry-run --printer 1`입니다. 자동 설치는 현재 목록에서 번호를 확인한 다음 `--non-interactive --printer 1`을 사용하세요. 목록 순서는 바뀔 수 있습니다. `--interface`로 물리 장치, `--name`으로 공유 이름, `--port`로 공용 수신 포트를 지정할 수 있습니다.

설정은 `~/.config/airprint-bridge/config.json`에 권한 0600으로 저장하고 `~/Library/LaunchAgents/com.local.airprint-bridge.plist`를 등록합니다. 기존 파일은 덮어쓰지 않습니다. 생성한 UUID와 작업 번호 파일을 보존하세요. [설정 예시](config.json.example)를 참고해 `allowed_cidrs`를 좁힌 뒤 재시작할 수 있습니다. 로그인하면 자동 실행되고 로그아웃하면 종료됩니다. Mac이 잠들지 않도록 설정하세요.

## 동작 구조

```mermaid
flowchart LR
  Client[아이폰 / 아이패드 / Mac] -->|Bonjour 및 IPP| Bridge[Mac LaunchAgent]
  Monitor[브라우저 또는 모니터] -->|같은 포트로 GET| Bridge
  Bridge -->|한 번에 문서 하나| Renderer[CoreGraphics / ImageIO / libcups]
  Renderer -->|PWG Raster| Bridge
  Bridge -->|IPP| Printer[네트워크 프린터]
```

PDF, JPEG, PNG, URF, PWG Raster를 받습니다. 매 작업 전에 프린터 모델과 UUID를 대조하고 부수는 프린터에 한 번 지정합니다. 결과가 불확실해도 다시 보내지 않습니다. 모델과 UUID 대조만으로 기기의 신원을 인증할 수는 없습니다.

## 상태 확인과 모니터링

설치 직후 표시된 주소를 열거나 아래 명령으로 확인합니다. 예시의 포트는 설정한 값으로 바꾸세요.

```sh
curl -fsS http://127.0.0.1:8765/healthz
```

`GET /`은 수신 주소, 브리지 UUID, 프린터 속성과 최근 작업 10건을 표시합니다. 문서, 작업명, 요청자 이름은 표시하지 않습니다. `GET /healthz`는 `ok`, `uptime_seconds`, `advertising`, `printer.online`, `printer.model`, `printer.address`, `jobs.active`, `jobs.retained`를 JSON으로 반환합니다. 오프라인이어도 HTTP 200으로 응답하므로 모니터링할 때는 `ok`를 확인하세요. 두 경로 모두 HEAD를 지원하고 캐시만 읽습니다. 대기 중에는 약 30초마다 프린터를 조회합니다. 새로고침하면 최신 값을 볼 수 있습니다.

## 문제 해결과 제한

- **프린터가 안 보일 때** Bonjour와 공유기의 무선 기기 간 통신 차단 여부를 확인합니다. 설정 도구는 /16보다 주소 수가 많지 않은 사설망을 지원합니다. VPN이 기본 경로를 사용한다면 `--interface`로 물리 장치를 지정하세요.
- **설정할 때는 보였지만 오프라인일 때** 시스템 설정 → 개인정보 보호 및 보안 → 로컬 네트워크에서 Python을 허용합니다. 터미널과 LaunchAgent의 권한이 다릅니다. [Apple TN3179](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy)를 참고하세요. 프린터 주소도 확인하세요. UUID로 Bonjour를 다시 검색하지만 DHCP 주소 예약을 권장합니다.
- **작업이 실패할 때** 다시 보내기 전에 출력물을 확인하세요. 한 작업당 문서 하나와 최대 30쪽을 지원합니다. HTTP 요청당 64MiB와 45초, 미완료 작업 8개, 대기 문서 합계 128MiB, 입력 이미지 또는 래스터 한 쪽에 5천만 픽셀, 변환 결과 512MiB로 제한합니다. 별도 변환 프로세스는 최대 100초 동안 실행합니다. 임시 파일은 열자마자 이름을 지우며 재시작하면 대기 작업과 메모리의 작업 이력이 사라집니다.
- **서비스 관리** 작업이 끝난 뒤 로그인한 사용자 계정으로 아래 명령을 실행합니다.

```sh
service="gui/$(id -u)/com.local.airprint-bridge"
launchctl print "$service"
tail -n 10 ~/.config/airprint-bridge/{service,error}.log
# 설정 변경 또는 make로 다시 빌드한 뒤 재시작
launchctl kickstart -k "$service"
# 현재 로그인 세션에서 중지
launchctl bootout "$service"
# 중지 후 다시 등록
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.local.airprint-bridge.plist
```

제거하려면 중지 후 plist를 LaunchAgents 밖으로 옮기고 설정 파일은 별도로 보관하세요. 개발 검사는 `make check`와 `make test`를 실행합니다. 테스트는 loopback 모의 프린터를 쓰며 실물 인쇄를 하지 않습니다.
