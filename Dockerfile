FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir -U yt-dlp requests gallery-dl
COPY bot.py bot_server.py ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot_server.py"]
