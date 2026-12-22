FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Europe/Berlin \
    SEND_SFTP=false

WORKDIR /app

COPY requirements.txt .
# ipykernel wird nur für Notebooks gebraucht, nicht im Container
RUN grep -v '^ipykernel' requirements.txt > /tmp/req.txt \
    && pip install --no-cache-dir -r /tmp/req.txt

COPY src/ src/
COPY config/ config/

# data_input/ und data_output/ werden beim Start eingebunden (siehe docker-compose.yml)
ENTRYPOINT ["python", "src/main.py"]
CMD ["--help"]
