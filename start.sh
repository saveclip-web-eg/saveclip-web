#!/bin/sh
# Free Cloudflare WARP (userspace, no root needed) used only for YouTube, because YouTube blocks datacenter IPs.
mkdir -p /tmp/warp && cd /tmp/warp
for i in 1 2 3; do
  if [ ! -f wgcf-account.toml ]; then yes | wgcf register >/dev/null 2>&1; fi
  wgcf generate >/dev/null 2>&1 && [ -f wgcf-profile.conf ] && break
  sleep 3
done
if [ -f wgcf-profile.conf ]; then
  (cat wgcf-profile.conf; printf '\n[Socks5]\nBindAddress = 127.0.0.1:1080\n') > wp.conf
  sed -i 's/^DNS.*/DNS = 1.1.1.1/' wp.conf
  wireproxy -c wp.conf >/tmp/warp/wp.log 2>&1 &
  export YT_PROXY=socks5://127.0.0.1:1080
  echo "warp proxy started"
else
  echo "warp setup failed, YouTube may not work"
fi
cd /app
# newest yt-dlp at every boot (best effort, 90 s max); the daily updater in bot_server.py keeps it fresh while running
timeout 90 pip install -q -U --no-cache-dir --target /tmp/ytl yt-dlp >/tmp/ytl.log 2>&1 && export PYTHONPATH=/tmp/ytl:$PYTHONPATH && echo "yt-dlp updated at boot"
exec python bot_server.py
