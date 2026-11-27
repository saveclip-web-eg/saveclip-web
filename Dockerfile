FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir -U yt-dlp requests gallery-dl
RUN curl -sL -o /usr/local/bin/wgcf https://github.com/ViRb3/wgcf/releases/download/v2.3.1/wgcf_2.3.1_linux_amd64 \
 && chmod +x /usr/local/bin/wgcf \
 && curl -sL -o /tmp/wp.tgz https://github.com/windtf/wireproxy/releases/download/v1.1.3/wireproxy_linux_amd64.tar.gz \
 && tar xzf /tmp/wp.tgz -C /usr/local/bin wireproxy && rm /tmp/wp.tgz
COPY bot.py bot_server.py start.sh ./
RUN chmod +x start.sh
ENV PYTHONUNBUFFERED=1
CMD ["./start.sh"]
