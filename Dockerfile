FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json ./
COPY frontend/src ./src
COPY frontend/public ./public
ENV VITE_API_BASE_URL=/
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_STATIC_DIR=/app/static APP_PUBLIC_DEMO=true HF_HOME=/data/model-cache PORT=8080
COPY backend/requirements.txt backend/requirements-retrieval.txt ./
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install --no-cache-dir -r requirements-retrieval.txt \
    && pip check
COPY backend/app ./app
COPY --from=frontend /build/dist ./static
# A public-origin check in demo mode handles CSRF; forwarded IPs are not trusted.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --no-proxy-headers --no-access-log"]

