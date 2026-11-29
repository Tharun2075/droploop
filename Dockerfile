# DropLoop on Cloud Run (region asia-south1). Cloud Run sets PORT.
# GEMINI_API_KEY comes from Secret Manager at deploy time, never baked in.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY droploop/ droploop/
COPY web/ web/
# local checkouts may be mode 600 (umask 077); the non-root user must read the code
RUN chmod -R a+rX /app && useradd -m droploop && mkdir -p logs && chown droploop logs
USER droploop
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
