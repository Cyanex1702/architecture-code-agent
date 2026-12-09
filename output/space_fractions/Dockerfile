FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app.py README.md openapi.yaml internal.proto ./
COPY space_fractions ./space_fractions
COPY sql ./sql
COPY k8s ./k8s
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /data && useradd -m appuser && chown -R appuser:appuser /data /app
ENV SPACE_FRACTIONS_DB=/data/space_fractions.db

USER appuser

# Headless container default runs the automated verification suite;
# on a desktop host run `python app.py` directly for the native Tkinter GUI.
CMD ["python", "-m", "pytest"]
