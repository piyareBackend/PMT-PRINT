FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PMT_DATA=/data PMT_HOST=0.0.0.0 PMT_PORT=8000 PMT_ENV=production HOME=/tmp
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress fonts-liberation fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt && mkdir -p /data && chmod 700 /data
COPY backend/ /app/
EXPOSE 8000
CMD ["uvicorn","service:app","--host","0.0.0.0","--port","8000"]
