// 이 파일을 config.h 로 복사해서 고칩니다. ('설치.bat' 이 자동으로 복사합니다)
// ===== 여기만 고치면 됩니다 =====

// 휴대폰 핫스팟 (반드시 2.4GHz)
#define WIFI_SSID     "CHANGE_ME_HOTSPOT_NAME"
#define WIFI_PASSWORD "CHANGE_ME_PASSWORD"

// '외부공개.bat' 실행 후 나오는 https 주소 뒤에 /upload 를 붙입니다.
// 예) "https://mypc.tail1234.ts.net/upload"
#define SERVER_URL    "https://CHANGE_ME.ts.net/upload"

// 사진 찍는 간격(초). 짧을수록 데이터와 판별 비용이 늘어남
#define CAPTURE_INTERVAL_SEC 5

// 1 : 찍을 때 플래시 LED 를 켬 (전류를 많이 써서 보조배터리가 약하면 재부팅될 수 있음)
#define USE_FLASH 0

// 사진이 뒤집혀 보이면 1
#define FLIP_IMAGE 0

// 1 : 서버 인증서를 확인하지 않음. 접속 오류 원인을 찾을 때만 잠깐 사용
#define ALLOW_INSECURE_TLS 0
