FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 recallforge
COPY *.py quality_pack_v1.json quality_pack_v2.json ./
COPY web/ ./web/
# COPY preserves host permissions (including umask 077 on a backup shell).
# Only root-owned application assets are copied here; secrets remain runtime env.
RUN chmod -R u=rwX,go=rX /app
USER recallforge
EXPOSE 8000
CMD ["python","-m","uvicorn","api:app","--host","0.0.0.0","--port","8000","--workers","1","--no-proxy-headers","--no-access-log"]
