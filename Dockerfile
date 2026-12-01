FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY *.py preview.html preview.css ./
COPY static/ ./static/
RUN mkdir -p /app/models /app/data && chown 65532:65532 /app/data

USER 65532:65532
EXPOSE 8765
ENTRYPOINT ["python", "preview.py", "--host", "0.0.0.0"]
