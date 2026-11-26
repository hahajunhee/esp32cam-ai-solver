"""같은 사진을 여러 회사의 모델로 풀어 답, 비용, 시간, 정답률을 비교한다.

'비교하기'를 눌렀을 때만 호출한다. 결과와 채점은 compare.json 에 저장한다.
"""

import base64
import datetime as dt
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import solver

BASE = Path(__file__).resolve().parent
COMPARE_FILE = BASE / "compare.json"
COMPARE_LIMIT = 200        # 하루 최대 비교 호출 수 (모델 하나를 한 번 부르면 1)
MAX_TOKENS = 16000
RETRY_WAIT = 5             # 서버 혼잡(500, 503)일 때 다시 시도하기 전 기다리는 초
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
OPENAI_URL = "https://api.openai.com/v1/responses"
USER_TEXT = "이 사진의 문제를 풀어 주세요."

# 사용할 회사. 다른 회사도 쓰려면 "google", "openai" 를 추가한다
ENABLED_PROVIDERS = {"anthropic"}

# 가격: 100만 토큰당 달러 [(이 날짜부터, 입력, 출력)]. 2026-11-26 에 확인한 값
MODELS = [
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "provider": "anthropic", "default": True,
     "prices": [("", 4.0, 20.0)]},
    {"id": "gemini-4-carbon", "label": "Gemini 4 Carbon", "provider": "google", "default": True,
     "thinking": None, "prices": [("", 2.0, 10.0), ("2026-12-01", 4.0, 20.0)]},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "provider": "anthropic", "default": False,
     "prices": [("", 2.0, 10.0)]},
    {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "provider": "google", "default": False,
     "prices": [("", 0.75, 3.75), ("2027-01-01", 1.5, 7.5)]},
    {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen", "provider": "google", "default": False,
     "prices": [("", 1.5, 7.5)]},
    {"id": "gemini-4-argon", "label": "Gemini 4 Argon", "provider": "google", "default": False,
     "prices": [("", 2.0, 10.0), ("2026-12-01", 4.0, 20.0)]},
    {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "provider": "openai", "default": False,
     "prices": [("", 1.0, 5.0)]},
    {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "provider": "openai", "default": False,
     "prices": [("", 2.0, 10.0)]},
]
BY_ID = {m["id"]: m for m in MODELS}
PROVIDER_NAME = {"anthropic": "Anthropic", "google": "Google", "openai": "OpenAI"}


def api_key(provider):
    if provider == "google":
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    if provider == "openai":
        return os.environ.get("OPENAI_API_KEY") or ""
    return ""


def ready(provider):
    return solver.key_ready() if provider == "anthropic" else bool(api_key(provider))


def price(model, day=None):
    day = day or dt.date.today().isoformat()
    current = None
    for start, price_in, price_out in BY_ID[model]["prices"]:
        if start <= day:
            current = (price_in, price_out)
    return current


def post_json(url, headers, body, retries=1):
    request = urllib.request.Request(
        url, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError(f"API 키가 올바르지 않거나 권한이 없습니다. ({e.code})") from None
        try:
            detail = str(json.load(e)["error"]["message"])
        except (ValueError, KeyError, TypeError):
            detail = str(e.reason)
        if e.code == 429:
            if "limit: 0" in detail and "Free Tier" in detail:
                raise RuntimeError("Google 무료 등급에서는 이 모델을 쓸 수 없습니다. "
                                   "AI Studio 에서 결제를 등록해 유료 등급으로 바꾸세요. (429)") from None
            raise RuntimeError(f"요청 한도를 넘었습니다. (429) {detail[:200]}") from None
        if e.code in (500, 503) and retries:   # 일시적인 혼잡은 한 번 더 시도
            time.sleep(RETRY_WAIT)
            return post_json(url, headers, body, retries - 1)
        raise RuntimeError(f"API 오류 {e.code}: {detail[:300]}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"API 에 연결하지 못했습니다. ({e})") from None


def finished(model, answer, status, tokens_in, tokens_out):
    answer = answer.strip()
    if not answer:
        raise RuntimeError(f"답이 비어 있습니다. (상태: {status})")
    if status == "incomplete":
        answer += "\n\n(답이 중간에 잘렸습니다.)"
    price_in, price_out = price(model)
    cost = (tokens_in * price_in + tokens_out * price_out) / 1_000_000
    return {"answer": answer, "cost_usd": round(cost, 5)}


def ask_google(jpeg, prompt, model):
    config = {"max_output_tokens": MAX_TOKENS}
    level = BY_ID[model].get("thinking", "medium")
    if level:  # 지원하는 단계를 확인하지 못한 모델은 보내지 않고 기본값을 쓴다
        config["thinking_level"] = level
    data = post_json(GEMINI_URL, {"x-goog-api-key": api_key("google"), "Api-Revision": "2026-05-20"}, {
        "model": model,
        "system_instruction": prompt,
        "input": [
            {"type": "text", "text": USER_TEXT},
            {"type": "image", "mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")},
        ],
        "generation_config": config,
        "store": False,
    })
    answer = "".join(
        part.get("text", "")
        for step in data.get("steps", []) if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "text")
    usage = data.get("usage", {})
    # 생각 토큰도 출력 요금으로 계산된다
    tokens_out = usage.get("total_output_tokens", 0) + usage.get("total_thought_tokens", 0)
    return finished(model, answer, data.get("status"), usage.get("total_input_tokens", 0), tokens_out)


def ask_openai(jpeg, prompt, model):
    image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    data = post_json(OPENAI_URL, {"Authorization": f"Bearer {api_key('openai')}"}, {
        "model": model,
        "instructions": prompt,
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": USER_TEXT},
            {"type": "input_image", "image_url": image, "detail": "high"},
        ]}],
        "max_output_tokens": MAX_TOKENS,
        "reasoning": {"effort": "medium"},
        "store": False,
    })
    parts = [part for item in data.get("output", []) if item.get("type") == "message"
             for part in item.get("content", [])]
    if any(p.get("type") == "refusal" for p in parts):
        raise RuntimeError("AI 가 이 사진에 대한 답변을 거절했습니다.")
    answer = "".join(p.get("text", "") for p in parts if p.get("type") == "output_text")
    usage = data.get("usage", {})
    # output_tokens 안에 추론 토큰이 포함돼 있다
    return finished(model, answer, data.get("status"),
                    usage.get("input_tokens", 0), usage.get("output_tokens", 0))


