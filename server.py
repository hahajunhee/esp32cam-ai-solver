"""ESP32-CAM 사진 수신 서버 (파이썬 표준 라이브러리만 사용).

포트를 두 개로 나눈다.
  5640 수신용  : Tailscale Funnel 로 인터넷에 공개. 토큰이 맞는 JPEG 업로드만 받는다.
  5641 보기용  : 이 PC 와, '휴대폰보기.bat' 실행 시 내 Tailscale 기기에서만 접속.
                 Funnel 에 연결하지 않으므로 사진과 답은 인터넷에 공개되지 않는다.

업로드에 X-Solve: 1 이 붙어 있으면 solver.py 가 새 문제인지 판별하고, 새 문제만 푼다.
"""

import datetime as dt
import hmac
import io
import json
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import compare
import solver

BASE = Path(__file__).resolve().parent
PHOTO_DIR = BASE / "photos"
TOKEN_FILE = BASE / "token.txt"
TOKEN_HEADER = BASE / "esp32cam_upload" / "token.h"
CONFIG_HEADER = BASE / "esp32cam_upload" / "config.h"

UPLOAD_PORT = 5640
VIEW_PORT = 5641
MAX_BYTES = 2 * 1024 * 1024
LIST_LIMIT = 30

DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
NAME_RE = re.compile(r"\d{6}_\d{3}\.jpg")


def load_token():
    """토큰이 없으면 새로 만들고, 아두이노 코드가 읽는 token.h 도 맞춰 쓴다."""
    token = TOKEN_FILE.read_text(encoding="ascii").strip() if TOKEN_FILE.exists() else ""
    if not token:
        token = secrets.token_hex(24)
        TOKEN_FILE.write_text(token, encoding="ascii")
    header = (
        "// server.py 가 자동으로 만드는 파일. 직접 고치지 말 것.\n"
        f'#define UPLOAD_TOKEN "{token}"\n'
    )
    TOKEN_HEADER.parent.mkdir(parents=True, exist_ok=True)
    if not TOKEN_HEADER.exists() or TOKEN_HEADER.read_text(encoding="utf-8") != header:
        TOKEN_HEADER.write_text(header, encoding="utf-8")
    return token


def save_photo(data, now=None):
    now = now or dt.datetime.now()
    folder = PHOTO_DIR / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now:%H%M%S}_{now.microsecond // 1000:03d}.jpg"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)  # 다 쓴 파일만 보기 화면에 나타나게 한다
    return path


def tailnet_host():
    """이 PC 의 Tailscale 이름. Tailscale 에서 읽고, 안 되면 config.h 의 서버 주소에서 읽는다."""
    for program in (r"C:\Program Files\Tailscale\tailscale.exe", "tailscale"):
        try:
            output = subprocess.run([program, "status", "--json"], capture_output=True, timeout=10).stdout
            name = json.loads(output)["Self"]["DNSName"].rstrip(".").lower()
            if name.endswith(".ts.net"):
                return name
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            pass
    try:
        text = CONFIG_HEADER.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    found = re.search(r'^\s*#define\s+SERVER_URL\s+"https://([^/:"]+)', text, re.M)
    return found.group(1).lower() if found else ""


def summarize(photo):
    result = solver.read_result(photo)
    if not result:
        return {"name": photo.name, "status": "none", "summary": ""}
    text = result.get("answer") or result.get("error") or result.get("reason") or ""
    return {
        "name": photo.name,
        "status": result.get("status", "none"),
        "summary": solver.first_line(text),
    }


def list_photos(date=""):
    dates = []
    if PHOTO_DIR.exists():
        dates = sorted(
            (p.name for p in PHOTO_DIR.iterdir() if p.is_dir() and DATE_RE.fullmatch(p.name)),
            reverse=True,
        )
    if date not in dates:
        date = dates[0] if dates else ""
    names = []
    if date:
        names = sorted(
            (p.name for p in (PHOTO_DIR / date).iterdir() if NAME_RE.fullmatch(p.name)),
            reverse=True,
        )
    return {
        "dates": dates,
        "date": date,
        "total": len(names),
        "photos": [summarize(PHOTO_DIR / date / n) for n in names[:LIST_LIMIT]],
    }


def latest_photo():
    """가장 최근에 받은 사진. 넘긴(흐린) 사진도 포함한다."""
    newest = list_photos()
    if not newest["photos"]:
        return None
    return {"date": newest["date"], **newest["photos"][0]}


def small_jpeg(path):
    """휴대폰 데이터를 아끼려고 화면용으로 줄인다. 줄일 수 없으면 원본."""
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.thumbnail((800, 600))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=65)
        return buffer.getvalue()
    except (ImportError, OSError):
        return path.read_bytes()


