# EPIC ROCKET AI - Hugging Face Spaces container (Docker SDK). Same app, adapted to Spaces:
# runs as uid 1000, listens on 7860, keeps the database in the user's home (temporary on free Spaces).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=7860 \
    EPIC_ROCKET_DB=/home/epic/data/epic_rocket.db \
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

# Spaces run the container as uid 1000.
RUN useradd --create-home --uid 1000 epic \
 && mkdir -p /home/epic/data && chown -R epic:epic /home/epic
USER epic

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','7860'), timeout=4)"

# --proxy-headers: cloud platforms terminate HTTPS at their proxy (needed for client IPs and https URLs).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --workers 1"]
