FROM python:3.12-slim
# ffmpeg provides ffprobe, used only to warn about heavy/unsupported video files at upload time
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/cms
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY static ./static
ENV CMS_DATA=/data PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000
# long timeout so big video uploads on slow links are not cut off
CMD ["gunicorn", "-w", "2", "--threads", "4", "--timeout", "600", "-b", "0.0.0.0:8000", "app:app"]
