"""Private Telegram downloader bot. TikTok, Instagram, Facebook, YouTube.
Run: BOT_TOKEN=xxxx python bot.py   (needs: pip install yt-dlp requests, and ffmpeg)
"""
import os, re, sys, time, json, glob, tempfile, shutil, threading, subprocess
import requests

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
_TF = os.path.expanduser("~/.saveclip_token")
if not TOKEN:   # Termux restarted without the variable: use the copy saved on the first run
    try:
        TOKEN = open(_TF).read().strip()
    except Exception:
        pass
elif os.path.isdir(os.path.expanduser("~/storage")) or os.path.exists(os.path.expanduser("~/.termux")):
    try:
        if not os.path.exists(_TF) or open(_TF).read().strip() != TOKEN:
            open(_TF, "w").write(TOKEN); os.chmod(_TF, 0o600)
    except Exception:
        pass
if not TOKEN:
    sys.exit("Set BOT_TOKEN first")
# Optional: only these Telegram user ids may use the bot (comma separated). Empty = anyone.
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip()}
API = f"https://api.telegram.org/bot{TOKEN}/"
MAX_BYTES = 49 * 1024 * 1024  # Telegram bot upload limit is 50 MB
TERMS = """⚠️ إخلاء مسؤولية

• هذا البوت أداة تقنية فقط لتحميل فيديوهات متاحة للعامة.
• مالك البوت غير مسؤول عن أي استخدام للبوت في محتوى محرّم شرعًا أو غير قانوني، أو في انتهاك حقوق الملكية والنشر أو شروط استخدام المنصات.
• المستخدم وحده يتحمل المسؤولية الكاملة عمّا يحمّله وعن طريقة استخدامه وإعادة نشره.
• لا تحمّل أو تنشر محتوى لا تملك حق استخدامه.
• باستخدامك للبوت فأنت توافق على هذه الشروط.

———

⚠️ Disclaimer

• This bot is a technical tool for downloading publicly available videos only.
• The bot owner is not responsible for any use of the bot for content that is prohibited (haram) or illegal, or that violates copyright or the terms of any platform.
• The user alone is fully responsible for what they download, how they use it, and whether they re-post it.
• Do not download or share content you have no right to use.
• By using this bot you accept these terms."""
URL_RE = re.compile(r"https?://[^\s]+")
UA = {"User-Agent": "Mozilla/5.0"}


SESSION = requests.Session()


def tg(method, **kw):
    files = kw.pop("files", None)
    r = SESSION.post(API + method, data=kw, files=files, timeout=300 if files else 25)
    try:
        return r.json()
    except Exception:
        return {"ok": False}


def say(chat, text, **kw):
    return tg("sendMessage", chat_id=chat, text=text[:4000], **kw)


def is_tiktok(u):
    return "tiktok.com" in u


BOT_NAME = "@VoltSave_bot"
JOBS = {}      # key -> dict(url, path, meta, ts)
PENDING = {}   # chat -> job key waiting for a cut time range
_n = [0]
TIME_RE = re.compile(r"^\s*(\d+(?::\d+){0,2})\s*[-–]\s*(\d+(?::\d+){0,2})\s*$")


def esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def probe(path):
    try:
        o = json.loads(run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path]).stdout)
        v = next((x for x in o["streams"] if x["codec_type"] == "video"), {})
        return int(float(o["format"].get("duration", 0))), int(v.get("height", 0))
    except Exception:
        return 0, 0


def fmt_dur(sec):
    return "%02d:%02d" % divmod(int(sec), 60) if sec < 3600 else "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)


def platform(url):
    for k, v in (("tiktok", "تيك توك"), ("instagram", "إنستجرام"), ("facebook", "فيسبوك"), ("fb.watch", "فيسبوك"),
                 ("youtu", "يوتيوب"), ("pinterest", "بنترست"), ("pin.it", "بنترست"), ("twitter", "تويتر / X"), ("x.com", "تويتر / X"), ("reddit", "ريديت"), ("snapchat", "سناب شات"), ("threads", "ثريدز"), ("twitch", "تويتش"), ("likee", "لايكي"), ("soundcloud", "ساوندكلاود")):
        if k in url:
            return v
    return "الموقع"


TIMING = {}      # url -> {"api": s, "dl": s, "mb": MB, "src": name}
BULK_URLS = set()  # urls being fetched by a bulk job (lower quality, faster)


def tikwm_meta(url, hd=1):
    for attempt in range(3):
        r = requests.post("https://www.tikwm.com/api/", data={"url": url, "hd": hd}, timeout=25, headers=UA).json()
        d = r.get("data")
        if d:
            return d
        if "limit" in str(r.get("msg", "")).lower() and attempt < 2:
            time.sleep(1.5); continue
        raise RuntimeError(r.get("msg", "tikwm failed"))


def download_to(link, name):
    if link.startswith("/"):
        link = "https://www.tikwm.com" + link
    out = os.path.join(tempfile.mkdtemp(), name)
    with requests.get(link, stream=True, timeout=120, headers=UA) as resp:
        resp.raise_for_status()
        if int(resp.headers.get("Content-Length", 0) or 0) > 600 * 1024 * 1024:
            raise RuntimeError("الفيديو كبير جدًا (أكتر من 600MB)")
        t0 = time.time()
        with open(out, "wb") as f:
            for ch in resp.iter_content(1 << 16):
                f.write(ch)
                if time.time() - t0 > 100:
                    raise RuntimeError("timeout: download too slow")
    return out


FB_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
FB_LOGIN_MSG = ("الفيديو ده مش عام (فيسبوك بيطلب تسجيل دخول عشان يعرضه)، فمقدرش أحمّله. "
                "لو الفيديو عام، افتحه في المتصفح وانسخ اللينك المباشر وابعته، أو جرّب لينك تاني.")


def _walk_redirects(url, hops=6):
    """Follow redirects by hand so we still see the target when it ends on a login wall. Returns the last URL."""
    cur = url
    for _ in range(hops):
        r = requests.get(cur, allow_redirects=False, timeout=25, headers=FB_UA)
        loc = r.headers.get("location")
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            cur = requests.compat.urljoin(cur, loc)
            continue
        break
    return cur


def fb_candidates(url):
    """Other canonical forms of a Facebook video link (ids taken from login-wall / story.php redirects)."""
    from urllib.parse import urlparse, parse_qs, unquote
    out = []
    q = parse_qs(urlparse(url).query)
    nxt = unquote((q.get("next") or [""])[0])
    if nxt:
        q = parse_qs(urlparse(nxt).query)
    sid = (q.get("story_fbid") or q.get("v") or [None])[0]
    uid = (q.get("id") or [None])[0]
    if sid:
        out += ["https://www.facebook.com/watch/?v=%s" % sid, "https://www.facebook.com/reel/%s" % sid]
        if uid:
            out.append("https://www.facebook.com/%s/videos/%s" % (uid, sid))
    return out


def fb_og_url(url):
    """Facebook share links: Facebook sends a login wall to plain clients, but a link-preview bot gets the page with its canonical og:url."""
    import html as _h
    try:
        b = requests.get(url, headers={"User-Agent": "Twitterbot/1.0"}, timeout=25).text
        m = re.search(r'property="og:url" content="([^"]+)"', b)
        if m:
            u = _h.unescape(m.group(1))
            if "facebook.com" in u and "/login" not in u:
                return u
    except Exception as e:
        print("fb og:url failed:", str(e)[:100])
    return None


def resolve(url):
    """Follow redirects for short/share links (facebook.com/share/..., fb.watch, vm.tiktok, pin.it)."""
    if re.search(r"facebook\.com/share/|fb\.watch", url):
        og = fb_og_url(url)
        if og:
            return og
    if re.search(r"facebook\.com/share/|fb\.watch|vm\.tiktok|vt\.tiktok|pin\.it|t\.co/|/s/", url):
        try:
            last = _walk_redirects(url)
            if last and last != url:
                if "facebook.com" in url or "fb.watch" in url:
                    return last   # may be a login wall: get_video turns it into candidates / a clear message
                if "login" not in last:
                    return last
        except Exception as e:
            print("resolve failed:", e)
    return url


def _tikwm_job(url):
    t0 = time.time()
    bulk = url in BULK_URLS
    d = tikwm_meta(url, 0 if bulk else 1)
    t1 = time.time()
    path = download_to((d.get("play") if bulk else None) or d.get("hdplay") or d.get("play"), "video.mp4")
    t2 = time.time(); mb = os.path.getsize(path) / 1048576
    TIMING[url] = {"src": "tikwm", "api": round(t1 - t0, 1), "dl": round(t2 - t1, 1), "mb": round(mb, 1)}
    a = d.get("author") or {}
    return path, {"title": d.get("title", ""), "desc": d.get("title", ""), "user": a.get("nickname") or a.get("unique_id", ""),
                  "thumb": d.get("cover"), "ts": d.get("create_time")}


def _ytdlp_job(url):
    t0 = time.time()
    try:
        f, info = ytdlp_full(url)
    except Exception as e:
        TIMING.setdefault(url, {})["yerr"] = str(e).replace("\n", " ")[:80]
        raise
    TIMING.setdefault(url, {"src": "yt-dlp", "api": 0, "dl": round(time.time() - t0, 1), "mb": round(os.path.getsize(f) / 1048576, 1)})
    return f, {"title": info.get("title") or "", "desc": info.get("description") or info.get("title") or "",
               "user": info.get("uploader") or info.get("channel") or "", "thumb": info.get("thumbnail"), "ts": info.get("timestamp")}


TIK_SLOW = [False]   # tikwm was slow/failing last time -> start yt-dlp at once


