# ESP32-CAM 문제 인식 AI 카메라

작은 카메라 보드가 5초마다 사진을 찍어 집 PC 로 보내고, PC 가 번호 붙은 문제를 AI 로 읽고 풀어
`3번 문제 정답은 4번입니다.` 처럼 화면과 음성으로 알려 주는 학습용 프로젝트입니다.

**원리, 구조, 만드는 방법은 안내 페이지에 정리했습니다 → https://esp32cam-ai-lab.netlify.app**

```
[ESP32-CAM + 보조배터리] → 휴대폰 핫스팟 → 인터넷(HTTPS) → Tailscale Funnel → 내 PC
                                                          │
                    15초에 한 번: Claude Haiku 5.5 (읽기·중복 확인)
                    새 문제만  : Claude Opus 5.5  (풀이)
                                                          │
                                   답 화면 + 음성 (PC, 또는 내 Tailscale 기기의 휴대폰)
```

## 책임 있는 사용

- **시험·평가처럼 외부 도움이 금지된 상황에서는 사용하지 않습니다.** 부정행위이며 처벌받을 수 있습니다.
- 사람이 찍힐 수 있는 곳에서는 촬영 사실을 알리고 동의를 받습니다.
- 찍은 사진은 판별과 풀이를 위해 Anthropic API 로 전송됩니다.
- AI 의 답은 틀릴 수 있습니다.

## 준비물

| 하드웨어 | 소프트웨어·계정 |
|---|---|
| ESP32-CAM (AI-Thinker, OV2640 카메라) | Windows PC, Python 3.10 이상 |
| ESP32-CAM-MB USB 보드(또는 FTDI 어댑터) | Arduino IDE, esp32 보드 패키지 **2.0.17** |
| 데이터 전송이 되는 USB 케이블 | Tailscale 계정 (PC, 휴대폰) |
| 보조배터리 (5V 1A 이상) | Anthropic API 키 (사용량만큼 과금) |
| 2.4GHz 핫스팟이 되는 휴대폰 | |

## 새 PC 에 설치하기

1. **내려받기**
   ```
   git clone https://github.com/hahajunhee/esp32cam-ai-solver.git
   ```
   git 이 없으면 GitHub 의 **Code → Download ZIP** 으로 받아 압축을 풉니다.
2. **Python 설치** (설치 화면의 *Add python.exe to PATH* 체크) 후 `설치.bat` 더블클릭
3. `API키설정.bat` 더블클릭 → 본인의 Anthropic 키 입력
4. **Tailscale** 설치, 로그인, Connected 확인
5. `실행.bat` 더블클릭 → 창에 `카메라 주소`, `휴대폰 보기` 주소가 나옵니다. 이 창은 계속 켜 둡니다.
6. `외부공개.bat` 더블클릭 (처음이면 안내 링크에서 Funnel 허용). 휴대폰에서 `https://<PC이름>.ts.net` 을 열어
   `ESP32-CAM upload server OK` 가 보이면 성공
7. `esp32cam_upload/config.h` 에 핫스팟 이름, 비밀번호, 5번의 카메라 주소(끝이 `/upload`)를 입력
8. Arduino IDE
   - 파일 → 기본 설정 → 추가 보드 관리자 URL:
     `https://raw.githubusercontent.com/espressif/arduino-esp32/gh-pages/package_esp32_index.json`
   - 보드 관리자에서 **esp32 2.0.17** 설치
   - `esp32cam_upload.ino` 열기 → 보드 **AI Thinker ESP32-CAM**, 새로 생긴 COM 포트 → 업로드
9. 시리얼 모니터(115200)에 `전송 성공` → 보조배터리로 옮기기
10. 휴대폰에서 답 보기: PC 에서 `휴대폰보기.bat` → 휴대폰 Tailscale 을 켜고 `https://<PC이름>.ts.net:8443`

`token.h`(업로드 비밀 토큰)는 `실행.bat` 을 처음 켤 때 PC 마다 새로 만들어집니다. **PC 를 바꾸면 보드에 코드를 다시 업로드해야 합니다.**
같은 보드를 두 PC 에서 동시에 쓸 수는 없습니다.

자세한 설정, 판별 규칙, 비용, 문제 해결은 [사용설명.md](사용설명.md) 를 보세요.

## 파일 구성

| 파일 | 역할 |
|---|---|
| `esp32cam_upload/` | 카메라 보드 코드 (아두이노) |
| `server.py` | 사진 수신 서버와 답 화면 서버 |
| `solver.py` | 판별 → 풀이 흐름, 정답 문장 만들기 |
| `compare.py` | 모델 비교와 채점 (Gemini·OpenAI 는 기본 꺼짐) |
| `view.html` | 답 화면과 음성 읽기 |
| `판별지시.txt`, `풀이지시.txt` | AI 에게 주는 지시문 (고치면 바로 적용) |
| `site/` | 안내 페이지 |

## 저장소에 올리지 않는 것

`config.h`(Wi-Fi 비밀번호), `token.txt`, `token.h`, 찍은 사진(`photos/`), 풀이 기록은 `.gitignore` 로 제외합니다.
API 키는 파일이 아니라 환경변수에만 저장합니다.
