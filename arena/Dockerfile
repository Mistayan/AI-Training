# Virtual arena server (python -m arena). Build from the repo root: docker compose build arena
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "paho-mqtt>=2.0" \
    && useradd --create-home --uid 10001 arena
WORKDIR /app
COPY arena/ ./arena/
USER arena
ENTRYPOINT ["python", "-m", "arena"]
CMD ["--host", "mosquitto", "--advertise", "127.0.0.1", "-v"]
