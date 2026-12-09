FROM python:3.12-slim AS backend
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt ./
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir -r requirements.txt
COPY services ./services
COPY ops ./ops
COPY plugins/dsh-ops-assistant ./plugins/dsh-ops-assistant

FROM backend AS ops-ai
COPY requirements-ai.txt ./
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir -r requirements-ai.txt
CMD ["python", "-m", "services.ops_worker", "ai"]

FROM node:22-alpine AS frontend
WORKDIR /app
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM backend AS gateway
COPY --from=frontend /app/dist /app/web/dist
CMD ["python", "-m", "uvicorn", "services.gateway:app", "--host", "0.0.0.0", "--port", "8100"]
