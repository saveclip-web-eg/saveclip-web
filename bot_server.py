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
bot.OWNERS = {x.strip().lower().lstrip("@") for x in os.environ.get("SERVER_OWNERS", "sheta28").split(",") if x.strip()}   # only the owner gets /account here
BULK_MAX = int(os.environ.get("SERVER_BULK_MAX", "20"))   # videos per account job (free server limits)
BULKING = set()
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
PHONE_ONLY = ("/resume", "/move", "/rescan", "/history")
PHONE_ONLY_MSG = "هذه الميزة (تحميل حسابات كاملة/سجل) متاحة في نسخة صاحب البوت فقط. هنا: ابعت لينك فيديو واحد وهنزله لك."

_orig_handle_link = bot.handle_link


QUEUES = {}          # chat -> list of urls waiting behind the running one
WATCHDOG = int(os.environ.get("WATCHDOG_SECS", "240"))
QUEUE_MAX = int(os.environ.get("QUEUE_MAX", "8"))


def _run_one(chat, url, **kw):
    if not rate_ok(chat):
        bot.say(chat, "وصلت للحد الأقصى للتحميلات في الساعة (%d). جرب بعد شوية." % RATE_MAX); return
    if not SLOTS.acquire(blocking=False):
        bot.say(chat, "⏳ السيرفر مشغول بتحميلات تانية، في الدور وهبدأ لك أول ما يفضى...")
        SLOTS.acquire()
    try:
        box = {}
        def work():
            try:
                box["r"] = _orig_handle_link(chat, url, **kw)
            except Exception as e:
                box["e"] = e
        th = threading.Thread(target=work, daemon=True); th.start()
        th.join(WATCHDOG)
        if th.is_alive():      # never leave the user stuck: give up, free the slot, move to the next link
            print("watchdog: gave up on", url[:60], flush=True)
            bot.say(chat, "❌ التحميل أخد وقت طويل جدًا واتلغى. جرب تبعت اللينك تاني بعد شوية.")
            return
        if "e" in box:
            raise box["e"]
        return box.get("r")
    finally:
        SLOTS.release()


def limited_handle_link(chat, url, **kw):
    """One download per chat at a time; extra links wait in a short queue and run in order."""
    with BUSY_LOCK:
        if chat in BUSY:
            q = QUEUES.setdefault(chat, [])
            if url in q:
                bot.say(chat, "اللينك ده موجود في الدور بالفعل 👍"); return
            if len(q) >= QUEUE_MAX:
                bot.say(chat, "الدور مليان (%d لينكات). استنى شوية وابعت الباقي." % QUEUE_MAX); return
            q.append(url)
            bot.say(chat, "📥 اتضاف للدور (رقم %d). هبعتهولك أول ما اللي قبله يخلص." % len(q)); return
        BUSY.add(chat)
    try:
        nxt = url
        while nxt:
            try:
                _run_one(chat, nxt, **kw)
            except Exception as e:
                print("queued item failed:", str(e)[:120], flush=True)
            kw = {}
            with BUSY_LOCK:
                q = QUEUES.get(chat) or []
                nxt = q.pop(0) if q else None
                if not q:
                    QUEUES.pop(chat, None)
    finally:
        with BUSY_LOCK:
            BUSY.discard(chat)
            QUEUES.pop(chat, None)


bot.handle_link = limited_handle_link


