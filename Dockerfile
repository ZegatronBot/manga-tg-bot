FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src

# Back4App Containers (and Render) expect the container to expose a TCP port
# for HTTP health checks. The bot serves /healthz on $PORT (8080 here).
EXPOSE 8080

# The bot polls Telegram and, when PORT is set (Render/Docker), also serves a
# tiny HTTP health endpoint. On Render, RENDER_EXTERNAL_URL enables the
# keep-alive self-ping that prevents free services from spinning down.
CMD ["python", "src/main.py"]
