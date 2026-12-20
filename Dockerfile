FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
# No bytecode caches or pip cache in the image: keeps it small.
RUN pip install --no-cache-dir --no-compile -r requirements.txt \
 && find /usr/local/lib/python3.13 -name __pycache__ -type d -prune -exec rm -rf {} +
COPY lanbot ./lanbot

# Runs as the user set in docker-compose.yml (1000:1000 by default), so the
# database file in ./data belongs to you on the host.
USER 1000:1000
VOLUME ["/data"]
CMD ["python", "-m", "lanbot"]
