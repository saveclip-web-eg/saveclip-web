#!/bin/sh
# Free Cloudflare WARP (userspace, no root needed) used only for YouTube, because YouTube blocks datacenter IPs.
# 2026-12-15: WARP now often comes up but its tunnel is dead (proxy times out). We probe the proxy and only use it
# if it actually carries traffic; otherwise YouTube goes direct and the bot says so. No third-party proxies.
mkdir -p /tmp/warp && cd /tmp/warp

probe_proxy() {
  python3 - <<'PY'
import urllib.request
try:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": "socks5://127.0.0.1:1080", "https": "socks5://127.0.0.1:1080"}))
    op.open("https://api.ipify.org", timeout=8).read()
    print("ok")
except Exception:
    print("fail")
PY
}

for i in 1 2 3; do
  if [ ! -f wgcf-account.toml ]; then yes | wgcf register >/dev/null 2>&1; fi
  wgcf generate >/dev/null 2>&1 && [ -f wgcf-profile.conf ] && break
  sleep 3
done

YT_OK=0
if [ -f wgcf-profile.conf ]; then
  (cat wgcf-profile.conf; printf '\n[Socks5]\nBindAddress = 127.0.0.1:1080\n') > wp.conf
  sed -i 's/^DNS.*/DNS = 1.1.1.1/' wp.conf
  for port in 2408 500 1701 894; do
    sed -i "s/^Endpoint = .*/Endpoint = 162.159.192.1:$port/" wp.conf
    pkill -x wireproxy >/dev/null 2>&1
    sleep 1
    wireproxy -c wp.conf >/tmp/warp/wp.log 2>&1 &
    sleep 7
    if [ "$(probe_proxy)" = "ok" ]; then
      YT_OK=1
      echo "warp proxy started (port $port)"
      break
    fi
    echo "warp tunnel dead on port $port"
  done
fi

if [ "$YT_OK" = "1" ]; then
  export YT_PROXY=socks5://127.0.0.1:1080
else
  pkill -x wireproxy >/dev/null 2>&1
  echo "warp not usable, YouTube will use the direct IP"
fi

cd /app
# newest yt-dlp at every boot (best effort, 90 s max); the daily updater in bot_server.py keeps it fresh while running
timeout 90 pip install -q -U --no-cache-dir --target /tmp/ytl yt-dlp >/tmp/ytl.log 2>&1 && export PYTHONPATH=/tmp/ytl:$PYTHONPATH && echo "yt-dlp updated at boot"
exec python bot_server.py
