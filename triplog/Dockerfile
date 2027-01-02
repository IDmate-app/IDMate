FROM python:3.12-slim

WORKDIR /app

# Tesseract liest Ladebelege (Screenshots der Lade-Apps) für die externe
# Ladung; deu+eng, ohne Empfehlungen ~40 MB (beleg.py). DejaVu ist die
# Schrift des Fahrtenbuch-PDFs (fahrtenbuch.py): alle Ortsnamen, nicht nur
# Latin-1.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-deu fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m pip install --no-cache-dir pip==26.3.1 && python -m pip install --no-cache-dir -r requirements.txt

COPY . .

RUN useradd --create-home --user-group app && mkdir -p /data && chown app:app /data

EXPOSE 5000

# Starts as root to hand over the data of earlier versions, then continues as "app".
ENTRYPOINT ["sh", "/app/docker-entrypoint.sh"]
CMD ["python", "app.py"]