def find_photo(date, name):
    if DATE_RE.fullmatch(date) and NAME_RE.fullmatch(name):
        path = PHOTO_DIR / date / name
        if path.is_file():
            return path
    return None


class BaseHandler(BaseHTTPRequestHandler):
    timeout = 30  # 느리게 붙잡고 있는 연결은 끊는다

    def reply(self, code, body, ctype="text/plain; charset=utf-8", cache="no-store"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class UploadHandler(BaseHandler):
    token = ""
    pipeline = None

    def do_GET(self):
        # 휴대폰에서 주소를 열어 연결 확인할 때 쓴다. 사진은 내주지 않는다.
        if self.path == "/":
            self.reply(200, "ESP32-CAM upload server OK")
        else:
            self.reply(404, "not found")

    def reject(self, code, reason):
        print(f"[거절] {code} {reason}", flush=True)
        self.close_connection = True
        self.reply(code, reason)

    def do_POST(self):
        if self.path != "/upload":
            return self.reject(404, "not found")
        given = self.headers.get("X-Token", "").encode("latin-1", "replace")
        if not hmac.compare_digest(given, self.token.encode("ascii")):
            return self.reject(401, "bad token")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reject(411, "length required")
        if not 0 < length <= MAX_BYTES:
            return self.reject(413, "bad size")
        data = self.rfile.read(length)
        if len(data) != length:
            return self.reject(400, "incomplete upload")
        if not data.startswith(b"\xff\xd8\xff"):
            return self.reject(415, "not a jpeg")
        path = save_photo(data)
        print(f"[수신] {path.parent.name} {path.name}  {len(data) / 1024:.0f}KB", flush=True)
        if self.pipeline and self.headers.get("X-Solve") == "1":
            self.pipeline.submit(path)
        self.reply(200, "saved")


class ViewHandler(BaseHandler):
    pipeline = None
    comparer = None
    allowed_hosts = ("127.0.0.1", "localhost")

    def host_ok(self):
        host = self.headers.get("Host", "").rsplit(":", 1)[0].lower()
        return host in self.allowed_hosts

    def reply_json(self, value, code=200):
        self.reply(code, json.dumps(value, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        if not self.host_ok():
            return self.reply(403, "local only")
        url = urlparse(self.path)
        query = parse_qs(url.query)
        date = query.get("date", [""])[0]
        if url.path == "/":
            return self.reply(200, (BASE / "view.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/state":
            data = list_photos(date)
            data["latest"] = latest_photo()
            shown = self.pipeline.shown if self.pipeline else None
            data["answer_photo"] = {"date": shown.parent.name, "name": shown.name} if shown else None
            data["problems"] = [
                {k: p.get(k, "") for k in ("id", "number", "date", "name", "status", "summary")}
                for p in (self.pipeline.recent(LIST_LIMIT) if self.pipeline else [])
            ]
            usage = solver.usage_today()
            data["ai"] = {"key": solver.key_ready(),
                          "checks": usage["check"], "check_limit": solver.CHECK_LIMIT,
                          "solves": usage["solve"], "solve_limit": solver.SOLVE_LIMIT,
                          "cost_usd": usage["cost_usd"]}
            return self.reply_json(data)
        if url.path == "/api/result":
            path = find_photo(date, query.get("name", [""])[0])
            if path:
                return self.reply_json(solver.read_result(path) or {"status": "none"})
        if url.path == "/api/compare/info" and self.comparer:
            return self.reply_json(self.comparer.info())
        if url.path == "/api/compare" and self.comparer:
            path = find_photo(date, query.get("name", [""])[0])
            if path:
                return self.reply_json(self.comparer.results(path))
        parts = url.path.split("/")
        if len(parts) == 4 and parts[1] == "photo":
            path = find_photo(parts[2], parts[3])
            if path:
                # 한 번 받은 사진은 다시 받지 않게 해서 휴대폰 데이터를 아낀다
                body = small_jpeg(path) if query.get("small") else path.read_bytes()
                return self.reply(200, body, "image/jpeg", "private, max-age=86400")
        self.reply(404, "not found")

    def do_POST(self):
        # X-Local 헤더는 다른 웹사이트가 몰래 요청을 보내 비용을 쓰는 것을 막는다
        if not self.host_ok() or self.headers.get("X-Local") != "1":
            return self.reply(403, "local only")
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/api/solve" and self.pipeline:
            path = find_photo(query.get("date", [""])[0], query.get("name", [""])[0])
            if path:
                self.pipeline.force(path)
                return self.reply_json({"status": "pending"})
        if url.path in ("/api/compare", "/api/mark") and self.comparer:
            path = find_photo(query.get("date", [""])[0], query.get("name", [""])[0])
            if path and url.path == "/api/compare":
                models = query.get("models", [""])[0].split(",")
                return self.reply_json({"started": self.comparer.start(path, models)})
            if path:
                value = {"1": True, "0": False}.get(query.get("value", [""])[0])
                if self.comparer.mark(path, query.get("model", [""])[0], value):
                    return self.reply_json({"ok": True})
        self.reply(404, "not found")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # 윈도우에서 두 번 실행되면 바로 알 수 있게


def main():
    UploadHandler.token = load_token()
    phone_host = tailnet_host()
    if phone_host:
        ViewHandler.allowed_hosts += (phone_host,)
    try:
        upload = Server(("127.0.0.1", UPLOAD_PORT), UploadHandler)
        view = Server(("127.0.0.1", VIEW_PORT), ViewHandler)
    except OSError as e:
        sys.exit(f"포트를 열 수 없습니다. 이미 실행 중인지 확인하세요. ({e})")
    pipeline = solver.Pipeline(PHOTO_DIR)
    UploadHandler.pipeline = pipeline
    ViewHandler.pipeline = pipeline
    comparer = compare.Comparer(pipeline)
    ViewHandler.comparer = comparer
    if solver.ALSO_SOLVE_WITH:
        pipeline.on_start = lambda photo: comparer.start(photo, solver.ALSO_SOLVE_WITH)
    pipeline.on_done = lambda photo, result: comparer.record(photo, solver.SOLVE_MODEL, result)
    threading.Thread(target=upload.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{VIEW_PORT}"
    print(f"사진 보기   : {address}")
    print(f"수신 포트   : {UPLOAD_PORT}  (인터넷 공개는 '외부공개.bat')")
    if phone_host and not phone_host.startswith("change_me"):
        print(f"카메라 주소 : https://{phone_host}/upload  (config.h 의 SERVER_URL)")
        print(f"휴대폰 보기 : https://{phone_host}:8443  ('휴대폰보기.bat' 한 번 실행)")
    print(f"저장 폴더   : {PHOTO_DIR}")
    if solver.key_ready():
        print(f"AI 판별     : {solver.CHECK_MODEL}, 하루 {solver.CHECK_LIMIT}회까지")
        models = " + ".join([solver.SOLVE_MODEL, *solver.ALSO_SOLVE_WITH])
        print(f"AI 풀이     : {models}, 새 문제 하루 {solver.SOLVE_LIMIT}개까지")
    else:
        print("AI 풀이     : 꺼짐 - ANTHROPIC_API_KEY 환경변수를 설정하고 다시 실행하세요.")
    names = [name for p, name in compare.PROVIDER_NAME.items()
             if p in compare.ENABLED_PROVIDERS and compare.ready(p)]
    print(f"모델 비교   : 사용 가능한 키 - {', '.join(names) or '없음'}")
    print("이 창을 닫으면 수신이 멈춥니다.\n", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(address)
    try:
        view.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