def race_tiktok(url, total_timeout=100):
    """tikwm API first; yt-dlp joins after 2.5 s (at once if tikwm was slow or failed last time). First success wins."""
    import queue
    q = queue.Queue()
    def start(name, fn):
        def w():
            try:
                q.put((name, fn(url), None))
            except Exception as e:
                q.put((name, None, e))
        threading.Thread(target=w, daemon=True).start()
    start("tikwm", _tikwm_job)
    running, started_y, errs = 1, False, []
    t0 = time.time()
    while running:
        left = total_timeout - (time.time() - t0)
        if left <= 0:
            break
        try:
            name, res, e = q.get(timeout=min(0.01 if TIK_SLOW[0] else 2.5, left) if not started_y else left)
        except queue.Empty:
            if not started_y:
                start("ytdlp", _ytdlp_job); started_y = True; running += 1
            continue
        running -= 1
        if res:
            if name == "ytdlp":
                TIK_SLOW[0] = True      # yt-dlp beat tikwm: start it at once from now on
            elif time.time() - t0 < 4:
                TIK_SLOW[0] = False
            return res
        if name == "tikwm":
            TIK_SLOW[0] = True
        errs.append("%s: %s" % (name, str(e)[:100]))
        if not started_y:
            start("ytdlp", _ytdlp_job); started_y = True; running += 1
    raise RuntimeError("; ".join(errs) or "timeout (%ds)" % total_timeout)


def get_video(url):
    url = resolve(url)
    """Returns (path, meta) meta keys: title, desc, user, thumb, ts (unix)"""
    if is_tiktok(url):
        return race_tiktok(url)
    if re.search(r"(twitter|x)\.com/", url):
        try:
            m = re.search(r"/status/(\d+)", url)
            d = requests.get("https://api.fxtwitter.com/i/status/" + m.group(1), timeout=30, headers=UA).json()["tweet"]
            vids = (d.get("media") or {}).get("videos") or []
            photos = (d.get("media") or {}).get("photos") or []
            if photos and not vids:
                files = [download_to(p["url"], "photo%d.jpg" % i) for i, p in enumerate(photos[:10])]
                return files[0], {"title": d.get("text", ""), "desc": d.get("text", ""), "user": (d.get("author") or {}).get("name", ""),
                                  "thumb": None, "ts": d.get("created_timestamp"), "files": files}
            if vids:
                path = download_to(vids[0]["url"], "video.mp4")
                return path, {"title": d.get("text", ""), "desc": d.get("text", ""), "user": (d.get("author") or {}).get("name", ""),
                              "thumb": vids[0].get("thumbnail_url"), "ts": d.get("created_timestamp")}
        except Exception as e:
            print("fxtwitter failed:", e)
    if re.search(r"facebook\.com|fb\.watch|fb\.com", url):
        errs = []
        tries = [u for u in ([url] + fb_candidates(url)) if "/login" not in u.split("?")[0]]
        for t in tries:
            try:
                f, info = ytdlp_full(t)
                return f, {"title": info.get("title") or "", "desc": info.get("description") or info.get("title") or "",
                           "user": info.get("uploader") or info.get("channel") or "", "thumb": info.get("thumbnail"), "ts": info.get("timestamp")}
            except Exception as e:
                errs.append(str(e))
                print("fb yt-dlp failed:", t[:80], str(e)[:100])
        if any(k in " ".join(errs) for k in ("registered users", "Cannot parse data", "login", "Unsupported URL", "private")) or "/login" in url:
            raise RuntimeError(FB_LOGIN_MSG)
        raise RuntimeError(errs[-1][-150:] if errs else FB_LOGIN_MSG)
    try:
        f, info = ytdlp_full(url)
        return f, {"title": info.get("title") or "", "desc": info.get("description") or info.get("title") or "",
                   "user": info.get("uploader") or info.get("channel") or "", "thumb": info.get("thumbnail"),
                   "ts": info.get("timestamp")}
    except Exception as e:
        if "Sign in to confirm" in str(e):
            raise
        print("yt-dlp failed, trying direct url / gallery-dl:", str(e)[:100])
        try:
            import yt_dlp
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as y:
                info = y.extract_info(url, download=False)
            link = info.get("url") or (info.get("formats") or [{}])[-1].get("url")
            if link and not str(link).endswith(".m3u8"):
                return download_to(link, "video.mp4"), {"title": info.get("title") or "", "desc": info.get("description") or info.get("title") or "",
                        "user": info.get("uploader") or "", "thumb": info.get("thumbnail"), "ts": info.get("timestamp")}
        except Exception as e2:
            print("direct failed:", str(e2)[:100])
        return gdl(url)


def gdl(url):
    tmp = tempfile.mkdtemp()
    r = run([sys.executable, "-m", "gallery_dl", "-q", "-D", tmp, url])
    files = sorted(glob.glob(os.path.join(tmp, "*")))
    if not files:
        raise RuntimeError((r.stderr or "unsupported or private link")[-150:])
    return files[0], {"title": "", "desc": "", "user": "", "thumb": None, "ts": None, "files": files}


ENC_LOCK = threading.Lock()
STAGE = threading.local()


def stage(text):
    """Optional progress hook: handle_link sets STAGE.fn to edit the 'downloading' message."""
    fn = getattr(STAGE, "fn", None)
    if fn:
        try:
            fn(text)
        except Exception:
            pass


def run_ff(cmd, timeout=None):
    """ffmpeg with 1 thread and a global lock: one re-encode at a time (Render free tier has 512MB)."""
    cmd = list(cmd)
    if cmd and cmd[0] == "ffmpeg" and "-threads" not in cmd:
        cmd[1:1] = ["-threads", "1"]
        if "libx264" in cmd and "-x264-params" not in cmd:
            i = cmd.index("libx264")
            cmd[i + 1:i + 1] = ["-x264-params", "rc-lookahead=0:threads=1:sync-lookahead=0"]
    with ENC_LOCK:
        if timeout:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return run(cmd)


