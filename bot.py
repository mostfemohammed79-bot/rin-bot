import hashlib, json, os, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("BOT_TOKEN", "")
GEMINI = os.environ.get("GEMINI_API_KEY", "")
SECRET = os.environ.get("WEBHOOK_SECRET", "rin-hook")
MODEL = os.environ.get("MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODEL = os.environ.get("FALLBACK_MODEL", "gemini-flash-lite-latest")
OWNER = os.environ.get("OWNER_ID", "").strip()
PORT = int(os.environ.get("PORT", "8080"))
BASE_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM_PROMPT = open(os.path.join(HERE, "prompt.txt"), encoding="utf-8").read().strip()
PROMPT_SHA = hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:10]
HIST_FILE = os.environ.get("HIST_FILE", "/tmp/rin_history.json")
MAX_TURNS = 20
LOG = []

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

def http_json(url, payload=None, headers=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def tg(method, payload, timeout=20):
    return http_json(f"https://api.telegram.org/bot{TOKEN}/{method}", payload, timeout=timeout)

def load_hist():
    try:
        with open(HIST_FILE, encoding="utf-8") as f:
            return {str(k): v for k, v in json.load(f).items()}
    except Exception:
        return {}

HIST = load_hist()

def save_hist():
    try:
        with open(HIST_FILE, "w", encoding="utf-8") as f:
            json.dump(HIST, f, ensure_ascii=False)
    except Exception as e:
        log("hist save failed", e)

def gemini(model, contents, timeout=40):
    body = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {"temperature": 1.0, "maxOutputTokens": 400, "topP": 0.95},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI}"
    try:
        d = http_json(url, body, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode()[:400]
        except Exception:
            pass
        raise RuntimeError("gemini %s -> %s %s" % (model, e.code, detail))
    cand = d["candidates"][0]
    parts = cand.get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise RuntimeError("empty reply: %s" % json.dumps(cand)[:200])
    return text

def reply_for(chat_id, text):
    hist = HIST.setdefault(str(chat_id), [])
    hist.append({"role": "user", "parts": [{"text": text}]})
    hist[:] = hist[-(MAX_TURNS * 2):]
    try:
        out = gemini(MODEL, hist)
    except Exception as e:
        log("primary model failed:", repr(e)[:200])
        try:
            out = gemini(FALLBACK_MODEL, hist, timeout=30)
        except Exception as e2:
            log("fallback failed:", repr(e2)[:200])
            hist.pop()
            return None
    hist.append({"role": "model", "parts": [{"text": out}]})
    hist[:] = hist[-(MAX_TURNS * 2):]
    save_hist()
    return out

GREETING = "أهلاً بيك! أنا رين. وحشتني والله 😊 عملت إيه النهاردة؟"

def handle(update):
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not text:
        return
    if OWNER and str(chat_id) != OWNER:
        try:
            tg("sendMessage", {"chat_id": chat_id, "text": "ده بوت خاص."})
        except Exception:
            pass
        return
    try:
        tg("sendChatAction", {"chat_id": chat_id, "action": "typing"})
    except Exception:
        pass
    if text in ("/start", "start", "/restart"):
        HIST.pop(str(chat_id), None)
        save_hist()
        out = GREETING
    elif text == "/reset":
        HIST.pop(str(chat_id), None)
        save_hist()
        out = "مسحت كل حاجة. يلا نبدأ من الأول، احكيلي عن يومك."
    else:
        out = reply_for(chat_id, text)
    if not out:
        out = "معلش، اتلخبطت شوية. قول تاني."
    LOG.append({"chat_id": chat_id, "in": text, "out": out, "ts": int(time.time())})
    del LOG[:-40]
    for chunk in [out[i:i + 4000] for i in range(0, len(out), 4000)]:
        try:
            tg("sendMessage", {"chat_id": chat_id, "text": chunk})
        except Exception as e:
            log("send failed:", repr(e)[:200])

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"ok", ctype="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health") or self.path == "/":
            return self._send(200, b"rin alive")
        if self.path.startswith("/version") and SECRET in self.path:
            return self._send(200, json.dumps({"prompt_sha": PROMPT_SHA, "prompt_chars": len(SYSTEM_PROMPT), "model": MODEL, "greeting": GREETING}, ensure_ascii=False).encode(), "application/json")
        if self.path.startswith("/selftest") and SECRET in self.path:
            try:
                out = gemini(MODEL, [{"role": "user", "parts": [{"text": "قول جملة واحدة بالعامية المصرية"}]}], timeout=30)
                return self._send(200, json.dumps({"ok": True, "model": MODEL, "key_len": len(GEMINI), "reply": out}, ensure_ascii=False).encode(), "application/json")
            except Exception as e:
                return self._send(200, json.dumps({"ok": False, "model": MODEL, "key_len": len(GEMINI), "error": str(e)[:600]}, ensure_ascii=False).encode(), "application/json")
        if self.path.startswith("/debug/last") and SECRET in self.path:
            return self._send(200, json.dumps(LOG[-10:], ensure_ascii=False).encode(), "application/json")
        return self._send(404, b"no")

    def do_POST(self):
        if self.path != "/" + SECRET:
            return self._send(404, b"no")
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        self._send(200, b"ok")
        try:
            update = json.loads(raw.decode("utf-8"))
        except Exception:
            return
        threading.Thread(target=handle, args=(update,), daemon=True).start()

    def log_message(self, *a):
        pass

def set_webhook():
    if not BASE_URL:
        log("RENDER_EXTERNAL_URL missing; skipping setWebhook")
        return
    url = f"{BASE_URL}/{SECRET}"
    try:
        r = tg("setWebhook", {"url": url, "secret_token": SECRET[:1] + SECRET[1:], "allowed_updates": ["message"], "drop_pending_updates": False})
        log("setWebhook:", r)
    except Exception as e:
        log("setWebhook failed:", repr(e)[:300])

if __name__ == "__main__":
    log("starting; model", MODEL, "owner", OWNER or "(any)", "gemini_key_len", len(GEMINI), "token_len", len(TOKEN))
    threading.Thread(target=set_webhook, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
