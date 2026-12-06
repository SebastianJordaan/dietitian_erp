FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY ocr/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY popscripts ./popscripts
COPY db_startup ./db_startup
COPY ocr ./ocr

EXPOSE 8001

CMD ["python", "ocr/worker.py"]
