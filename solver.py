"""받은 사진을 두 단계로 처리한다.

카메라는 5초마다 보내고, 분석은 15초에 한 번, 그 사이 가장 선명해 보이는 사진으로 한다.
1단계 판별(저렴한 모델): 번호가 보이는 문제를 흐려도 최대한 읽고, 이미 푼 문제인지 확인한다.
2단계 풀이(좋은 모델)  : 새 문제일 때만. 이미 푼 문제는 저장해 둔 정답을 다시 알려 준다.

문제 번호가 보이지 않는 문제는 풀지 않는다.
사진별 결과는 사진 옆의 같은 이름 .json, 푼 문제 목록은 problems.json 에 저장한다.
"""

import base64
import datetime as dt
import json
import os
import queue
import re
import threading
import time
from pathlib import Path

try:
    import anthropic
except ImportError:  # 설치가 안 돼 있어도 사진 수신은 계속되게 한다
    anthropic = None

BASE = Path(__file__).resolve().parent
CHECK_PROMPT_FILE = BASE / "판별지시.txt"
SOLVE_PROMPT_FILE = BASE / "풀이지시.txt"
USAGE_FILE = BASE / "usage.json"
PROBLEMS_FILE = BASE / "problems.json"

# ===== 바꿀 수 있는 설정 =====
CHECK_MODEL = "claude-haiku-5-5"   # 판별용 (저렴)
SOLVE_MODEL = "claude-opus-5-5"    # 풀이용
ALSO_SOLVE_WITH = []               # 새 문제를 함께 풀 모델. 예: ["gemini-4-carbon"]
SOLVE_EFFORT = "medium"            # 깊이 생각할수록 느리고 비쌈: low / medium / high
ANALYZE_INTERVAL = 15              # 몇 초에 한 번 분석할지
CHECK_LIMIT = 3000                 # 하루 최대 판별 횟수 (15초 간격이면 약 12시간)
SOLVE_LIMIT = 100                  # 하루 최대 풀이 횟수
RETAKE_LIMIT = 3                   # 흐려서 못 푼 문제를 다음 사진으로 다시 시도하는 최대 횟수
KNOWN_COUNT = 30                   # 판별할 때 비교하는 최근 문제 수
BACKLOG_LIMIT = 3                  # 판별 대기가 이보다 많이 밀리면 오래된 사진은 건너뜀

# 100만 토큰당 달러 (입력, 출력). 화면의 비용은 추정치
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "problems": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "number": {"type": "string"},
                "text": {"type": "string"},
                "blurry": {"type": "boolean"},
                "solvable": {"type": "boolean"},
                "duplicate_of": {"type": "integer"},
            },
            "required": ["number", "text", "blurry", "solvable", "duplicate_of"],
            "additionalProperties": False,
        }},
    },
    "required": ["problems"],
    "additionalProperties": False,
}

SOLVE_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "number": {"type": "string"},
                "kind": {"type": "string", "enum": ["choice", "short", "other"]},
                "answer": {"type": "string"},
            },
            "required": ["number", "kind", "answer"],
            "additionalProperties": False,
        }},
        "retake": {"type": "string"},
    },
    "required": ["answers", "retake"],
    "additionalProperties": False,
}
# 정해진 틀(스키마)을 쓰지 않는 다른 회사 모델에게 덧붙이는 형식 안내
TEXT_FORMAT = ("\n답하는 형식: 번호가 보이는 문제마다 한 줄씩 'N번 문제 정답은 X번입니다.'(객관식) 또는 "
               "'N번 문제 정답은 X입니다.'(주관식)만 씁니다.")
CIRCLED = str.maketrans("①②③④⑤⑥⑦⑧⑨", "123456789")