def server_bulk(chat, k):
    """Owner-only: send the latest videos of a profile into the chat, one by one (nothing is stored on the server)."""
    import requests as _rq
    st = bot.LISTS.pop(chat, None)
    if k == 0:
        bot.say(chat, "تم الإلغاء."); return
    if not st:
        bot.say(chat, "انتهت الجلسة. ابدأ من /account"); return
    with BUSY_LOCK:
        if chat in BULKING:
            bot.say(chat, "في تحميل حساب شغال دلوقتي. استنى يخلص أو اضغط /stop."); return
        BULKING.add(chat)
    try:
        bot.STOP.discard(chat)
        n = BULK_MAX if k == "all" else min(int(k), BULK_MAX)
        note = "" if (k != "all" and int(k) <= BULK_MAX) else "\n(الحد الأقصى على السيرفر %d فيديو في المرة. للأكتر استخدم نسخة الموبايل.)" % BULK_MAX
        head = bot.say(chat, "🔎 بجمع آخر %d فيديو من الحساب...%s" % (n, note)).get("result", {}).get("message_id")
        try:
            _, urls = bot.list_profile(st["url"], n)
        except Exception as e:
            bot.say(chat, "❌ ما قدرتش أقرا الحساب من السيرفر (المنصات بتحجب عناوين السيرفرات أحيانًا): " + str(e)[:140]); return
        if not urls:
            bot.say(chat, "❌ ما لقيتش فيديوهات عامة."); return
        ok = fail = 0
        for i, u in enumerate(urls, 1):
            if chat in bot.STOP:
                bot.STOP.discard(chat); bot.say(chat, "⛔ اتوقف. اتبعت %d من %d." % (ok, len(urls))); return
            if head:
                bot.tg("editMessageText", chat_id=chat, message_id=head, text="⏳ فيديو %d / %d  (نجح %d، فشل %d)\nللإيقاف: /stop" % (i, len(urls), ok, fail))
            t0 = time.time()
            path = None
            with SLOTS:
                try:
                    path, meta = bot.get_video(u)
                    size = os.path.getsize(path)
                    if size > bot.MAX_BYTES:
                        raise RuntimeError("أكبر من 50MB (حد تليجرام للبوتات)")
                    cap = "%d/%d  %s\n🤖 %s" % (i, len(urls), (meta.get("title") or "").split("\n")[0][:120], bot.BOT_NAME)
                    with open(path, "rb") as fh:
                        if path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                            bot.tg("sendPhoto", chat_id=chat, caption=cap, files={"photo": fh})
                        else:
                            bot.tg("sendVideo", chat_id=chat, caption=cap, supports_streaming="true", files={"video": fh})
                    ok += 1
                except Exception as e:
                    fail += 1
                    bot.say(chat, "⚠️ فيديو %d فشل (%d ث): %s" % (i, time.time() - t0, bot.esc(str(e))[:150]))
                finally:
                    if path:
                        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
            time.sleep(3)   # Telegram flood limit
        if head:
            bot.tg("editMessageText", chat_id=chat, message_id=head, text="✅ خلص: اتبعت %d من %d%s" % (ok, len(urls), (" ، فشل %d" % fail) if fail else ""))
    finally:
        with BUSY_LOCK:
            BULKING.discard(chat)


YT_DIR = "/tmp/ytl"
SELF_TEST = [   # public links that worked in the Dec 3 audit; /diag?sweep=1 runs them all
    "https://vt.tiktok.com/ZSsbfdfP6",
    "https://www.facebook.com/share/r/1FYsPVcdKG/",
    "https://twitter.com/freethenipple/status/643211948184596480",
    "https://instagram.com/p/aye83DjauH/",
    "https://soundcloud.com/ethmusic/lostin-powers-she-so-heavy",
]


def _ytdlp_version():
    try:
        import yt_dlp
        return getattr(yt_dlp.version, "__version__", "?")
    except Exception:
        return "?"


def _ytdlp_updater():
    """Once a day: pip-install the newest yt-dlp into /tmp/ytl and make the next import use it (free, no redeploy)."""
    import subprocess
    time.sleep(600)
    while True:
        try:
            before = _ytdlp_version()
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "--no-cache-dir", "--target", YT_DIR, "yt-dlp"],
                               capture_output=True, text=True, timeout=300)
            if r.returncode == 0:
                nv = subprocess.run([sys.executable, "-c", "import yt_dlp.version as v;print(v.__version__)"], capture_output=True, text=True,
                                    env=dict(os.environ, PYTHONPATH=YT_DIR + os.pathsep + os.environ.get("PYTHONPATH", ""))).stdout.strip()
                print("yt-dlp update check: running %s, newest %s" % (before, nv), flush=True)
                if nv and nv != before:
                    print("restarting to load the new yt-dlp", flush=True)
                    time.sleep(5); os._exit(0)   # Render restarts the service; start.sh installs the newest at boot
            else:
                print("yt-dlp update failed:", (r.stderr or "")[-150:], flush=True)
        except Exception as e:
            print("yt-dlp updater:", str(e)[:100], flush=True)
        time.sleep(24 * 3600)


threading.Thread(target=_ytdlp_updater, daemon=True).start()


bot.run_bulk = server_bulk


