// ESP32-CAM (AI-Thinker): 휴대폰 핫스팟에 연결되면 일정 간격으로 찍어 집 PC 에 HTTPS 로 보낸다.
// PC 는 새 문제인지 판별해 새 문제만 AI 로 푼다.
// 설정은 config.h, 토큰은 server.py 가 만드는 token.h.

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <time.h>
#include "esp_camera.h"
#include "config.h"
#include "token.h"
#include "ca_cert.h"

// AI-Thinker ESP32-CAM 핀 배치
#define PIN_PWDN   32
#define PIN_RESET  -1
#define PIN_XCLK    0
#define PIN_SIOD   26
#define PIN_SIOC   27
#define PIN_Y9     35
#define PIN_Y8     34
#define PIN_Y7     39
#define PIN_Y6     36
#define PIN_Y5     21
#define PIN_Y4     19
#define PIN_Y3     18
#define PIN_Y2      5
#define PIN_VSYNC  25
#define PIN_HREF   23
#define PIN_PCLK   22
#define PIN_FLASH   4
#define PIN_LED    33   // 뒷면의 작은 빨간 LED (LOW 일 때 켜짐)

const int SHOTS = 3;              // 한 번에 이만큼 찍어 가장 선명해 보이는 1장을 보낸다
const int CAMERA_FAIL_LIMIT = 3;  // 촬영이 연속으로 이만큼 실패하면 재부팅
const int UPLOAD_FAIL_LIMIT = 20; // 전송이 연속으로 이만큼 실패하면 핫스팟 재접속
int cameraFailures = 0;
int uploadFailures = 0;
bool running = false;             // 핫스팟에 연결되어 촬영 중인지
WiFiClientSecure client;          // 보안 연결을 유지해 매번 새로 접속하는 시간을 줄인다
HTTPClient http;

void led(bool on) {
  digitalWrite(PIN_LED, on ? LOW : HIGH);
}

void blink(int times, int ms) {
  for (int i = 0; i < times; i++) {
    led(true);
    delay(ms);
    led(false);
    delay(ms);
  }
}

bool startCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = PIN_Y2;
  c.pin_d1 = PIN_Y3;
  c.pin_d2 = PIN_Y4;
  c.pin_d3 = PIN_Y5;
  c.pin_d4 = PIN_Y6;
  c.pin_d5 = PIN_Y7;
  c.pin_d6 = PIN_Y8;
  c.pin_d7 = PIN_Y9;
  c.pin_xclk = PIN_XCLK;
  c.pin_pclk = PIN_PCLK;
  c.pin_vsync = PIN_VSYNC;
  c.pin_href = PIN_HREF;
  c.pin_sccb_sda = PIN_SIOD;
  c.pin_sccb_scl = PIN_SIOC;
  c.pin_pwdn = PIN_PWDN;
  c.pin_reset = PIN_RESET;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;

  if (psramFound()) {
    c.frame_size = FRAMESIZE_UXGA;        // 1600x1200, 글씨를 읽기 위해 최대 해상도
    c.jpeg_quality = 12;                  // 숫자가 작을수록 고화질(용량 증가)
    c.fb_count = 2;
    c.fb_location = CAMERA_FB_IN_PSRAM;
    c.grab_mode = CAMERA_GRAB_LATEST;     // 항상 최신 장면
  } else {
    Serial.println("PSRAM 없음: 저해상도로 시작 (글씨 인식이 어려움)");
    c.frame_size = FRAMESIZE_SVGA;        // 800x600
    c.jpeg_quality = 12;
    c.fb_count = 1;
    c.fb_location = CAMERA_FB_IN_DRAM;
    c.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  }

  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    Serial.printf("카메라 시작 실패: 0x%x (카메라 케이블, 전원 확인)\n", err);
    return false;
  }
  sensor_t *s = esp_camera_sensor_get();
  s->set_vflip(s, FLIP_IMAGE);
  s->set_hmirror(s, FLIP_IMAGE);

  // 켠 직후의 사진은 어둡거나 색이 틀어져서 몇 장 버린다
  for (int i = 0; i < 5; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) esp_camera_fb_return(fb);
    delay(150);
  }
  return true;
}

// 인증서 확인에 현재 시각이 필요한 환경에 대비
void syncClock() {
  if (time(nullptr) > 1700000000) return;
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  unsigned long start = millis();
  while (time(nullptr) <= 1700000000 && millis() - start < 5000) delay(200);
}

bool connectWiFi() {
  Serial.printf("핫스팟 접속 중: %s ", WIFI_SSID);
  client.stop();
  WiFi.disconnect(true);
  delay(200);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  unsigned long start = millis();
  bool on = false;
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    on = !on;
    led(on);          // 찾는 동안 천천히 깜빡임
    delay(500);
    Serial.print(".");
  }
  led(false);
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println(" 실패 (2.4GHz 설정, 이름, 비밀번호 확인)");
    return false;
  }
  Serial.printf(" 성공, IP %s, 신호 %d dBm\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  syncClock();
  return true;
}