def load_saved_keys():
    """환경변수를 저장하기 전에 열린 창에서 실행해도 키를 읽을 수 있게 한다 (윈도우).

    사용자 환경변수를 먼저, 없으면 시스템 환경변수를 읽는다.
    """
    try:
        import winreg
    except ImportError:
        return
    places = (
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for root, subkey in places:
        try:
            with winreg.OpenKey(root, subkey) as reg:
                for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
                    if not os.environ.get(name):
                        try:
                            value = str(winreg.QueryValueEx(reg, name)[0]).strip().strip('"')
                        except OSError:
                            continue
                        if value:
                            os.environ[name] = value
        except OSError:
            pass


load_saved_keys()


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def result_path(photo):
    return photo.with_suffix(".json")


def read_result(photo):
    return read_json(result_path(photo))


def write_result(photo, result):
    write_json(result_path(photo), result)


def first_line(text):
    lines = text.strip().splitlines()
    return lines[0][:80] if lines else ""


def key_ready():
    if anthropic is None:
        return False
    try:
        client = anthropic.Anthropic()
    except Exception:
        return False
    return bool(client.api_key or client.auth_token)


def make_client():
    if anthropic is None:
        raise RuntimeError("anthropic 패키지가 없습니다. python -m pip install anthropic")
    if not key_ready():
        raise RuntimeError("API 키가 없습니다. ANTHROPIC_API_KEY 를 설정하고 서버를 다시 켜세요.")
    return anthropic.Anthropic(timeout=180.0)


def usage_today():
    usage = read_json(USAGE_FILE, {})
    today = dt.date.today().isoformat()
    if usage.get("date") != today:
        usage = {"date": today, "check": 0, "solve": 0, "cost_usd": 0.0}
    return usage


def normalize_number(text):
    """'문제 29.' -> '29'. 숫자가 없으면 번호가 안 보이는 것으로 본다."""
    number = re.sub(r"^\s*(문제|문항)\s*|^[\s(\[]+", "", text.strip())
    number = re.sub(r"\s*(번\s*(문제|문항)?)?\s*[.)\]]*$", "", number)
    return number if re.search(r"\d", number) else ""


def answer_items(solved):
    """모델의 답 중 번호가 있는 것만 소리 내어 읽기 좋은 문장으로 만든다."""
    items = []
    for item in solved["answers"]:
        number = normalize_number(item["number"])
        value = re.sub(r"\s*입니다$", "", item["answer"].strip().rstrip("."))
        if not number or not value:
            continue
        if item["kind"] == "other":
            items.append({"number": number, "sentence": f"{number}번 문제, {value}."})
            continue
        if item["kind"] == "choice":
            picks = [p for p in re.split(r"[\s,번과와]+", value.translate(CIRCLED)) if p]
            if picks and all(p.isdigit() for p in picks):
                value = ", ".join(f"{p}번" for p in picks)
        items.append({"number": number, "sentence": f"{number}번 문제 정답은 {value}입니다."})
    return items


def seen_sentence(sentence):
    return "이미 푼 문제로 " + sentence.replace("번 문제 정답은", "번 문항 정답은")


def image_block(jpeg):
    return {"type": "image", "source": {
        "type": "base64",
        "media_type": "image/jpeg",
        "data": base64.standard_b64encode(jpeg).decode("ascii"),
    }}


def text_of(message):
    return "".join(b.text for b in message.content if b.type == "text").strip()


def cost_of(message, model):
    price_in, price_out = PRICES.get(message.model, PRICES[model])
    return (message.usage.input_tokens * price_in
            + message.usage.output_tokens * price_out) / 1_000_000


def ask_checker(jpeg, known, client):
    """known: 이미 다룬 문제 [{id, number, text}]. 사진 속 문제 목록과 비용을 돌려준다."""
    listing = "\n".join(
        f"[{p['id']}] {p['number']}번: {' '.join(p['text'].split())[:300]}" for p in known) or "(없음)"
    message = client.messages.create(
        model=CHECK_MODEL,
        max_tokens=8000,
        system=CHECK_PROMPT_FILE.read_text(encoding="utf-8-sig"),
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": CHECK_SCHEMA}},
        messages=[{"role": "user", "content": [
            image_block(jpeg),
            {"type": "text", "text": f"이미 푼 문제 목록:\n{listing}"},
        ]}],
    )
    if message.stop_reason != "end_turn":
        raise RuntimeError(f"판별을 끝내지 못했습니다. (종료 이유: {message.stop_reason})")
    verdict = json.loads(text_of(message))
    return verdict["problems"], cost_of(message, CHECK_MODEL)


def ask_solver(jpeg, client, model=None, targets=None):
    """targets: 풀 문제 [{number, text, blurry}]. 없으면 번호가 보이는 문제를 모두 푼다."""
    model = model or SOLVE_MODEL
    request = "이 사진에서 번호가 보이는 문제를 풀고 정답만 알려 주세요."
    if targets:
        request += "\n풀 문제 번호: " + ", ".join(f"{t['number']}번" for t in targets)
        read = [f"[{t['number']}번] {t['text']}" for t in targets if t.get("text")]
        if read:
            request += ("\n다른 모델이 사진에서 읽은 글입니다. 틀릴 수 있으니 사진을 우선하고, "
                        "흐린 부분을 알아보는 참고로만 쓰세요.\n" + "\n".join(read))
    extra = {}
    if model != "claude-haiku-5-5":
        # 안전 필터가 거절하면 API 가 다른 모델로 한 번 더 처리한다
        extra = {
            "betas": ["server-side-fallback-2026-07-01"],
            "extra_body": {"fallbacks": "default"},
        }
    with client.beta.messages.stream(
        model=model,
        max_tokens=16000,
        system=SOLVE_PROMPT_FILE.read_text(encoding="utf-8-sig"),  # 고치면 다음 풀이부터 적용
        output_config={"effort": SOLVE_EFFORT,
                       "format": {"type": "json_schema", "schema": SOLVE_SCHEMA}},
        messages=[{"role": "user", "content": [
            image_block(jpeg),
            {"type": "text", "text": request},
        ]}],
        **extra,
    ) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise RuntimeError("AI 가 이 사진에 대한 답변을 거절했습니다.")
    if message.stop_reason != "end_turn":
        raise RuntimeError(f"풀이를 끝내지 못했습니다. (종료 이유: {message.stop_reason})")
    solved = json.loads(text_of(message))
    items = answer_items(solved)
    retake = solved["retake"].strip()
    answer = "\n".join(i["sentence"] for i in items)
    if not answer:
        answer = f"다시 찍어 주세요. {retake}" if retake else "번호가 보이는 문제를 찾지 못했습니다."
    return {"answer": answer, "items": items, "retake": retake, "model": message.model,
            "cost_usd": round(cost_of(message, model), 5)}


def error_text(e):
    if anthropic is not None:
        if isinstance(e, anthropic.AuthenticationError):
            return "API 키가 올바르지 않습니다."
        if isinstance(e, anthropic.PermissionDeniedError):
            return "이 API 키로는 사용할 수 없습니다."
        if isinstance(e, anthropic.RateLimitError):
            return "요청 한도를 넘었습니다."
        if isinstance(e, anthropic.APIStatusError):
            return f"API 오류 {e.status_code}: {e.message}"
        if isinstance(e, anthropic.APIConnectionError):
            return "PC 가 API 에 연결하지 못했습니다. 인터넷을 확인하세요."
    return str(e)


def normalized(text):
    return re.sub(r"[\W_]+", "", text).lower()


class Pipeline:
    """판별과 풀이를 서로 다른 줄에서 처리한다. 풀이가 오래 걸려도 판별은 계속된다."""

    def __init__(self, photo_dir, client_factory=make_client, start=True):
        self.photo_dir = photo_dir
        self.client_factory = client_factory
        self.client = None
        self.on_start = None   # 풀이를 시작할 때 (photo)
        self.on_done = None    # 풀이가 끝났을 때 (photo, result)
        self.lock = threading.RLock()
        self.problems = read_json(PROBLEMS_FILE, [])
        self.waiting = []          # 다음 분석까지 모아 둔 사진
        self.last_analysis = None
        self.retakes = {}          # 문제 번호 -> 흐려서 못 푼 횟수
        self.shown = None          # 화면과 음성으로 알려 줄 가장 최근 정답이 있는 사진
        self.to_check = queue.Queue()
        self.to_solve = queue.Queue()
        self.close_unfinished()
        if start:
            for target, source in ((self.check_one, self.to_check), (self.solve_one, self.to_solve)):
                threading.Thread(target=self.work, args=(target, source), daemon=True).start()

    # ----- 입구 -----
    def submit(self, photo, now=None):
        """카메라가 보낸 새 사진. 분석할 때가 되면 모인 것 중 가장 큰(세부가 많은) 사진을 고른다."""
        now = time.monotonic() if now is None else now
        with self.lock:
            write_result(photo, {"status": "waiting"})
            self.waiting.append(photo)
            # 전송 시각이 조금 흔들려도 15초마다가 되도록 1.5초 여유를 둔다
            if self.last_analysis is not None and now - self.last_analysis < ANALYZE_INTERVAL - 1.5:
                return
            self.last_analysis = now
            best = max(self.waiting, key=lambda p: p.stat().st_size)
            for other in self.waiting:
                if other != best:
                    write_result(other, {"status": "skip", "reason": "분석 사이의 사진"})
            self.waiting = []
            write_result(best, {"status": "checking"})
        self.to_check.put(best)

    def force(self, photo):
        """화면에서 직접 '풀기'를 누른 사진. 판별 없이 바로 푼다."""
        with self.lock:
            previous = read_result(photo) or {}
            if previous.get("status") == "pending":
                return
            ids = [p["id"] for p in self.problems
                   if p["id"] in previous.get("problems", []) and p["status"] != "pending"]
            for entry in self.by_id(ids):
                self.set_status(entry, "pending", entry["summary"])
            if photo in self.waiting:
                self.waiting.remove(photo)
        write_result(photo, {"status": "pending", "problems": ids})
        self.to_solve.put({"photo": photo, "new": ids, "old": [], "forced": True})

    # ----- 문제 목록 -----
    def by_id(self, ids):
        return [p for p in self.problems if p["id"] in ids]

    def add(self, photo, number, text, blurry):
        entry = {"id": max((p["id"] for p in self.problems), default=0) + 1,
                 "date": photo.parent.name, "name": photo.name, "number": number,
                 "text": text, "blurry": blurry, "answer": "", "status": "pending", "summary": ""}
        self.problems.append(entry)
        return entry

    def set_status(self, entry, status, summary):
        entry.update(status=status, summary=summary)
        write_json(PROBLEMS_FILE, self.problems)

    def recent(self, count):
        with self.lock:
            return [dict(p) for p in self.problems[-count:]][::-1]

    def match(self, number, found, known):
        """같은 번호이면서, 판별 모델이 같은 문제라고 했거나 글이 똑같은 것."""
        same = next((p for p in known if p["id"] == found["duplicate_of"] and p["number"] == number), None)
        if same:
            return same
        text = normalized(found["text"])
        return next((p for p in reversed(self.problems)
                     if p.get("number") == number and text and normalized(p["text"]) == text), None)

    def count_use(self, kind=None, cost=0.0):
        with self.lock:
            usage = usage_today()
            if kind:
                usage[kind] = usage.get(kind, 0) + 1
            usage["cost_usd"] = round(usage["cost_usd"] + cost, 6)
            write_json(USAGE_FILE, usage)

    def get_client(self):
        with self.lock:
            if self.client is None:
                self.client = self.client_factory()
            return self.client

    # ----- 1단계: 판별 -----
    def skip(self, photo, reason, cost=0.0):
        write_result(photo, {"status": "skip", "reason": reason, "cost_usd": round(cost, 6)})
        print(f"[넘김] {photo.name}  {reason}", flush=True)

    def check_one(self, photo):
        if self.to_check.qsize() > BACKLOG_LIMIT:
            return self.skip(photo, "처리가 밀려 건너뜀")
        try:
            client = self.get_client()
            if usage_today()["check"] >= CHECK_LIMIT:
                return self.skip(photo, f"오늘 판별 한도 {CHECK_LIMIT}회를 다 씀")
            data = photo.read_bytes()
            self.count_use("check")
            with self.lock:
                known = [dict(p) for p in self.problems if p.get("number")][-KNOWN_COUNT:]
            found, cost = ask_checker(data, known, client)
            self.count_use(cost=cost)
        except Exception as e:
            write_result(photo, {"status": "error", "error": "판별 실패: " + error_text(e)})
            print(f"[판별 오류] {photo.name}  {error_text(e)}", flush=True)
            return
        if not found:
            return self.skip(photo, "문제 없음", cost)
        numbered = [(normalize_number(f["number"]), f) for f in found]
        numbered = [(n, f) for n, f in numbered if n]
        if not numbered:
            return self.skip(photo, "문제 번호가 안 보여 풀지 않음", cost)

        new, old, notes, handled = [], [], [], set()
        with self.lock:
            for number, item in numbered:
                if number in handled:
                    continue
                handled.add(number)
                same = self.match(number, item, known)
                if same:
                    entry = self.by_id([same["id"]])[0]
                    if entry["status"] == "done":
                        old.append(entry)
                    elif entry["status"] == "pending":
                        notes.append(f"{number}번은 푸는 중")
                    else:
                        notes.append(f"{number}번은 풀이에 실패한 문제 ('다시 풀기'를 누르세요)")
                elif not item["solvable"] or not item["text"].strip():
                    notes.append(f"{number}번은 흐리거나 잘려 풀 수 없음")
                else:
                    entry = self.add(photo, number, item["text"].strip(), item["blurry"])
                    self.set_status(entry, "pending", "")
                    new.append(entry)

        if new:
            ids = [e["id"] for e in new]
            old_ids = [e["id"] for e in old]
            write_result(photo, {"status": "pending", "problems": ids + old_ids})
            print(f"[새 문제 {', '.join(e['number'] for e in new)}번] {photo.name}", flush=True)
            self.to_solve.put({"photo": photo, "new": ids, "old": old_ids, "forced": False})
        elif old:
            answer = "\n".join(seen_sentence(e["answer"]) for e in old)
            write_result(photo, {"status": "seen", "answer": answer, "problems": [e["id"] for e in old],
                                 "cost_usd": round(cost, 6)})
            self.shown = photo
            print(f"[이미 푼 문제] {photo.name}  {first_line(answer)}", flush=True)
        else:
            self.skip(photo, ", ".join(notes), cost)

    # ----- 2단계: 풀이 -----
    def solve_one(self, job):
        photo = job["photo"]
        with self.lock:
            entries = self.by_id(job["new"])
            old = self.by_id(job["old"])
        if self.on_start:
            self.on_start(photo)
        started = time.time()
        try:
            client = self.get_client()
            if usage_today()["solve"] >= SOLVE_LIMIT:
                raise RuntimeError(f"오늘 풀이 한도 {SOLVE_LIMIT}회를 다 썼습니다.")
            data = photo.read_bytes()
            self.count_use("solve")
            solved = ask_solver(data, client, targets=entries or None)
            self.count_use(cost=solved["cost_usd"])
            with self.lock:
                result = self.apply(job, entries, old, solved)
        except Exception as e:
            # 실패한 문제도 목록에 남긴다. 같은 문제에 15초마다 다시 비용이 나가지 않게.
            result = {"status": "error", "error": error_text(e), "problems": job["new"] + job["old"]}
            with self.lock:
                for entry in entries:
                    if entry["answer"]:  # 다시 풀기에 실패하면 이전 정답을 지킨다
                        self.set_status(entry, "done", first_line(entry["answer"]))
                    else:
                        self.set_status(entry, "error", first_line(result["error"]))
        result["seconds"] = round(time.time() - started, 1)
        write_result(photo, result)
        if result["status"] in ("done", "seen"):
            self.shown = photo
        if self.on_done and result["status"] in ("done", "error"):
            self.on_done(photo, result)
        print(f"[풀이] {first_line(result.get('answer') or result.get('error') or result.get('reason', ''))}",
              flush=True)

    def apply(self, job, entries, old, solved):
        """풀이 결과를 문제 목록에 반영하고 사진의 결과를 만든다."""
        photo = job["photo"]
        items = {i["number"]: i for i in solved["items"]}
        if job["forced"] and not entries:  # 판별 없이 처음 푸는 사진
            entries = [self.add(photo, number, "", False) for number in items]
        matched = {e["id"]: items.pop(e["number"]) for e in entries if e["number"] in items}
        # 두 모델이 번호를 다르게 읽었으면 남은 것끼리 맞추고, 풀이 모델이 읽은 번호를 믿는다
        rest = [e for e in entries if e["id"] not in matched]
        if rest and len(rest) == len(items):
            for entry, item in zip(rest, items.values()):
                entry["number"] = item["number"]
                matched[entry["id"]] = item

        answers, ids, blurry = [], [], False
        for entry in entries:
            item = matched.get(entry["id"])
            if item:
                entry["answer"] = item["sentence"]
                self.set_status(entry, "done", item["sentence"])
                answers.append(item["sentence"])
                ids.append(entry["id"])
                blurry = blurry or entry["blurry"]
                self.retakes.pop(entry["number"], None)
            elif entry["answer"]:
                self.set_status(entry, "done", first_line(entry["answer"]))
            else:
                count = self.retakes[entry["number"]] = self.retakes.get(entry["number"], 0) + 1
                if count < RETAKE_LIMIT:  # 목록에서 빼서 다음 사진으로 다시 시도한다
                    self.problems.remove(entry)
                    write_json(PROBLEMS_FILE, self.problems)
                else:
                    self.set_status(entry, "error", f"{entry['number']}번은 사진이 흐려 풀지 못했습니다.")
                    ids.append(entry["id"])

        answers += [seen_sentence(e["answer"]) for e in old]
        ids += [e["id"] for e in old]
        base = {"problems": ids, "model": solved["model"], "cost_usd": solved["cost_usd"]}
        if not answers:
            return {**base, "status": "retake",
                    "reason": solved["retake"] or "흐리거나 번호가 안 보여 풀지 못했습니다."}
        status = "done" if matched else "seen"
        return {**base, "status": status, "answer": "\n".join(answers), "blurry": blurry}

    def work(self, target, source):
        while True:
            item = source.get()
            try:
                target(item)
            except Exception as e:  # 하나가 실패해도 다음 것은 계속 처리
                print(f"[오류] {e}", flush=True)

    def close_unfinished(self):
        """서버가 꺼질 때 처리 중이던 것은 '진행 중'으로 남지 않게 표시한다."""
        message = "서버가 꺼져 중단됐습니다. '다시 풀기'를 누르세요."
        for entry in self.problems:
            if entry["status"] == "pending":
                self.set_status(entry, "error", message)
        if not self.photo_dir.exists():
            return
        for path in self.photo_dir.glob("*/*.json"):
            result = read_json(path) or {}
            if result.get("status") == "pending":
                write_json(path, {**result, "status": "error", "error": message})
            elif result.get("status") in ("checking", "waiting"):
                write_json(path, {"status": "skip", "reason": "서버가 꺼져 분석 못 함"})