def process(u):
    m = u.get("message") or {}
    t = (m.get("text") or "").strip()
    if t.split("@")[0].split(" ")[0].lower() in PHONE_ONLY and m.get("chat"):
        bot.say(m["chat"]["id"], PHONE_ONLY_MSG); return
    cq = u.get("callback_query")
    if cq and (cq.get("data") or "").split("|")[0] == "bulk" and bot.is_owner(cq):
        pass
    elif cq and (cq.get("data") or "").split("|")[0] in ("bulk", "hist", "histp"):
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
            if (q.get("dbg") or [""])[0]:
                du = (q.get("dbg") or [""])[0]
                dd = {}
                t0 = time.time()
                try:
                    dd["resolved"] = bot.resolve(du)
                except Exception as e:
                    dd["resolve_err"] = str(e)[:100]
                dd["resolve_s"] = round(time.time() - t0, 1)
                t0 = time.time()
                try:
                    m = bot.tikwm_meta(dd.get("resolved", du))
                    dd["tikwm"] = "ok"; dd["tikwm_has_hd"] = bool(m.get("hdplay"))
                except Exception as e:
                    dd["tikwm"] = "ERR " + str(e)[:120]
                dd["tikwm_s"] = round(time.time() - t0, 1)
                t0 = time.time()
                try:
                    import yt_dlp
                    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 15, "retries": 1}) as y:
                        inf = y.extract_info(dd.get("resolved", du), download=False)
                    dd["ytdlp"] = "ok " + str(inf.get("id"))
                except Exception as e:
                    dd["ytdlp"] = "ERR " + str(e)[:160]
                dd["ytdlp_s"] = round(time.time() - t0, 1)
                out.append(dd)
            if (q.get("net") or [""])[0]:
                import urllib.request as _ur
                yp = os.environ.get("YT_PROXY") or ""
                res = {"yt_proxy_set": bool(yp), "yt_proxy": yp}
                def _probe(proxy=None):
                    t0 = time.time()
                    try:
                        op = _ur.build_opener(_ur.ProxyHandler({"http": proxy, "https": proxy})) if proxy else _ur.build_opener()
                        ip = op.open("https://api.ipify.org", timeout=15).read().decode().strip()
                        return {"ok": True, "ip": ip, "s": round(time.time() - t0, 1)}
                    except Exception as e:
                        return {"ok": False, "err": str(e)[:120], "s": round(time.time() - t0, 1)}
                res["direct"] = _probe()
                if yp:
                    res["via_proxy"] = _probe(yp)
                out.append(res)
            if (q.get("sweep") or [""])[0]:
                res = []
                for su in SELF_TEST:
                    t0 = time.time()
                    try:
                        p, meta = bot.get_video(su)
                        import subprocess
                        pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "csv=p=0", p], capture_output=True, text=True)
                        res.append({"u": su[:60], "ok": os.path.getsize(p) > 1000 and "video,vp9" not in pr.stdout and "video,av1" not in pr.stdout,
                                    "streams": pr.stdout.split(), "s": round(time.time() - t0, 1)})
                        shutil.rmtree(os.path.dirname(p), ignore_errors=True)
                    except Exception as e:
                        res.append({"u": su[:60], "ok": False, "err": str(e)[:100], "s": round(time.time() - t0, 1)})
                out.append({"sweep": res, "yt_dlp": _ytdlp_version(), "failed": sum(1 for x in res if not x["ok"])})
            if (q.get("ytf") or [""])[0]:
                t0 = time.time(); r = {"ytf": q["ytf"][0]}
                try:
                    rs = bot.resolve(q["ytf"][0]); r["resolve_s"] = round(time.time() - t0, 1); t1 = time.time()
                    box = {}
                    def go2():
                        try:
                            box["p"] = bot.ytdlp_full(rs)
                        except Exception as e:
                            box["e"] = str(e)[:200]
                    th = threading.Thread(target=go2, daemon=True); th.start(); th.join(60)
                    r["done"] = not th.is_alive(); r["ytdlp_full_s"] = round(time.time() - t1, 1); r["err"] = box.get("e")
                    if box.get("p"):
                        r["file"] = os.path.basename(box["p"][0]); r["bytes"] = os.path.getsize(box["p"][0])
                except Exception as e:
                    r["err"] = str(e)[:200]
                out.append(r)
            if (q.get("ytc") or [""])[0]:
                import yt_dlp
                for cl in (q.get("cl") or ["default"])[:1]:
                    for useproxy in (True, False):
                        o = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 15, "skip_download": True}
                        if cl != "default":
                            o["extractor_args"] = {"youtube": {"player_client": cl.split(",")}}
                        if useproxy:
                            o["proxy"] = os.environ.get("YT_PROXY") or ""
                        t0 = time.time()
                        try:
                            with yt_dlp.YoutubeDL(o) as y:
                                inf = y.extract_info(q["ytc"][0], download=False)
                            out.append({"yt": cl, "proxy": useproxy, "ok": True, "fmts": len(inf.get("formats") or []), "s": round(time.time() - t0, 1)})
                        except Exception as e:
                            out.append({"yt": cl, "proxy": useproxy, "ok": False, "err": str(e)[:160], "s": round(time.time() - t0, 1)})
            if (q.get("ydl") or [""])[0]:
                import yt_dlp, tempfile as _tf
                prog = []; t00 = time.time(); box = {}
                def hook(d):
                    prog.append((round(time.time() - t00, 1), d.get("status"), d.get("downloaded_bytes"), d.get("total_bytes") or d.get("total_bytes_estimate")))
                def go():
                    try:
                        with yt_dlp.YoutubeDL({"outtmpl": _tf.mkdtemp() + "/%(id)s.%(ext)s", "quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 15,
                                               "progress_hooks": [hook], "format": "b[ext=mp4][height<=720]/bv*[ext=mp4][height<=720]+ba[ext=m4a]/bv*[height<=720]+ba/b"}) as y:
                            inf = y.extract_info(q["ydl"][0], download=True)
                        box["fmt"] = inf.get("format_id"); box["fl"] = [(f.get("format_id"), f.get("vcodec"), f.get("height"), f.get("protocol"), f.get("filesize")) for f in (inf.get("formats") or [])][:8]
                    except Exception as e:
                        box["err"] = str(e)[:300]
                th = threading.Thread(target=go, daemon=True); th.start(); th.join(40)
                out.append({"ydl": q["ydl"][0], "done": not th.is_alive(), "prog_n": len(prog), "prog_last": prog[-3:], "prog_first": prog[:2], "box": box, "yt_dlp": getattr(yt_dlp.version, "__version__", "?")})
            for pu in q.get("p", [])[:2]:
                t0 = time.time()
                try:
                    nm, ls = bot.list_profile(pu, 3)
                    out.append({"profile": pu, "ok": True, "name": nm, "n": len(ls), "secs": round(time.time() - t0, 1)})
                except Exception as e:
                    out.append({"profile": pu, "ok": False, "err": str(e)[:200], "secs": round(time.time() - t0, 1)})
            for u in q.get("u", [])[:6]:
                t0 = time.time()
                try:
                    p, meta = bot.get_video(u)
                    import subprocess
                    pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:format=duration", "-of", "json", p],
                                        capture_output=True, text=True)
                    try:
                        pj = json.loads(pr.stdout)
                        vs = next((x for x in pj["streams"] if x["codec_type"] == "video"), {})
                        au = next((x for x in pj["streams"] if x["codec_type"] == "audio"), {})
                        info = {"vcodec": vs.get("codec_name"), "h": vs.get("height"), "acodec": au.get("codec_name"), "dur": round(float(pj["format"].get("duration", 0)), 1)}
                    except Exception:
                        info = {"vcodec": "?"}
                    item = {"url": u, "ok": True, "bytes": os.path.getsize(p), "plat": bot.platform(u), "secs": round(time.time() - t0, 1),
                            "has_desc": bool(meta.get("desc") or meta.get("title")), "over50MB": os.path.getsize(p) > bot.MAX_BYTES}
                    item.update(info)
                    if (q.get("m") or [""])[0] == "1":
                        t1 = time.time(); mp = os.path.join(os.path.dirname(p), "a.mp3")
                        bot.run_ff(["ffmpeg", "-y", "-i", p, "-vn", "-b:a", "192k", mp])
                        item["mp3_bytes"] = os.path.getsize(mp) if os.path.exists(mp) else 0
                        item["mp3_secs"] = round(time.time() - t1, 1)
                    out.append(item)
                    shutil.rmtree(os.path.dirname(p), ignore_errors=True)
                except Exception as e:
                    out.append({"url": u, "ok": False, "err": str(e)[:160], "friendly": bot.friendly_error(str(e), u), "secs": round(time.time() - t0, 1)})
            return self._send(200, json.dumps(out, ensure_ascii=False).encode())
        self._send(200, b"SaveClip ok v2")   # health / keep-alive ping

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
