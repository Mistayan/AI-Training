# Race bot (python race.py). Build from the repository root, with the pytactx submodule checked out
# (git submodule update --init):
#   docker build -f race.Dockerfile -t race-bot .
# Settings come from the environment (ROBOTID, ARENA, USERNAME, PASSWORD, BROKERADDRESS, BROKERPORT,
# VERBOSITY) or from a .env mounted at /app/.env. See docker-compose-runner.yml.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 runner
COPY pytactx/ ./pytactx/
COPY config.py race.py ./
COPY src/__init__.py ./src/
COPY src/utils/ ./src/utils/
COPY src/bot_de_course/ ./src/bot_de_course/
USER runner
ENTRYPOINT ["python", "race.py"]
CMD []
