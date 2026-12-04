FROM python:3.11-slim-trixie

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp/cutout-home
RUN apt-get update && apt-get install -y --no-install-recommends gimp fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* && mkdir -p "$HOME" && chown 65532:65532 "$HOME"
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY *.py preview.html preview.css admin.html ./
COPY static/ ./static/
RUN mkdir -p /app/models /app/data && chown 65532:65532 /app/data

USER 65532:65532
EXPOSE 8765
ENTRYPOINT ["python", "preview.py", "--host", "0.0.0.0"]
