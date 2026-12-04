# EPIC ROCKET AI - production container (FastAPI + SQLite + RapidOCR).
# Build:  docker build -t epic-rocket-ai .
# Run:    docker run -p 8000:8000 -v epic-data:/data \
#           -e EPIC_ACCESS_USER=you -e EPIC_ACCESS_PASSWORD='a-long-password' epic-rocket-ai
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000 \
    EPIC_ROCKET_DB=/data/epic_rocket.db \
    EPIC_REQUIRE_ACCESS=1 \
    EPIC_COOKIE_SECURE=1

WORKDIR /app
COPY requirements.txt .
# RapidOCR pulls in the desktop OpenCV build, which needs X11/OpenGL libraries a server does not have.
# Swap it for the identical "headless" build so no system packages are required.
RUN pip install -r requirements.txt \
 && CV=$(pip show opencv-python | sed -n 's/^Version: //p') \
 && pip uninstall -y opencv-python \
 && pip install "opencv-python-headless==${CV}" \
 && python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR()" \
 && pip uninstall -y pytest httpx

COPY app ./app
COPY database ./database
COPY README.md ./

# Run as an unprivileged user; the database lives on the /data volume.
RUN useradd --create-home --uid 10001 epic \
 && mkdir -p /data && chown epic:epic /data
USER epic
VOLUME ["/data"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=4)"

# --proxy-headers: cloud platforms terminate HTTPS at their proxy (needed for client IPs and https URLs).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --workers 1"]