def ensure_h264(path):
    """Telegram and many phone galleries can't decode AV1/VP9/HEVC (black player / broken thumbnail).
    Re-encode to H.264+AAC mp4 when the downloaded video uses another codec."""
    try:
        if not path.lower().endswith((".mp4", ".mkv", ".webm", ".mov")):
            return path
        r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=codec_name", "-of", "csv=p=0", path])
        codec = (r.stdout or "").strip().lower().splitlines()[0].rstrip(",") if r.stdout and r.stdout.strip() else ""
        if codec not in ("av1", "vp9", "vp8"):     # h264/hevc play fine on phones and in Telegram; only AV1/VP9 break
            return path
        out = os.path.splitext(path)[0] + ".h264.mp4"
        stage("🎞 بحوّل الفيديو لصيغة تشتغل على كل الأجهزة...")
        if True:
            r = run_ff(["ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", path, "-vf", "scale=-2:'min(720,ih)'",
                     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
                     "-x264-params", "rc-lookahead=0:threads=1:sync-lookahead=0",
                     "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out], timeout=140)
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 10000:
            os.remove(path)
            print("re-encoded %s -> h264" % codec)
            return out
        print("h264 re-encode failed:", (r.stderr or "")[:100])
    except Exception as e:
        print("ensure_h264:", str(e)[:100])
        try:
            if "out" in dir() and os.path.exists(out):
                os.remove(out)
        except Exception:
            pass
    return path


def ytdlp_full(url):
    import yt_dlp
    tmp = tempfile.mkdtemp()
    opts = {"outtmpl": os.path.join(tmp, "%(id)s.%(ext)s"), "quiet": True, "noplaylist": True, "no_warnings": True,
            "merge_output_format": "mp4", "socket_timeout": 15, "retries": 2, "concurrent_fragment_downloads": 4,
            "format": ("b[vcodec~='^(h264|avc)'][height<=720]/bv*[vcodec~='^(h264|avc)'][height<=720]+ba[ext=m4a]/"
                       "b[ext=mp4][height<=720]/bv*[ext=mp4][height<=720]+ba[ext=m4a]/"
                       "bv*[height<=720]+ba/b")}
    if "tiktok.com" in url:   # TikTok lists its h264 files with odd heights; they are small anyway
        opts["format"] = "b[vcodec~='^(h264|avc)']/b[ext=mp4]/b"
    ck = os.environ.get("COOKIES_FILE")
    if ck and os.path.exists(ck):
        opts["cookiefile"] = ck
    yp = os.environ.get("YT_PROXY")
    if yp and re.search(r"(youtube\.com|youtu\.be)/", url):
        opts["proxy"] = yp
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True)
    f = sorted(glob.glob(os.path.join(tmp, "*")), key=os.path.getsize)[-1]
    return ensure_h264(f), info


def keyboard(key):
    return json.dumps({"inline_keyboard": [
        [{"text": "🎵 تحويل MP3", "callback_data": "mp3|" + key}, {"text": "✂️ قص مقطع", "callback_data": "cut|" + key}],
        [{"text": "📋 نسخ الكابشن / النص", "callback_data": "copy|" + key}, {"text": "🖼 الغلاف", "callback_data": "cover|" + key}],
        [{"text": "📉 720p", "callback_data": "q720|" + key}, {"text": "📉 480p", "callback_data": "q480|" + key}]]})


def cleanup_jobs():
    now = time.time()
    for k in [k for k, j in JOBS.items() if now - j["ts"] > 1800]:
        shutil.rmtree(os.path.dirname(JOBS[k]["path"]), ignore_errors=True)
        JOBS.pop(k, None)



def storage_root():
    """Phone storage as seen from Termux (needs: termux-setup-storage). Returns None if not available."""
    base = os.path.expanduser("~/storage/shared")
    return base if os.path.isdir(base) and os.access(base, os.W_OK) else None


def safe_name(t, default="video"):
    t = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", t or "").strip(" .")
    return (t[:60] or default)


def short_id(url, meta):
    if meta.get("ts"):
        try:
            return time.strftime("%Y%m%d", time.gmtime(int(meta["ts"])))
        except Exception:
            pass
    m = re.findall(r"(\d{8,})", url) or re.findall(r"[?&]v=([\w-]+)", url) or re.findall(r"/([\w-]{6,})/?$", url)
    return (m[-1] if m else "x")[-11:]


METHOD = [None]          # first indexing method that worked on this phone
INDEX_FAILS = [0]


def _run_t(cmd, timeout=8, stdin=None):
    """Run a command with a hard timeout so nothing can hang the bot."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=stdin)
    except subprocess.TimeoutExpired:
        log("timeout:", cmd[0])
    except Exception as e:
        log("cmd failed:", cmd[0], e)
    return None


def _rel_and_name(real):
    base = os.path.realpath(storage_root() or "/storage/emulated/0")
    rel = os.path.relpath(os.path.dirname(real), base).replace(os.sep, "/")
    return ("" if rel == "." else rel + "/"), os.path.basename(real)


def is_indexed(real):
    """Ask Android's MediaStore if the file is registered (that is what Gallery/Facebook/etc. use)."""
    content = shutil.which("content")
    if not content:
        return None
    rel, name = _rel_and_name(real)
    if "'" in name or "'" in rel:
        return None
    r = _run_t([content, "query", "--uri", "content://media/external/file", "--projection", "_id",
                "--where", "_display_name='%s' AND relative_path='%s'" % (name, rel)], 10)
    if r is None:
        return None
    return "Row:" in (r.stdout or "")


def _mime(path):
    e = os.path.splitext(path)[1].lower()
    return {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm", ".mov": "video/quicktime",
            ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp"}.get(e, "video/mp4")


def _insert_copy(real):
    """Re-create the file THROUGH MediaStore (like the Files app does): insert a row, write the bytes into it."""
    content = shutil.which("content")
    if not content:
        return False
    rel, name = _rel_and_name(real)
    mime = _mime(real)
    kind = "video" if mime.startswith("video") else "audio" if mime.startswith("audio") else "images"
    tmp = os.path.join(os.path.expanduser("~"), ".saveclip_tmp")
    os.makedirs(tmp, exist_ok=True)
    held = os.path.join(tmp, name)
    size = os.path.getsize(real)
    shutil.move(real, held)  # free the path, keep the original safe until verified
    ok = False
    try:
        uri = "content://media/external/%s/media" % kind
        r = _run_t([content, "insert", "--uri", uri, "--bind", "_display_name:s:" + name, "--bind", "mime_type:s:" + mime,
                    "--bind", "relative_path:s:" + rel.rstrip("/"), "--bind", "is_pending:i:1"], 15)
        if r is None or r.returncode != 0:
            return False
        q = _run_t([content, "query", "--uri", uri, "--projection", "_id", "--where",
                    "_display_name='%s' AND relative_path='%s'" % (name, rel)], 10)
        ids = re.findall(r"_id=(\d+)", (q.stdout if q else "") or "")
        if not ids:
            return False
        rid = ids[-1]
        with open(held, "rb") as fh:
            w = _run_t([content, "write", "--uri", "%s/%s" % (uri, rid)], max(30, size // (2 * 1024 * 1024) + 30), stdin=fh)
        if w is None or w.returncode != 0:
            return False
        _run_t([content, "update", "--uri", "%s/%s" % (uri, rid), "--bind", "is_pending:i:0"], 10)
        ok = os.path.exists(real) and os.path.getsize(real) == size
        return ok
    finally:
        if ok:
            try:
                os.remove(held)
            except Exception:
                pass
        elif not os.path.exists(real):
            shutil.move(held, real)  # put the original back, nothing is lost


def index_file(real, force=False):
    """Make ONE file visible to all apps. Returns the method name that worked, or None."""
    real = os.path.realpath(real)
    if not force and INDEX_FAILS[0] >= 2 and not METHOD[0]:
        return None   # nothing works on this phone: do not waste 30 s per file
    st = is_indexed(real)
    if st:
        return "already"
    scan, am, content = shutil.which("termux-media-scan"), shutil.which("am"), shutil.which("content")
    methods = []
    if scan:
        methods.append(("termux-media-scan", lambda: _run_t([scan, real], 10)))
    if am:
        methods.append(("am-broadcast", lambda: _run_t([am, "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                                                          "-d", "file://" + real], 8)))
    if content:
        methods.append(("content-scan", lambda: _run_t([content, "call", "--uri", "content://media", "--method", "scan_file",
                                                          "--arg", real], 8)))
        methods.append(("mediastore-copy", lambda: _insert_copy(real)))
    if METHOD[0]:
        methods.sort(key=lambda m: m[0] != METHOD[0])
    if st is None:          # cannot verify (no `content` tool): fire the scanners blindly
        for name, fn in methods[:2]:
            fn()
        return "unverified" if methods else None
    for name, fn in methods:
        if INDEX_FAILS[0] >= 3 and name != METHOD[0] and METHOD[0]:
            continue
        fn()
        time.sleep(0.8)
        if is_indexed(real):
            METHOD[0] = name
            INDEX_FAILS[0] = 0
            log("indexed with", name)
            return name
    INDEX_FAILS[0] += 1
    return None


def scan_media(target, limit=300, progress=None):
    """Index a file or every file in a folder, one by one (each step has a timeout). Returns (done, failed)."""
    real = os.path.realpath(target)
    files = [real] if os.path.isfile(real) else [os.path.join(r_, f) for r_, _, fs in os.walk(real) for f in fs
                                                  if not f.startswith(".")]
    done = failed = 0
    for i, f in enumerate(files[:limit], 1):
        if index_file(f):
            done += 1
        else:
            failed += 1
        if progress and i % 5 == 0:
            progress(i, len(files[:limit]))
    return done, failed


SCAN_SEEN = set()      # files already registered (or given up on) by the background indexer
SCAN_TRIES = {}
SCAN_FOLDERS = []
SCAN_EV = threading.Event()
SCAN_T = [None]
SCAN_START = threading.Lock()


def _scan_worker():
    while True:
        SCAN_EV.wait(); SCAN_EV.clear()
        for folder in list(SCAN_FOLDERS):
            try:
                for r_, _, fs in os.walk(folder):
                    for fn in sorted(fs):
                        f = os.path.join(r_, fn)
                        if fn.startswith(".") or f in SCAN_SEEN or fn.lower().endswith((".txt", ".part", ".ytdl")):
                            continue
                        if index_file(f, force=True):
                            SCAN_SEEN.add(f)
                        else:
                            SCAN_TRIES[f] = SCAN_TRIES.get(f, 0) + 1
                            if SCAN_TRIES[f] >= 3:
                                SCAN_SEEN.add(f); log("could not register", fn)
            except Exception as e:
                log("scan failed", repr(e)[:100])


def scan_soon(folder):
    """Background indexer: one persistent worker that registers every NEW file in the folder (each new video within seconds,
    even while a long scan is running). Never blocks a download."""
    with SCAN_START:
        if folder not in SCAN_FOLDERS:
            SCAN_FOLDERS.append(folder)
        if not (SCAN_T[0] and SCAN_T[0].is_alive()):
            SCAN_T[0] = threading.Thread(target=_scan_worker, daemon=True); SCAN_T[0].start()
    SCAN_EV.set()


def save_to_phone(path, meta, folder, idx=1, acct="video", url="", w=2, index=True):
    """Move the downloaded file into the phone gallery folder as <account>_<NN>_<date or id>.mp4"""
    os.makedirs(folder, exist_ok=True)
    nm = os.path.join(folder, ".nomedia")
    if os.path.exists(nm):
        try:
            os.remove(nm)
        except Exception:
            pass
    ext = os.path.splitext(path)[1] or ".mp4"
    base = "%s_%0*d_%s" % (re.sub(r"[^\w\-]+", "", acct)[:20] or "video", w, idx, short_id(url, meta))
    dest = os.path.join(folder, base + ext)
    i = 1
    while os.path.exists(dest):
        i += 1
        dest = os.path.join(folder, "%s-%d%s" % (base, i, ext))
    shutil.move(path, dest)
    shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    if index:
        scan_media(dest)
    return dest


def auto_save_gallery(path, meta, url):
    """Phone version only: keep a copy of every downloaded video in the gallery (DCIM/SaveClip). No-op on a server (no phone storage)."""
    try:
        root = storage_root()
        if not root or os.environ.get("AUTO_SAVE_GALLERY", "1") == "0":
            return None
        folder = os.path.join(root, "DCIM", "SaveClip")
        os.makedirs(folder, exist_ok=True)
        ext = os.path.splitext(path)[1] or ".mp4"
        base = "%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), short_id(url, meta))
        dest = os.path.join(folder, base + ext)
        shutil.copy2(path, dest)
        scan_media(dest)
        return dest
    except Exception as e:
        log("auto save failed:", str(e)[:120])
        return None


def friendly_error(msg, url=""):
    """Short, clear Arabic reason for a failed download."""
    m = (msg or "").lower()
    if any("\u0600" <= c <= "\u06ff" for c in (msg or "")[:30]):
        return msg.strip()      # already a clear Arabic message
    if "sign in to confirm" in m or "not a bot" in m:
        return "يوتيوب بيمنع التحميل من السيرفر — استخدم @VoltSave_bot لروابط يوتيوب."
    if "instagram.com" in (url or "") and ("login" in m or "redirect" in m or "cannot parse data" in m or "unable to extract" in m
                                          or "401" in m or "unauthor" in m or "forbidden" in m or "http error" in m):
        return ("إنستجرام حاليًا بيرفض التحميل من سيرفر البوت (أي طلب بيرجع لصفحة تسجيل دخول، وده من عند إنستجرام مش من البوت). "
                "جرّب تبعت اللينك تاني بعد شوية، أو حمّل الفيديو من تطبيق إنستجرام على موبايلك. باقي المنصات شغالة عادي.")
    if "login" in m or "registered users" in m or "private" in m or "log in" in m or "cannot parse data" in m:
        return "الفيديو ده خاص أو بيطلب تسجيل دخول، فمقدرش أحمّله. لازم يكون عام."
    if "blocked by network" in m or "you've been blocked" in m or "403" in m or "forbidden" in m:
        return "المنصة حاظرة سيرفر البوت مؤقتًا للينك ده. جرب بعد شوية أو لينك تاني."
    if "could not be found" in m or "notfounderror" in m:
        return "الفيديو ده اتحذف أو مش موجود. اتأكد من اللينك."
    if "unavailable" in m or "removed" in m or "deleted" in m or "not exist" in m or "404" in m or "no video" in m:
        return "الفيديو ده اتحذف أو مش متاح. اتأكد من اللينك."
    if "unsupported url" in m or "no video formats" in m or "unable to extract" in m:
        return "اللينك ده مش مدعوم أو مفيهوش فيديو. ابعت لينك فيديو مباشر."
    if "timeout" in m or "timed out" in m:
        return "التحميل أخد وقت طويل وانقطع. جرب تبعت اللينك تاني."
    if "429" in m or "too many" in m or "rate" in m:
        return "المنصة حاظرة الطلبات مؤقتًا. جرب بعد دقيقتين."
    if "geo" in m or "country" in m or "not available in your" in m:
        return "الفيديو ده محجوب في بلد السيرفر."
    if "age" in m and "restrict" in m:
        return "الفيديو ده للكبار فقط وبيطلب تسجيل دخول."
    return "حصل خطأ غير متوقع. جرب تبعت اللينك تاني بعد شوية."


def handle_link(chat, url, bulk=None, idx=1, acct="video", w=2):
    cleanup_jobs()
    wait = None if bulk else say(chat, "⏳ جاري التحميل...").get("result", {}).get("message_id")
    tg("sendChatAction", chat_id=chat, action="upload_video")
    if wait:
        STAGE.fn = lambda t: tg("editMessageText", chat_id=chat, message_id=wait, text=t)
    else:
        STAGE.fn = None
    try:
        path, meta = get_video(url)
        if wait:
            stage("📤 بجهّز الفيديو وبرفعه...")
        if bulk:
            dest = save_to_phone(path, meta, bulk, idx, acct, url, w, index=False)
            record_history(chat, url, meta, acct, idx, os.path.basename(dest))
            CAPT.setdefault(chat, {})[idx] = (url, (meta.get("desc") or meta.get("title") or "").strip(), os.path.basename(dest))
            return True
        size = os.path.getsize(path)
        if size > MAX_BYTES and not path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            say(chat, "الفيديو أكبر من 50MB، بصغّره تلقائيًا (720p)...")
            small = os.path.join(os.path.dirname(path), "small.mp4")
            dur0, _ = probe(path)
            if dur0 and dur0 <= 900:
                run_ff(["ffmpeg", "-y", "-i", path, "-vf", "scale=-2:'min(720,ih)'", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "28", "-maxrate", "2M", "-bufsize", "4M", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", small])
            if os.path.exists(small) and os.path.getsize(small) <= MAX_BYTES:
                os.replace(small, path); size = os.path.getsize(path)
            else:
                say(chat, "الفيديو طويل أو كبير ومقدرتش أصغّره تحت 50MB (حد تليجرام للبوتات). جرب فيديو أقصر.")
                shutil.rmtree(os.path.dirname(path), ignore_errors=True)
                return
        if path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            files = [f for f in meta.get("files", [path]) if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))][:10]
            for f in files:
                auto_save_gallery(f, meta, url)
            for i, f in enumerate(files):
                with open(f, "rb") as fh:
                    tg("sendPhoto", chat_id=chat, caption=("✅ تم التحميل من %s\n🤖 %s" % (platform(url), BOT_NAME)) if i == 0 else "",
                       files={"photo": fh})
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)
            return
        dur, h = probe(path)
        _n[0] += 1
        key = str(_n[0])
        JOBS[key] = {"url": url, "path": path, "meta": meta, "ts": time.time()}
        record_history(chat, url, meta)
        desc = (meta.get("desc") or "").strip()
        lines = ["✅ <b>تم التحميل بنجاح من %s</b>\n" % platform(url)]
        if meta.get("title"):
            lines.append("🎬 <b>العنوان:</b> " + esc(meta["title"].split("\n")[0][:80]))
        if desc:
            short = desc.replace("\n", " ")
            lines.append("📝 <b>الكابشن:</b> " + esc(short[:140]) + ("..." if len(short) > 140 else ""))
        if meta.get("user"):
            lines.append("👤 <b>الحساب:</b> " + esc(meta["user"][:40]))
        if dur:
            lines.append("⏱ <b>المدة:</b> " + fmt_dur(dur))
        if h:
            lines.append("🎞 <b>الجودة:</b> %dp" % h)
        if meta.get("ts"):
            lines.append("🕒 <b>الوقت:</b> " + time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(meta["ts"]))))
        lines.append("\n🤖 بواسطة: " + BOT_NAME)
        caption = "\n".join(lines)[:1024]
        with open(path, "rb") as fh:
            if h == 0:      # audio only (SoundCloud etc.): send as audio, not as a black video
                tg("sendAudio", chat_id=chat, caption=caption, parse_mode="HTML",
                   title=(meta.get("title") or "audio")[:60], performer=(meta.get("user") or "")[:40], files={"audio": fh})
            else:
                tg("sendVideo", chat_id=chat, caption=caption, parse_mode="HTML", reply_markup=keyboard(key),
                   supports_streaming="true", files={"video": fh})
        auto_save_gallery(path, meta, url)
        if desc:
            threading.Thread(target=send_copy, args=(chat, desc), daemon=True).start()
    except Exception as e:
        msg = str(e)
        if bulk:
            print("bulk item failed:", msg[:120], flush=True)
            LAST_ERR[(chat, idx)] = msg.strip().replace("\n", " ")[:140]
            return False
        print("download failed:", platform(url), msg[:200].replace("\n", " "), flush=True)
        say(chat, "❌ " + friendly_error(msg, url))
    finally:
        if wait:
            tg("deleteMessage", chat_id=chat, message_id=wait)


def send_copy(chat, desc):
    say(chat, "📋 الوصف والهاشتاجات (اضغط على النص لنسخه):\n\n<code>" + esc(desc[:3500]) + "</code>", parse_mode="HTML")


def do_mp3(chat, job):
    out = os.path.join(os.path.dirname(job["path"]), "audio.mp3")
    run_ff(["ffmpeg", "-y", "-i", job["path"], "-vn", "-b:a", "192k", out])
    if not os.path.exists(out) or os.path.getsize(out) < 2000:
        say(chat, "❌ الفيديو ده مفيهوش صوت."); return
    if os.path.getsize(out) > MAX_BYTES:
        say(chat, "❌ ملف الصوت أكبر من 50MB (حد تليجرام للبوتات)."); return
    with open(out, "rb") as fh:
        tg("sendAudio", chat_id=chat, title=(job["meta"].get("title") or "audio")[:60], performer=job["meta"].get("user", "")[:40],
           caption="🤖 " + BOT_NAME, files={"audio": fh})


def do_cover(chat, job):
    thumb = job["meta"].get("thumb")
    out = None
    try:
        if thumb:
            out = download_to(thumb, "cover.jpg")
    except Exception:
        out = None
    if not out:
        out = os.path.join(os.path.dirname(job["path"]), "cover.jpg")
        run(["ffmpeg", "-y", "-ss", "1", "-i", job["path"], "-frames:v", "1", out])
    if os.path.exists(out):
        with open(out, "rb") as fh:
            tg("sendPhoto", chat_id=chat, caption="🖼 الغلاف", files={"photo": fh})
    else:
        say(chat, "❌ ما لقيتش غلاف.")


def do_quality(chat, job, h):
    out = os.path.join(os.path.dirname(job["path"]), "q%d.mp4" % h)
    run_ff(["ffmpeg", "-y", "-i", job["path"], "-vf", "scale=-2:'min(%d,ih)'" % h, "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "26", "-c:a", "aac", "-movflags", "+faststart", out])
    if os.path.exists(out) and os.path.getsize(out) <= MAX_BYTES:
        with open(out, "rb") as fh:
            tg("sendVideo", chat_id=chat, caption="📉 %dp - حجم أقل: %.1f MB\n🤖 %s" % (h, os.path.getsize(out) / 1048576, BOT_NAME),
               supports_streaming="true", files={"video": fh})
    else:
        say(chat, "❌ فشل تقليل الجودة.")


def to_sec(t):
    p = [int(x) for x in t.split(":")]
    sec = 0
    for x in p:
        sec = sec * 60 + x
    return sec


def do_cut(chat, job, a, b):
    s, e = to_sec(a), to_sec(b)
    dur, _ = probe(job["path"])
    if e <= s or e - s > 180 or (dur and s >= dur):
        say(chat, "الوقت غلط. اكتبه كده: 0:05-0:20 (الحد الأقصى 3 دقايق، والفيديو مدته %s)." % fmt_dur(dur)); return
    out = os.path.join(os.path.dirname(job["path"]), "clip.mp4")
    run_ff(["ffmpeg", "-y", "-ss", str(s), "-to", str(e), "-i", job["path"], "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "23", "-c:a", "aac", "-movflags", "+faststart", out])
    if os.path.exists(out) and os.path.getsize(out) <= MAX_BYTES:
        with open(out, "rb") as fh:
            tg("sendVideo", chat_id=chat, caption="✂️ المقطع %s-%s\n🤖 %s" % (a, b, BOT_NAME), supports_streaming="true", files={"video": fh})
    else:
        say(chat, "❌ فشل القص.")



# ---------- تحميل حساب كامل (قسم منفصل) ----------
CAPT = {}      # chat -> {NN: (url, caption, filename)}
OWNERS = {x.strip().lower().lstrip("@") for x in os.environ.get("OWNER_USERNAMES", "sheta28").split(",") if x.strip()}
MODE = {}      # chat -> "account" (waiting for a profile link)
LISTS = {}     # chat -> {"urls": [...], "name": str}
STOP = set()   # chats that asked to stop
BULK_LIMITS = (5, 10, 20, 50)
BULK_WORKERS = 3   # videos downloaded at the same time
ERRS = {}
LAST_ERR = {}     # chat -> last per-video error text
VIDEO_TIMEOUT = 200  # seconds per video before it is skipped
BULK_DELAY = 1.0  # seconds between sends (Telegram flood limit is ~20 msgs/min per chat)


def profile_kind(url):
    u = url.lower().split("?")[0]
    if re.search(r"tiktok\.com/@[^/]+/?$", u):
        return "tiktok"
    if re.search(r"youtube\.com/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)(/(videos|shorts))?/?$", u):
        return "youtube"
    if re.search(r"instagram\.com/(?!p/|reel/|reels/|stories/|tv/|explore/)[a-z0-9_.]+/?(reels/?)?$", u):
        return "instagram"
    if re.search(r"(twitter|x)\.com/(?!i/)[a-z0-9_]+/?$", u):
        return "twitter"
    return None


def _ydl_opts(extra=None):
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "socket_timeout": 20}
    ck = os.environ.get("COOKIES_FILE")
    if ck and os.path.exists(ck):
        opts["cookiefile"] = ck
    opts.update(extra or {})
    return opts


def _entries_to_urls(info, kind):
    urls = []
    for e in (info.get("entries") or []):
        if not e:
            continue
        link = e.get("url") or e.get("webpage_url")
        if link and link.startswith("http"):
            urls.append(link)
        elif e.get("id") and kind == "tiktok":
            urls.append("https://www.tiktok.com/@%s/video/%s" % (info.get("uploader_id") or info.get("id", ""), e["id"]))
        elif e.get("id") and kind == "youtube":
            urls.append("https://www.youtube.com/watch?v=" + e["id"])
    return urls


def norm_profile_url(url):
    kind = profile_kind(url)
    if kind == "youtube" and not re.search(r"/(videos|shorts)/?$", url.split("?")[0]):
        url = url.split("?")[0].rstrip("/") + "/videos"
    return url, kind


def list_profile(url, n):
    """Quick check: (name, first n video urls). Raises if unreadable."""
    import yt_dlp
    url, kind = norm_profile_url(url)
    with yt_dlp.YoutubeDL(_ydl_opts({"playlistend": n})) as y:
        info = y.extract_info(url, download=False)
    return (info.get("title") or info.get("uploader") or info.get("id") or ""), _entries_to_urls(info, kind)[:n]


LIST_CAP = 2000   # safety cap for "all"
LIST_STEP = 50    # profile listing page size


def vid_id(u):
    m = re.search(r"/video/(\d+)|[?&]v=([\w-]{6,})|youtu\.be/([\w-]{6,})|/shorts/([\w-]{6,})", u or "")
    return next((g for g in m.groups() if g), None) if m else (u or "").split("?")[0].rstrip("/")


def acct_history(chat, handle):
    """(set of video ids already saved from this account, highest NN used). Only bulk-saved entries (with an NN) count."""
    ids, top = set(), 0
    hl = (handle or "").lower()
    for e in _hist_load().get(str(chat), []):
        if e.get("nn") and (e.get("acct") or "").lower() == hl:
            ids.add(vid_id(e.get("url")))
            top = max(top, int(e["nn"]))
    return ids, top


def list_profile_paged(chat, url, k, progress=None, skip=None):
    """Page through the profile LIST_STEP at a time (k=None means all, up to LIST_CAP).
    Each page retries; if a page keeps failing we keep what we have. Returns (urls, complete, note). /stop aborts listing."""
    import yt_dlp
    url, kind = norm_profile_url(url)
    want = k or LIST_CAP
    skip = skip or set()
    urls, seen, start, note, complete, skipped = [], set(), 1, "", True, 0
    while len(urls) < want and start <= LIST_CAP:
        if chat in STOP:
            STOP.discard(chat); return urls, False, "stopped", skipped
        end = start + LIST_STEP - 1
        chunk, err = None, None
        for attempt in range(3):
            try:
                with yt_dlp.YoutubeDL(_ydl_opts({"playlist_items": "%d-%d" % (start, end), "socket_timeout": 25})) as y:
                    info = y.extract_info(url, download=False)
                chunk = _entries_to_urls(info, kind)
                break
            except Exception as e:
                err = str(e)[:120]
                if "out of range" in err.lower() or "no video" in err.lower():
                    chunk = []; break
                time.sleep(3 * (attempt + 1))
        if chunk is None:
            note = "تعذّر قراءة باقي الفيديوهات (%s)" % err; complete = False; break
        new = 0
        for u in chunk:
            vid = vid_id(u)
            if vid in seen:
                continue
            seen.add(vid); new += 1
            if vid in skip:
                skipped += 1
            else:
                urls.append(u)
        if progress:
            progress(len(urls), skipped)
        if len(chunk) < LIST_STEP or not new:
            break   # reached the end of the profile
        start = end + 1
    return urls[:want], complete, note, skipped


def account_menu(chat):
    MODE[chat] = "account"
    say(chat, "📥 <b>تحميل حساب كامل</b>\nابعتلي لينك الحساب (بروفايل) وهحفظ لك آخر فيديوهاته على موبايلك مباشرة (في المعرض، فولدر باسم الحساب). تليجرام هيبقى فيه تقدم التحميل بس.\n\n"
              "تقدر تختار 10 / 20 / 50 / 100 / 200 / 500 أو الكل.\nالمدعوم: TikTok · YouTube (قناة)\nإنستجرام وفيسبوك وتويتر بيحتاجوا تسجيل دخول وغير مدعومين دلوقتي.\n"
              "للإلغاء: /cancel", parse_mode="HTML")


def handle_profile_link(chat, url):
    kind = profile_kind(url)
    if kind in ("instagram", "twitter") or not kind:
        MODE.pop(chat, None)
        say(chat, "❌ اللينك ده مش بروفايل مدعوم. المدعوم: حساب TikTok أو قناة YouTube (مثال: tiktok.com/@name).\n"
                  "إنستجرام وتويتر بيحتاجوا تسجيل دخول وما ينفعش بدون حساب."); return
    m = say(chat, "🔎 بدور على فيديوهات الحساب...").get("result", {}).get("message_id")
    try:
        name, urls = list_profile(url, 5)
    except Exception as e:
        MODE.pop(chat, None)
        say(chat, "❌ ما قدرتش أقرا الحساب (ممكن خاص أو المنصة بتمنع). " + str(e)[:150]); return
    finally:
        if m:
            tg("deleteMessage", chat_id=chat, message_id=m)
    if not urls:
        MODE.pop(chat, None)
        say(chat, "❌ ما لقيتش فيديوهات عامة في الحساب ده."); return
    MODE.pop(chat, None)
    hm = re.search(r"@([^/?]+)|channel/([^/?]+)|/c/([^/?]+)|/user/([^/?]+)", url)
    LISTS[chat] = {"url": url, "name": name, "handle": next((g for g in (hm.groups() if hm else ()) if g), "")}
    row1 = [{"text": "آخر %d" % k, "callback_data": "bulk|%d" % k} for k in (10, 20, 50)]
    row2 = [{"text": "آخر %d" % k, "callback_data": "bulk|%d" % k} for k in (100, 200, 500)]
    row3 = [{"text": "📚 الكل", "callback_data": "bulk|all"}, {"text": "❌ إلغاء", "callback_data": "bulk|0"}]
    say(chat, "✅ لقيت حساب: <b>%s</b>\nعايز تنزّل كام فيديو (الأحدث الأول)؟\n⚠️ الأرقام الكبيرة ممكن تاخد وقت طويل، ويفضل الموبايل على الشاحن. تقدر توقف بـ /stop وتكمّل بعدين بـ /resume." % esc(name[:40]),
        parse_mode="HTML", reply_markup=json.dumps({"inline_keyboard": [row1, row2, row3]}))


def send_captions(chat, folder, acct, urls, w=2, base=0):
    """<account>_captions.txt: same NN as the video files, with the original caption + hashtags. Saved next to the videos and sent here."""
    caps = CAPT.pop(chat, {})
    if not caps:
        return
    name = "%s_captions.txt" % (re.sub(r"[^\w\-]+", "", acct)[:20] or "account")
    out = []
    for i in sorted(caps):
        url, text, fn = caps[i]
        out.append("%0*d | %s\n%s\n%s\n\n==========\n" % (w, i, fn, url, text or "(بدون وصف)"))
    miss = [i for i in range(base + 1, base + len(urls) + 1) if i not in caps]
    if miss:
        out.append("لم يتم تحميل: " + ", ".join("%0*d" % (w, i) for i in miss) + "\n")
    body = "\n".join(out)
    try:
        with open(os.path.join(folder, name), "a" if base else "w", encoding="utf-8") as f:
            f.write(("\n" if base else "") + body)
        tmp = os.path.join(tempfile.mkdtemp(), name)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        with open(tmp, "rb") as fh:
            tg("sendDocument", chat_id=chat, caption="📝 الكابشنز والهاشتاجات (نفس أرقام الفيديوهات)", files={"document": fh})
        shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
    except Exception as e:
        log("captions failed", e)


BULK_FILE = os.path.expanduser("~/.saveclip_bulk.json")
BULK_LOCK = threading.Lock()
RUNNING = set()


def bulk_save(chat, job):
    with BULK_LOCK:
        try:
            d = json.load(open(BULK_FILE, encoding="utf-8"))
        except Exception:
            d = {}
        if job is None:
            d.pop(str(chat), None)
        else:
            d[str(chat)] = job
        tmp = BULK_FILE + ".tmp"
        json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, BULK_FILE)


def bulk_load(chat):
    try:
        return json.load(open(BULK_FILE, encoding="utf-8")).get(str(chat))
    except Exception:
        return None


def run_bulk(chat, k):
    """k: int count, 'all', or 0 to cancel. Lists the profile page by page, then downloads with a resumable job file."""
    st = LISTS.pop(chat, None)
    if k == 0:
        say(chat, "تم الإلغاء."); return
    if not st:
        say(chat, "انتهت الجلسة. ابدأ من /account"); return
    if chat in RUNNING:
        LISTS[chat] = st; say(chat, "في تحميل شغال دلوقتي. استنى يخلص أو اضغط /stop."); return
    root = storage_root()
    if not root:
        LISTS[chat] = st
        say(chat, "📁 مفيش صلاحية لمساحة الموبايل. في Termux اكتب:\ntermux-setup-storage\nواضغط Allow، وبعدين اضغط الزرار تاني (أو /account من الأول)."); return
    RUNNING.add(chat)
    try:
        STOP.discard(chat)
        want = None if k == "all" else int(k)
        lm = say(chat, "🔎 بجمع قايمة الفيديوهات (%s)... ممكن ياخد وقت. للإيقاف: /stop" % ("الكل" if want is None else want)).get("result", {}).get("message_id")

        acct = st.get("handle") or st["name"]
        skip, top = acct_history(chat, acct)

        def prog(n, sk=0):
            if lm:
                tg("editMessageText", chat_id=chat, message_id=lm, text="🔎 اتجمّع %d فيديو جديد (اتخطيت %d نزّلتهم قبل كده)... للإيقاف: /stop" % (n, sk))
        urls, complete, note, skipped = list_profile_paged(chat, st["url"], want, prog, skip)
        if not urls:
            if note == "stopped":
                say(chat, "⛔ اتوقف قبل ما يبدأ التحميل."); return
            say(chat, ("✅ مفيش فيديوهات جديدة. اتخطيت %d نزّلتهم قبل كده." % skipped) if skipped and complete else ("❌ ما قدرت أجمع فيديوهات. " + note)); return
        if note == "stopped":
            say(chat, "⛔ اتوقف قبل ما يبدأ التحميل."); return
        if lm:
            tg("editMessageText", chat_id=chat, message_id=lm, text="✅ اتجمّع %d فيديو جديد%s%s" % (len(urls), ("، اتخطيت %d نزّلتهم قبل كده" % skipped) if skipped else "", ("\n⚠️ " + note + ". هنزّل اللي اتجمع.") if note else ""))
        job = {"url": st["url"], "name": st["name"], "handle": st.get("handle", ""), "urls": urls, "done": [], "failed": [],
               "base": top, "skipped": skipped, "w": 3 if top + len(urls) > 99 else 2, "folder": safe_name(st["name"], "account"), "captions": {}}
        bulk_save(chat, job)
        bulk_download(chat, job, root)
    finally:
        RUNNING.discard(chat)


def resume_bulk(chat):
    job = bulk_load(chat)
    if not job:
        say(chat, "مفيش تحميل متوقف أكمله. ابدأ من /account."); return
    if chat in RUNNING:
        say(chat, "في تحميل شغال دلوقتي."); return
    root = storage_root()
    if not root:
        say(chat, "📁 مفيش صلاحية لمساحة الموبايل. في Termux اكتب: termux-setup-storage"); return
    RUNNING.add(chat)
    try:
        STOP.discard(chat)
        left = len(job["urls"]) - len(job["done"])
        say(chat, "▶️ بكمّل من حيث وقفت: باقي %d من %d." % (left, len(job["urls"])))
        bulk_download(chat, job, root)
    finally:
        RUNNING.discard(chat)


def bulk_download(chat, job, root):
    urls, w, base, skipped = job["urls"], job.get("w", 2), job.get("base", 0), job.get("skipped", 0)
    folder = os.path.join(root, "DCIM", "SaveClip", job["folder"])
    acct = job.get("handle") or job["name"]
    CAPT[chat] = {int(i): tuple(v) for i, v in job.get("captions", {}).items()}
    total = len(urls)
    head = say(chat, "⏳ بدأت تحميل %d فيديو جديد على موبايلك في:\nDCIM/SaveClip/%s%s\nللإيقاف: /stop (وتكمّل بعدين بـ /resume)" % (total, esc(job["folder"]), ("\n(اتخطيت %d نزّلتهم قبل كده، الترقيم بيكمّل من %d)" % (skipped, base + 1)) if skipped or base else "")).get("result", {}).get("message_id")
    done = set(job["done"])
    failed = set(job.get("failed", []))
    fails_in_row = 0
    BULK_URLS.update(urls)
    scan_soon(folder)   # on /resume: make the videos from the earlier run visible too
    lock = threading.Lock()
    state = {"active": {}, "last": "", "stop": False, "abort": False}
    todo = [i for i in range(1, total + 1) if i not in done]

    def one(i):
        u = urls[i - 1]
        t0 = time.time()
        with lock:
            state["active"][i] = t0
        err = None
        try:
            ok = handle_link(chat, u, bulk=folder, idx=base + i, acct=acct, w=w)
            if not ok:
                err = LAST_ERR.pop((chat, base + i), "سبب غير معروف")
        except Exception as e:
            ok, err = False, str(e)[:140]
        el = time.time() - t0
        tm = TIMING.pop(u, {})
        with lock:
            state["active"].pop(i, None)
            if ok:
                done.add(i); failed.discard(i)
                state["fails"] = 0
                spd = (tm.get("mb", 0) / tm["dl"]) if tm.get("dl") else 0
                state["last"] = "آخر فيديو %d: %.0f ث (%s: api %.1f ث + تحميل %.1f ث، %.1f MB، %.2f MB/ث)%s" % (
                    base + i, el, tm.get("src", "?"), tm.get("api", 0), tm.get("dl", 0), tm.get("mb", 0), spd,
                    ("\nyt-dlp: " + tm["yerr"]) if tm.get("yerr") else "")
                job["done"], job["failed"] = sorted(done), sorted(failed)
            else:
                failed.add(i)
                state["fails"] = state.get("fails", 0) + 1
                state["last"] = "فيديو %d فشل بعد %.0f ث" % (base + i, el)
                job["done"], job["failed"] = sorted(done), sorted(failed)
                if state["fails"] >= 8:
                    state["abort"] = True
            job["captions"] = {str(k): list(v) for k, v in CAPT.get(chat, {}).items()}
            bulk_save(chat, job)
        if not ok:
            say(chat, "⚠️ فيديو %d فشل: %s" % (base + i, esc(err)[:160]))
        else:
            scan_soon(folder)   # gallery shows each video within seconds, without slowing the downloads

    import queue as _q
    pending = _q.Queue()
    for i in todo:
        pending.put(i)

    def worker():
        while not state["stop"] and not state["abort"]:
            try:
                i = pending.get_nowait()
            except _q.Empty:
                return
            one(i)
            time.sleep(BULK_DELAY)

    workers = [threading.Thread(target=worker, daemon=True) for _ in range(BULK_WORKERS)]
    for t in workers:
        t.start()
    t_all = time.time()
    while True:
        time.sleep(4)
        with lock:
            if pending.empty() and not state["active"]:
                break
        if chat in STOP:
            STOP.discard(chat); state["stop"] = True
        now = time.time()
        with lock:
            for i, t0 in list(state["active"].items()):
                if now - t0 > VIDEO_TIMEOUT:   # give up on this one; its thread is left to finish by itself
                    state["active"].pop(i, None); failed.add(i)
                    state["fails"] = state.get("fails", 0) + 1
                    say(chat, "⚠️ فيديو %d فشل: timeout بعد %d ثانية، اتخطّيته" % (base + i, VIDEO_TIMEOUT))
                    nw = threading.Thread(target=worker, daemon=True); nw.start(); workers.append(nw)
            act = ", ".join("%d (%d ث)" % (base + i, now - t0) for i, t0 in sorted(state["active"].items()))
            txt = "⏳ تحميل %d / %d  | نجح %d، فشل %d\nشغال دلوقتي: %s\n%s\nللإيقاف: /stop" % (len(done) + len(failed), total, len(done), len(failed), act or "-", state["last"])
        if head:
            tg("editMessageText", chat_id=chat, message_id=head, text=txt)
        if state["stop"] or state["abort"]:
            break
    BULK_URLS.difference_update(urls)
    if state["stop"] or state["abort"]:
        threading.Thread(target=scan_media, args=(folder, 300), daemon=True).start()
        if state["stop"]:
            say(chat, "⛔ اتوقف. نزل %d من %d. اكتب /resume عشان تكمّل." % (len(done), total))
        else:
            say(chat, "⚠️ 8 فيديوهات ورا بعض فشلوا (ممكن النت أو المنصة بتحجب). وقفت مؤقتًا. اكتب /resume بعد شوية عشان تكمّل من هنا.")
        return
    send_captions(chat, folder, acct, urls, w, base)
    sc_done, sc_fail = scan_media(folder, 300)
    sc = sc_done > 0 or sc_fail == 0
    bulk_save(chat, None)
    if head:
        tg("editMessageText", chat_id=chat, message_id=head, text=("" if sc else "⚠️ الملفات اتحفظت بس ما اتسجلتش في النظام (مش هتظهر في فيسبوك/الاستوديو). جرب /rescan.\n") + "✅ خلص: اتحفظ %d من %d%s\n📁 في المعرض: DCIM/SaveClip/%s" % (len(done), total, (("، فشل %d" % len(failed)) if failed else "") + (("، واتخطيت %d نزّلتهم قبل كده" % skipped) if skipped else ""), job["folder"]))
    if failed:
        say(chat, "الفيديوهات اللي فشلت: " + ", ".join("%0*d" % (w, base + i) for i in sorted(failed)))



# ---------- سجل التحميلات (محفوظ في ملف) ----------
HIST_FILE = os.path.expanduser("~/.saveclip_history.json")
HIST_LOCK = threading.Lock()
HIST_MAX = 300


def _hist_load():
    try:
        return json.load(open(HIST_FILE, encoding="utf-8"))
    except Exception:
        return {}


def record_history(chat, url, meta, acct="", nn=None, fname=""):
    try:
        with HIST_LOCK:
            h = _hist_load()
            lst = h.setdefault(str(chat), [])
            nid = (lst[-1]["id"] + 1) if lst else 1
            lst.append({"id": nid, "ts": int(time.time()), "url": url, "plat": platform(url), "acct": acct or meta.get("user", ""),
                        "nn": nn, "file": fname, "title": (meta.get("title") or "").strip()[:200],
                        "desc": (meta.get("desc") or meta.get("title") or "").strip()[:4000]})
            h[str(chat)] = lst[-HIST_MAX:]
            tmp = HIST_FILE + ".tmp"
            json.dump(h, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
            os.replace(tmp, HIST_FILE)
    except Exception as e:
        log("history save failed", e)


def history_page(chat, offset=0, per=8):
    lst = list(reversed(_hist_load().get(str(chat), [])))
    if not lst:
        say(chat, "📜 السجل فاضي. نزّل فيديو الأول."); return
    page = lst[offset:offset + per]
    rows = []
    for e in page:
        label = "%s%s · %s" % (("%02d " % e["nn"]) if e.get("nn") else "", (e.get("acct") or e["plat"])[:14], (e.get("title") or e["plat"]).replace("\n", " ")[:28])
        rows.append([{"text": label, "callback_data": "hist|%d" % e["id"]}])
    nav = []
    if offset + per < len(lst):
        nav.append({"text": "⬅️ الأقدم", "callback_data": "histp|%d" % (offset + per)})
    if offset > 0:
        nav.append({"text": "الأحدث ➡️", "callback_data": "histp|%d" % max(0, offset - per)})
    if nav:
        rows.append(nav)
    say(chat, "📜 <b>آخر التحميلات</b> (%d-%d من %d)\nاختار واحد عشان تاخد الكابشن والهاشتاجات كاملين:" % (offset + 1, offset + len(page), len(lst)),
        parse_mode="HTML", reply_markup=json.dumps({"inline_keyboard": rows}))


def history_item(chat, hid):
    for e in _hist_load().get(str(chat), []):
        if e["id"] == hid:
            head = "📌 %s%s · %s\n%s\n%s" % (("%02d " % e["nn"]) if e.get("nn") else "", e.get("acct") or "", e["plat"], e["url"],
                                           time.strftime("%Y-%m-%d %H:%M", time.localtime(e["ts"])))
            say(chat, esc(head) + "\n\n<code>" + esc(e.get("desc") or "(بدون وصف)") + "</code>", parse_mode="HTML",
                disable_web_page_preview="true")
            return
    say(chat, "ما لقيتش العنصر ده في السجل.")


def on_callback(q):
    tg("answerCallbackQuery", callback_query_id=q["id"])
    chat = q["message"]["chat"]["id"]
    if ALLOWED and q["from"]["id"] not in ALLOWED:
        return
    act, _, key = q.get("data", "").partition("|")
    if act == "hist":
        history_item(chat, int(key or 0)); return
    if act == "histp":
        history_page(chat, int(key or 0)); return
    if act == "bulk":
        threading.Thread(target=run_bulk, args=(chat, key if key == "all" else int(key or 0)), daemon=True).start()
        return
    job = JOBS.get(key)
    if not job or not os.path.exists(job["path"]):
        say(chat, "انتهت صلاحية الفيديو ده (بعد 30 دقيقة). ابعت اللينك تاني."); return
    if act == "mp3":
        do_mp3(chat, job)
    elif act == "cover":
        do_cover(chat, job)
    elif act == "copy":
        send_copy(chat, (job["meta"].get("desc") or job["meta"].get("title") or "(مفيش وصف)"))
    elif act in ("q720", "q480"):
        do_quality(chat, job, int(act[1:]))
    elif act == "cut":
        PENDING[chat] = key
        say(chat, "✂️ ابعت وقت البداية والنهاية كده:\n<code>0:05-0:20</code>\n(الحد الأقصى 3 دقايق)", parse_mode="HTML")


def is_owner(m):
    return (m.get("from", {}).get("username") or "").lower() in OWNERS


OWNER_ONLY = "🔒 تحميل الحسابات وحفظها على الموبايل متاح لصاحب البوت فقط. تحميل الفيديوهات العادية متاح للكل: ابعت لينك."


# ---------- users counter (persisted) ----------
USERS_FILE = os.environ.get("USERS_FILE") or os.path.join(os.path.expanduser("~"), "saveclip_users.json")
STORE_CHAT = os.environ.get("STORE_CHAT")   # optional private channel id: durable backup on Telegram itself (free)
USERS = {}          # str(chat_id) -> first_seen unix time
_ULOCK = threading.Lock()
_USAVE = {"dirty": False}
_RESTORED = {"ok": False}   # the Telegram backup must be read successfully before we may overwrite it
STORE_STATE = os.environ.get("STORE_STATE") or os.path.join(os.path.dirname(USERS_FILE), "saveclip_store.json")


def _store_ids_load():
    """Message ids of the backups we keep in the channel, oldest first."""
    try:
        with open(STORE_STATE) as f:
            return [int(x) for x in (json.load(f).get("ids") or [])]
    except Exception:
        return []


def _store_ids_save(ids):
    try:
        with open(STORE_STATE, "w") as f:
            json.dump({"ids": [int(i) for i in ids]}, f)
    except Exception as e:
        print("store state save failed:", str(e)[:80], flush=True)



def _fetch_remote():
    """Read the pinned backup. Returns (data_dict, pinned_message) or (None, None) when it could not be read for sure."""
    ch = tg("getChat", chat_id=STORE_CHAT)
    if not ch.get("ok"):
        return None, None
    pm = (ch.get("result") or {}).get("pinned_message") or {}
    doc = pm.get("document")
    if not doc:
        return {}, pm
    fp = tg("getFile", file_id=doc["file_id"])["result"]["file_path"]
    data = requests.get("https://api.telegram.org/file/bot%s/%s" % (TOKEN, fp), timeout=30).json()
    if not isinstance(data, dict):
        return None, None
    return data, pm


def _merge_into_users(data):
    """Union by user id. Existing records always win; nothing is ever removed."""
    with _ULOCK:
        for k, v in (data or {}).items():
            USERS.setdefault(k, v)


def _users_load():
    try:
        with open(USERS_FILE) as f:
            _merge_into_users(json.load(f))
    except Exception:
        pass
    if STORE_CHAT:
        try:
            data, _pm = _fetch_remote()
            if data is not None:
                _merge_into_users(data)
                _RESTORED["ok"] = True
        except Exception as e:
            print("users restore failed:", str(e)[:100])


def _users_flush():
    """Merge with what is already on disk, write a temp copy, then swap it in atomically."""
    try:
        try:
            with open(USERS_FILE) as f:
                _merge_into_users(json.load(f))
        except Exception:
            pass
        with _ULOCK:
            snap = dict(USERS)
        tmp = USERS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snap, f)
        os.replace(tmp, USERS_FILE)
    except Exception as e:
        print("users save failed:", str(e)[:100])


def _store_push():
    """Telegram backup: read the current one, merge by id, upload the merged copy, pin it, keep one dated backup per day."""
    if not STORE_CHAT:
        return
    if not _RESTORED["ok"]:
        _users_load()   # never push before the backup was read successfully
        if not _RESTORED["ok"]:
            return
    try:
        remote, old = _fetch_remote()
        if remote is None:
            return      # could not read the current backup: do not touch it
        _merge_into_users(remote)
        with _ULOCK:
            merged = dict(USERS)
        if len(merged) < len(remote):
            print("store push aborted: merged list shorter than backup"); return
        day = time.strftime("%Y-%m-%d", time.gmtime())
        body = json.dumps(merged).encode()
        r = requests.post("https://api.telegram.org/bot%s/sendDocument" % TOKEN,
                          data={"chat_id": STORE_CHAT, "caption": "users %s n=%d" % (day, len(merged))},
                          files={"document": ("users-%s.json" % day, body)}, timeout=60).json()
        mid = r["result"]["message_id"]
        tg("pinChatMessage", chat_id=STORE_CHAT, message_id=mid, disable_notification=True)
        # Keep the last two backups. An older one is removed only after the new copy is uploaded and pinned,
        # and the newest is never removed. If we cannot prove which ids are recent, we delete nothing.
        ids = _store_ids_load()
        if old.get("message_id") and int(old["message_id"]) not in ids:
            ids.append(int(old["message_id"]))
        if int(mid) not in ids:
            ids.append(int(mid))
        keep = ids[-2:]
        for gone in ids[:-2]:
            tg("deleteMessage", chat_id=STORE_CHAT, message_id=gone)
            print("store: removed an older backup copy", gone, flush=True)
        _store_ids_save(keep)
    except Exception as e:
        print("store push failed:", str(e)[:100])


def _users_saver():
    last_push = 0
    while True:
        time.sleep(20)
        if _USAVE["dirty"]:
            _USAVE["dirty"] = False
            _users_flush()
            if time.time() - last_push > 120:
                last_push = time.time(); _store_push()
            else:
                _USAVE["dirty"] = True


def track_user(chat):
    k = str(chat)
    if k not in USERS:
        with _ULOCK:
            USERS[k] = int(time.time())
        _USAVE["dirty"] = True


def users_count():
    return len(USERS)


def stats_text():
    now = time.time()
    day = sum(1 for v in USERS.values() if now - v < 86400)
    week = sum(1 for v in USERS.values() if now - v < 7 * 86400)
    return "📊 إحصائيات SaveClip\n👥 إجمالي المستخدمين: %d\n🆕 آخر 24 ساعة: %d\n🗓 آخر 7 أيام: %d" % (len(USERS), day, week)


def start_users():
    _users_load()
    threading.Thread(target=_users_saver, daemon=True).start()


def handle_update(u):
    try:
        if "callback_query" in u:
            q = u["callback_query"]
            if (q.get("data") or "").startswith("bulk|") and not is_owner(q):
                tg("answerCallbackQuery", callback_query_id=q["id"], text="خاص بصاحب البوت"); return
            on_callback(q); return
        m = u.get("message") or {}
        chat = m.get("chat", {}).get("id"); uid = m.get("from", {}).get("id")
        text = m.get("text", "")
        if not chat:
            return
        track_user(chat)
        if ALLOWED and uid not in ALLOWED:
            say(chat, "البوت خاص."); return
        if text.startswith("/stats"):
            say(chat, stats_text()); return
        if text.startswith("/terms"):
            say(chat, TERMS); return
        if text.startswith("/move"):
            if not is_owner(m):
                say(chat, OWNER_ONLY); return
            root = storage_root()
            if not root:
                say(chat, "مفيش صلاحية لمساحة الموبايل. اكتب في Termux: termux-setup-storage"); return
            src = os.path.join(root, "Movies", "SaveClip"); dst = os.path.join(root, "DCIM", "SaveClip")
            if not os.path.isdir(src):
                say(chat, "مفيش فولدر Movies/SaveClip."); return
            n = 0
            for r_, _, fs in os.walk(src):
                for f in fs:
                    rel = os.path.relpath(r_, src)
                    d = os.path.join(dst, rel) if rel != "." else dst
                    os.makedirs(d, exist_ok=True)
                    target = os.path.join(d, f)
                    k = 1
                    while os.path.exists(target):
                        k += 1
                        b, e = os.path.splitext(f)
                        target = os.path.join(d, "%s-%d%s" % (b, k, e))
                    try:
                        shutil.move(os.path.join(r_, f), target); n += 1
                    except Exception as e:
                        log("move failed", f, e)
            for r_, ds, fs in os.walk(src, topdown=False):
                try:
                    os.rmdir(r_)
                except Exception:
                    pass
            say(chat, "📦 نقلت %d ملف إلى DCIM/SaveClip. ابعت /rescan عشان يتسجلوا في النظام (فيسبوك والاستوديو)." % n); return
        if text.startswith("/rescan"):
            if not is_owner(m):
                say(chat, OWNER_ONLY); return
            root = storage_root()
            if not root:
                say(chat, "مفيش صلاحية لمساحة الموبايل. اكتب في Termux: termux-setup-storage"); return
            files = [os.path.join(r_, f) for sub in ("DCIM", "Movies") for r_, _, fs in os.walk(os.path.join(root, sub, "SaveClip"))
                     for f in fs if not f.startswith(".")]
            if not files:
                say(chat, "مفيش ملفات في DCIM/SaveClip أو Movies/SaveClip."); return
            head = say(chat, "🔄 بسجّل %d ملف في النظام واحد واحد (ممكن ياخد دقيقة). للإيقاف: /stop" % len(files)).get("result", {}).get("message_id")
            STOP.discard(chat)
            INDEX_FAILS[0] = 0
            done = failed = 0
            for i, f in enumerate(files[:300], 1):
                if chat in STOP:
                    STOP.discard(chat); break
                if index_file(f, True):
                    done += 1
                else:
                    failed += 1
                if head and i % 3 == 0:
                    tg("editMessageText", chat_id=chat, message_id=head, text="🔄 %d / %d  (تم %d، فشل %d)" % (i, len(files), done, failed))
            msg = "✅ اتسجّل %d ملف في النظام." % done
            if failed:
                msg += "\n⚠️ فشل %d ملف: " % failed + ("ولا طريقة اشتغلت على موبايلك. الحل اليدوي: انسخ الفولدر من تطبيق الملفات (Copy) لفولدر Movies، وده بيسجله." if not done else "جرب /rescan تاني.")
            if head:
                tg("editMessageText", chat_id=chat, message_id=head, text=msg)
            return
        if text.startswith("/history"):
            history_page(chat); return
        if text.startswith("/account"):
            if not is_owner(m):
                say(chat, OWNER_ONLY); return
            account_menu(chat); return
        if text.startswith("/resume"):
            if not is_owner(m):
                say(chat, OWNER_ONLY); return
            threading.Thread(target=resume_bulk, args=(chat,), daemon=True).start(); return
        if text.startswith("/stop"):
            STOP.add(chat); MODE.pop(chat, None); say(chat, "تمام، هوقف بعد الفيديو الحالي."); return
        if text.startswith("/cancel"):
            MODE.pop(chat, None); LISTS.pop(chat, None); say(chat, "تم الإلغاء."); return
        if MODE.get(chat) == "account" and URL_RE.search(text):
            threading.Thread(target=handle_profile_link, args=(chat, URL_RE.findall(text)[0]), daemon=True).start(); return
        if text.startswith("/start") or text.startswith("/help"):
            say(chat, "أهلًا في SaveClip 👋\nابعتلي لينك فيديو من TikTok أو Instagram أو Facebook أو YouTube أو X (تويتر) أو Pinterest أو Snapchat أو SoundCloud وهنزله لك بأعلى جودة مع الوصف والهاشتاجات، وتحت الفيديو أزرار: 🎵 MP3 · ✂️ قص مقطع · 📋 نسخ الكابشن · 🖼 الغلاف.\n\n\nWelcome to SaveClip 👋\nSend a video link (TikTok, Instagram, Facebook, YouTube, X/Twitter, Pinterest, Snapchat, SoundCloud) and get it in the best quality with caption and hashtags, plus buttons for MP3, clip cutting, copy caption and cover.\n\nللتواصل / Contact: @sheta28\n\n👥 " + str(users_count()) + " مستخدم / users\n\n" + TERMS)
            return
        if chat in PENDING:
            t = TIME_RE.match(text)
            key = PENDING.pop(chat)
            if t and JOBS.get(key):
                threading.Thread(target=do_cut, args=(chat, JOBS[key], t.group(1), t.group(2)), daemon=True).start()
                return
        urls = URL_RE.findall(text)
        if urls and text.startswith("/mp3"):
            def _mp3(chat=chat, url=urls[0]):
                try:
                    p, meta = get_video(url)
                    do_mp3(chat, {"path": p, "meta": meta})
                except Exception as e:
                    say(chat, "❌ فشل التحميل.\n" + str(e)[:200])
            threading.Thread(target=_mp3, daemon=True).start(); return
        if not urls:
            say(chat, "ابعت لينك فيديو."); return
        if profile_kind(urls[0]) in ("tiktok", "youtube"):
            say(chat, "ده لينك حساب مش فيديو. لتحميل الحساب كامل استخدم /account."); return
        threading.Thread(target=handle_link, args=(chat, urls[0]), daemon=True).start()

    except Exception:
        import traceback
        log("update error:", traceback.format_exc()[-400:])



def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def single_instance():
    """Stop an older copy of the bot that is still polling (two copies fight over updates)."""
    pf = os.path.expanduser("~/.saveclip.pid")
    try:
        old = int(open(pf).read().strip())
        if old != os.getpid():
            os.kill(old, 15); log("stopped old instance", old); time.sleep(1.5)
    except Exception:
        pass
    open(pf, "w").write(str(os.getpid()))


def keep_awake():
    """Termux: stop Android from freezing/killing the bot when the screen is off."""
    try:
        if shutil.which("termux-wake-lock"):
            subprocess.Popen(["termux-wake-lock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log("wake-lock requested")
    except Exception as e:
        log("wake-lock failed", e)


def main():
    start_users()
    keep_awake()
    single_instance()
    try:
        tg("setMyCommands", commands=json.dumps([{"command": "start", "description": "Start"},
            {"command": "account", "description": "📥 تحميل حساب كامل"}, {"command": "mp3", "description": "Audio only: /mp3 link"},
            {"command": "resume", "description": "▶️ كمّل تحميل الحساب"}, {"command": "history", "description": "📜 سجل التحميلات"}, {"command": "move", "description": "Move old files to DCIM"}, {"command": "rescan", "description": "Refresh gallery"}, {"command": "stop", "description": "Stop bulk download"}, {"command": "terms", "description": "Terms / إخلاء المسؤولية"}]))
    except Exception as e:
        log("setMyCommands failed", e)
    offset = 0   # keep messages that arrived while the bot was down; stale ones (older than 5 min) are skipped below
    log("bot running (pid %d)" % os.getpid())
    try:   # a download job that was cut off (phone killed the app): continue it by itself
        for ch, jb in json.load(open(BULK_FILE, encoding="utf-8")).items():
            if jb and len(jb.get("done", [])) < len(jb.get("urls", [])) and storage_root():
                say(int(ch), "🔄 رجعت بعد ما الموبايل قفل البوت. بكمّل تحميل الحساب تلقائيًا من حيث وقفت.")
                threading.Thread(target=resume_bulk, args=(int(ch),), daemon=True).start()
    except Exception as e:
        log("auto-resume check failed", repr(e)[:100])
    while True:
        try:
            r = requests.get(API + "getUpdates", params={"timeout": 30, "offset": offset}, timeout=45).json()
        except Exception as e:
            log("getUpdates error", repr(e)[:100]); time.sleep(3); continue
        if not r.get("ok"):
            log("getUpdates not ok:", str(r)[:150])
            if r.get("error_code") == 409:
                log("another copy of the bot is polling this token; stop the other one (or this one)")
                time.sleep(10)
            time.sleep(3); continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            d = (u.get("message") or {}).get("date")
            if d and time.time() - d > 300:
                continue
            threading.Thread(target=handle_update, args=(u,), daemon=True).start()


if __name__ == "__main__":
    main()
