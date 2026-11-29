"""SaveClip public server version: webhook mode, single-video links only (no /account, no phone storage).
Env: BOT_TOKEN (required), WEBHOOK_SECRET (optional, derived from the token if missing), PUBLIC_URL or RENDER_EXTERNAL_URL, PORT.
"""
import os, sys, json, time, hmac, hashlib, threading, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import bot

PORT = int(os.environ.get("PORT", "10000"))
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
SECRET = os.environ.get("WEBHOOK_SECRET") or hashlib.sha256(("wh:" + bot.TOKEN).encode()).hexdigest()[:48]
MAX_PARALLEL = int(os.environ.get("MAX_PARALLEL", "2"))   # 512 MB RAM: keep this small
bot.BOT_NAME = os.environ.get("BOT_NAME", bot.BOT_NAME)
bot.OWNERS = set()                       # no bulk/phone features on the server
bot.record_history = lambda *a, **k: None  # server disk is temporary and users' links are not stored

SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
BUSY = set()
BUSY_LOCK = threading.Lock()
RATE_MAX = int(os.environ.get("RATE_MAX_PER_HOUR", "25"))   # links per user per hour (protects the free server)
RATE = {}


def rate_ok(chat, now=None):
    """True if this chat may start another download; records the hit."""
    now = now or time.time()
    with BUSY_LOCK:
        hits = [t for t in RATE.get(chat, []) if now - t < 3600]
        if len(hits) >= RATE_MAX:
            RATE[chat] = hits
            return False
        hits.append(now)
        RATE[chat] = hits
        if len(RATE) > 5000:   # keep memory small
            for k in [k for k, v in RATE.items() if not v or now - v[-1] >= 3600]:
                RATE.pop(k, None)
        return True
PHONE_ONLY = ("/account", "/resume", "/move", "/rescan", "/history")
PHONE_ONLY_MSG = "هذه الميزة (تحميل حسابات كاملة/سجل) متاحة في نسخة صاحب البوت فقط. هنا: ابعت لينك فيديو واحد وهنزله لك."

_orig_handle_link = bot.handle_link


def limited_handle_link(chat, url, **kw):
    if not rate_ok(chat):
        bot.say(chat, "وصلت للحد الأقصى للتحميلات في الساعة (%d). جرب بعد شوية." % RATE_MAX); return
    with BUSY_LOCK:
        if chat in BUSY:
            bot.say(chat, "استنى لحد ما الفيديو الحالي يخلص وبعدين ابعت اللينك الجديد."); return
        BUSY.add(chat)
    try:
        if not SLOTS.acquire(blocking=False):
            bot.say(chat, "⏳ السيرفر مشغول بتحميلات تانية، في الدور وهبدأ لك أول ما يفضى...")
            SLOTS.acquire()
        try:
            return _orig_handle_link(chat, url, **kw)
        finally:
            SLOTS.release()
    finally:
        with BUSY_LOCK:
            BUSY.discard(chat)


bot.handle_link = limited_handle_link


def process(u):
    m = u.get("message") or {}
    t = (m.get("text") or "").strip()
    if t.split("@")[0].split(" ")[0].lower() in PHONE_ONLY and m.get("chat"):
        bot.say(m["chat"]["id"], PHONE_ONLY_MSG); return
    cq = u.get("callback_query")
    if cq and (cq.get("data") or "").split("|")[0] in ("bulk", "hist", "histp"):
        bot.tg("answerCallbackQuery", callback_query_id=cq["id"], text="غير متاح هنا"); return
    bot.handle_update(u)


class H(BaseHTTPRequestHandler):
    def _send(self, code, body=b"ok"):
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/diag"):   # owner-only self test from the server's own IP: /diag?key=<WEBHOOK_SECRET>&u=<url>
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            if not hmac.compare_digest((q.get("key") or [""])[0], SECRET):
                return self._send(403, b"forbidden")
            out = []
            for u in q.get("u", [])[:6]:
                t0 = time.time()
                try:
                    p, meta = bot.get_video(u)
                    out.append({"url": u, "ok": True, "bytes": os.path.getsize(p), "plat": bot.platform(u), "secs": round(time.time() - t0, 1),
                                "has_desc": bool(meta.get("desc") or meta.get("title"))})
                    shutil.rmtree(os.path.dirname(p), ignore_errors=True)
                except Exception as e:
                    out.append({"url": u, "ok": False, "err": str(e)[:160], "secs": round(time.time() - t0, 1)})
            return self._send(200, json.dumps(out, ensure_ascii=False).encode())
        self._send(200, b"SaveClip ok")   # health / keep-alive ping

    do_HEAD = do_GET

    def do_POST(self):
        if self.path != "/webhook":
            return self._send(404, b"no")
        if not hmac.compare_digest(self.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), SECRET):
            return self._send(403, b"forbidden")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 1_000_000:
                return self._send(413, b"big")
            u = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, b"bad")
        threading.Thread(target=process, args=(u,), daemon=True).start()
        self._send(200)

    def log_message(self, *a):
        pass


def setup_webhook():
    if not PUBLIC_URL:
        bot.log("PUBLIC_URL / RENDER_EXTERNAL_URL missing: webhook not set"); return False
    bot.tg("setMyCommands", commands=json.dumps([{"command": "start", "description": "Start"},
           {"command": "mp3", "description": "Audio only: /mp3 link"}, {"command": "terms", "description": "Terms / إخلاء المسؤولية"}]))
    r = bot.tg("setWebhook", url=PUBLIC_URL + "/webhook", secret_token=SECRET, allowed_updates=json.dumps(["message", "callback_query"]),
               max_connections="10")
    bot.log("setWebhook:", str(r)[:120])
    return bool(r.get("ok"))


def sweeper():
    while True:   # temp files of finished jobs are cleaned by bot.cleanup_jobs on each request; also run it periodically
        time.sleep(600)
        try:
            bot.cleanup_jobs()
        except Exception:
            pass


if __name__ == "__main__":
    bot.start_users()
    threading.Thread(target=sweeper, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    threading.Thread(target=lambda: (time.sleep(2), setup_webhook()), daemon=True).start()
    bot.log("server on", PORT)
    srv.serve_forever()
