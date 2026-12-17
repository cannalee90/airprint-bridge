# airprint-bridge

macOS에서 AirPrint 요청을 받아 A4 단면 600dpi PWG Raster로 변환하고 IPP 프린터에 보냅니다. macOS의 CoreGraphics, ImageIO, libcups와 Bonjour를 씁니다. 가상 머신과 별도 프린터 드라이버는 필요 없습니다.

**신뢰하는 유선 LAN에만 연결하세요.** 인증과 TLS가 없습니다. 허용 대역의 기기는 작업을 보내거나 취소할 수 있고 문서는 평문으로 전송됩니다. 프린터 모델과 UUID 검사는 잘못된 기기로 전송할 가능성을 낮추지만 기기의 신원을 암호학적으로 증명하지 않습니다.

## 실행

1. macOS Command Line Tools와 Python 3.9 이상을 준비하고 저장소에서 `make`를 실행합니다.
2. `config.json.example`을 저장소 밖의 전용 폴더에 복사합니다. 해당 폴더에는 작업 번호를 기록하므로 실행 계정에 쓰기 권한이 필요합니다.
3. 표시 이름과 유선 인터페이스, IPv4 허용 대역, 두 포트와 프린터 주소를 실제 값으로 바꿉니다. `uuidgen`으로 브리지 UUID를 한 번 생성해 보관합니다. 프린터의 `Get-Printer-Attributes` 결과에서 `printer-make-and-model`과 `printer-uuid`를 확인합니다. UUID는 `urn:uuid:`를 빼고 입력합니다.
4. `/usr/bin/python3 bridge.py "$CONFIG"`를 실행합니다. 환경 변수 `CONFIG`에는 설정 파일의 절대 경로를 지정합니다. 자동 실행하려면 사용자 LaunchAgent의 ProgramArguments에 인터프리터, 스크립트, 설정 파일의 절대 경로를 차례로 넣고 RunAtLoad와 KeepAlive를 켭니다. 로그인 세션과 로컬 네트워크 접근 권한이 필요합니다.

브리지는 유선 IPv4와 loopback에서 `/ipp/print`로 들어오는 IPP 요청을 받습니다. 5초마다 유선 주소를 확인합니다. Bonjour에서 프린터 UUID로 검색하고 설정한 주소도 후보로 확인합니다. 프린터는 같은 허용 대역에 있어야 하며 IPP 2.0, 경로 `/ipp/print`, PWG Raster의 srgb_8과 sgray_8을 지원해야 합니다.

## 처리 범위

- PDF, JPEG, PNG, URF, PWG Raster를 받습니다. 래스터 입력은 300 또는 600dpi의 8비트 흑백과 24비트 sRGB를 지원합니다. 한 작업에 문서 하나를 받으며 여러 페이지를 처리합니다. 위아래 5mm와 좌우 3.4mm 이상을 비웁니다. 부수는 프린터에 1~99부로 지정합니다.
- 동시 요청 4개, 요청당 45초와 64MiB, 미완료 작업 8개, 대기 문서 합계 128MiB로 제한합니다. 문서 전송이 끝나지 않은 작업은 생성 후 120초에 만료됩니다.
- 변환 프로세스는 최대 30쪽, 이미지와 래스터는 쪽당 5천만 픽셀과 축당 16,000픽셀로 제한합니다. CPU 90초, 경과 시간 100초, 출력 512MiB를 제한하고 메모리 점유량이 768MiB를 넘으면 종료합니다.
- 작업은 순서대로 처리합니다. 전송 실패나 시간 초과 시 자동으로 다시 보내지 않습니다. 프린터에서 이미 출력했을 수 있으므로 다시 요청하기 전에 확인하세요. 문서 임시 파일은 열자마자 이름을 지우고 처리 단계가 끝나면 닫습니다. 재시작하면 작업 목록은 사라지고 마지막 작업 번호만 유지됩니다.

## 검증

`make check`로 C 정적 분석과 문법 검사, Python 컴파일을 실행합니다. `make test`는 loopback 모의 프린터를 사용하며 종이를 출력하지 않습니다. `SEED=7 make test`로 입력을 고정할 수 있습니다. 거부 사례에서 변환 오류와 작업 실패 로그가 나옵니다. Python 추가 검사는 `uvx ruff check --target-version py39 *.py`와 `uvx ty check --python-version 3.9 .`로 실행합니다.
