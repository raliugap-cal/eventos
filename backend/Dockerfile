# Imagen para Cloud Run
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    SERVE_FRONTEND=0

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY main.py .
COPY eventos ./eventos

# Usuario sin privilegios
RUN useradd --uid 10001 --no-create-home appuser
USER appuser

# 1 worker x 8 hilos: patrón recomendado para Cloud Run (escala por instancias).
# El timeout lo gestiona Cloud Run (--timeout del servicio).
CMD exec gunicorn main:app --bind :${PORT:-8080} --workers 1 --threads 8 --timeout 0