class Comparer:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.lock = threading.RLock()
        self.data = solver.read_json(COMPARE_FILE, {})  # {"날짜/파일": {모델: 결과}}
        for results in self.data.values():
            for result in results.values():
                if result["status"] == "pending":
                    result.update(status="error", error="서버가 꺼져 중단됐습니다. 다시 비교하세요.")

    def save(self):
        solver.write_json(COMPARE_FILE, self.data)

    def results(self, photo):
        with self.lock:
            return json.loads(json.dumps(self.data.get(f"{photo.parent.name}/{photo.name}", {})))

    def start(self, photo, models, wait=False):
        """고른 모델들을 동시에 부른다. 시작한 모델 이름을 돌려준다."""
        key = f"{photo.parent.name}/{photo.name}"
        started = []
        with self.lock:
            for model in dict.fromkeys(models):
                if model not in BY_ID or BY_ID[model]["provider"] not in ENABLED_PROVIDERS:
                    continue
                entry = self.data.setdefault(key, {})
                if entry.get(model, {}).get("status") == "pending":
                    continue
                provider = BY_ID[model]["provider"]
                if not ready(provider):
                    entry[model] = {"status": "error", "error": f"{PROVIDER_NAME[provider]} API 키가 없습니다."}
                elif solver.usage_today().get("compare", 0) >= COMPARE_LIMIT:
                    entry[model] = {"status": "error", "error": f"오늘 비교 한도 {COMPARE_LIMIT}회를 다 썼습니다."}
                else:
                    self.pipeline.count_use("compare")
                    entry[model] = {"status": "pending"}
                    started.append(model)
            self.save()
        threads = [threading.Thread(target=self.run, args=(photo, key, m), daemon=True) for m in started]
        for thread in threads:
            thread.start()
        if wait:
            for thread in threads:
                thread.join()
        return started

    def run(self, photo, key, model):
        started = time.time()
        try:
            jpeg = photo.read_bytes()
            provider = BY_ID[model]["provider"]
            if provider == "anthropic":
                solved = solver.ask_solver(jpeg, self.pipeline.get_client(), model)
                result = {"status": "done", "answer": solved["answer"], "cost_usd": solved["cost_usd"]}
            else:
                prompt = solver.SOLVE_PROMPT_FILE.read_text(encoding="utf-8-sig") + solver.TEXT_FORMAT
                ask = ask_google if provider == "google" else ask_openai
                result = {"status": "done", **ask(jpeg, prompt, model)}
            self.pipeline.count_use(cost=result["cost_usd"])
        except Exception as e:
            result = {"status": "error", "error": solver.error_text(e)}
        result["seconds"] = round(time.time() - started, 1)
        with self.lock:
            self.data[key][model] = result
            self.save()
        print(f"[비교] {model}  {solver.first_line(result.get('answer') or result.get('error', ''))}", flush=True)

    def record(self, photo, model, result):
        """자동 풀이 결과도 같은 화면에서 채점할 수 있게 담는다."""
        if model not in BY_ID:
            return
        entry = {k: result[k] for k in ("status", "answer", "error", "cost_usd", "seconds") if k in result}
        with self.lock:
            self.data.setdefault(f"{photo.parent.name}/{photo.name}", {})[model] = entry
            self.save()

    def mark(self, photo, model, value):
        """value: True 맞음, False 틀림, None 채점 취소."""
        with self.lock:
            result = self.data.get(f"{photo.parent.name}/{photo.name}", {}).get(model)
            if not result or result["status"] != "done":
                return False
            result["correct"] = value
            self.save()
            return True

    def info(self):
        with self.lock:
            models = []
            for m in MODELS:
                if m["provider"] not in ENABLED_PROVIDERS:
                    continue
                results = [r[m["id"]] for r in self.data.values() if m["id"] in r]
                done = [r for r in results if r["status"] == "done"]
                marked = [r for r in done if r.get("correct") is not None]
                price_in, price_out = price(m["id"])
                models.append({
                    "id": m["id"], "label": m["label"], "provider": PROVIDER_NAME[m["provider"]],
                    "ready": ready(m["provider"]), "default": m["default"],
                    "price": f"${price_in:g} / ${price_out:g}",
                    "solved": len(done),
                    "errors": sum(r["status"] == "error" for r in results),
                    "marked": len(marked),
                    "correct": sum(r["correct"] for r in marked),
                    "avg_cost": sum(r["cost_usd"] for r in done) / len(done) if done else None,
                    "avg_seconds": sum(r["seconds"] for r in done) / len(done) if done else None,
                })
        return {"models": models, "used": solver.usage_today().get("compare", 0), "limit": COMPARE_LIMIT}