// 여러 장을 찍어 파일이 가장 큰(세부가 가장 많이 남은) 사진을 복사해 돌려준다
uint8_t *takeBestPhoto(size_t *length) {
  uint8_t *best = nullptr;
  *length = 0;
  if (USE_FLASH) {
    digitalWrite(PIN_FLASH, HIGH);
    delay(300);
  }
  // 버퍼에 남은 이전 장면을 버린다
  for (int i = 0; i < 2; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) esp_camera_fb_return(fb);
  }
  for (int i = 0; i < SHOTS; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) continue;
    if (fb->len > *length) {
      free(best);
      best = (uint8_t *)(psramFound() ? ps_malloc(fb->len) : malloc(fb->len));
      *length = 0;
      if (best) {
        memcpy(best, fb->buf, fb->len);
        *length = fb->len;
      }
    }
    esp_camera_fb_return(fb);
  }
  digitalWrite(PIN_FLASH, LOW);
  return best;
}

// 서버 응답 코드를 돌려준다. 음수면 접속 실패
int postPhoto(uint8_t *data, size_t length) {
  if (!http.begin(client, SERVER_URL)) {
    Serial.println("SERVER_URL 형식 오류");
    return -1;
  }
  http.addHeader("Content-Type", "image/jpeg");
  http.addHeader("X-Token", UPLOAD_TOKEN);
  http.addHeader("X-Solve", "1");   // PC 에게 AI 판별과 풀이를 요청
  int code = http.POST(data, length);
  if (code > 0) http.getString();   // 응답을 다 읽어야 연결을 다시 쓸 수 있다
  http.end();
  if (code != 200) client.stop();
  return code;
}

bool upload(uint8_t *data, size_t length) {
  int code = postPhoto(data, length);
  if (code < 0) code = postPhoto(data, length);   // 유지하던 연결이 끊겼으면 새로 접속해 한 번 더
  if (code == 200) {
    Serial.printf("전송 성공 (%u KB)\n", (unsigned)(length / 1024));
  } else if (code > 0) {
    Serial.printf("서버 응답 %d (401=토큰 다름, 502=PC 서버 꺼짐, 404=주소 끝 /upload 확인)\n", code);
  } else {
    Serial.printf("접속 실패: %s\n", HTTPClient::errorToString(code).c_str());
    char tls[100];
    if (client.lastError(tls, sizeof(tls))) Serial.printf("TLS: %s\n", tls);
  }
  return code == 200;
}

void shoot() {
  size_t length = 0;
  uint8_t *photo = takeBestPhoto(&length);
  if (!photo) {
    Serial.println("촬영 실패");
    blink(8, 60);
    if (++cameraFailures >= CAMERA_FAIL_LIMIT) {
      Serial.println("카메라 연속 실패로 재부팅");
      ESP.restart();
    }
    return;
  }
  cameraFailures = 0;
  led(true);               // 보내는 동안 켜 둠
  bool ok = upload(photo, length);
  free(photo);
  led(false);
  if (ok) {
    uploadFailures = 0;
    return;
  }
  blink(8, 60);            // 실패: 빠르게 여러 번
  if (++uploadFailures >= UPLOAD_FAIL_LIMIT) {
    Serial.println("전송 연속 실패: 핫스팟 재접속");
    uploadFailures = 0;
    WiFi.disconnect(true);
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\nESP32-CAM 시작");

  pinMode(PIN_LED, OUTPUT);
  led(false);
  pinMode(PIN_FLASH, OUTPUT);
  digitalWrite(PIN_FLASH, LOW);

#if ALLOW_INSECURE_TLS
  client.setInsecure();
#else
  client.setCACert(ROOT_CA);
#endif
  client.setHandshakeTimeout(20);
  http.setReuse(true);
  http.setConnectTimeout(15000);
  http.setTimeout(15000);

  if (!startCamera()) {
    blink(8, 60);
    delay(5000);
    ESP.restart();
  }
}

// 핫스팟 연결됨 -> 촬영, 끊김 -> 일시중지하고 계속 찾기, 다시 연결됨 -> 재개
// 전원이 끊겼다가 들어오면 setup() 부터 다시 시작해 같은 흐름을 탄다
void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    if (running) {
      Serial.println("핫스팟 끊김: 촬영 일시중지");
      running = false;
    }
    if (!connectWiFi()) {
      delay(3000);
      return;
    }
  }
  if (!running) {
    running = true;
    uploadFailures = 0;
    Serial.println("핫스팟 연결됨: 촬영 시작");
    blink(3, 150);
  }

  unsigned long start = millis();
  shoot();
  // 다음 촬영까지 대기. 그 사이 핫스팟이 끊기면 바로 빠져나간다
  while (millis() - start < CAPTURE_INTERVAL_SEC * 1000UL && WiFi.status() == WL_CONNECTED) {
    delay(200);
  }
}
