FROM python:3.13-slim
# LibreOffice sert à convertir le CV Word en PDF.
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer fonts-dejavu fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY cocow ./cocow
COPY data/profil.example.toml ./data/profil.example.toml
ENV COCOW_DATA_DIR=/data HOST=0.0.0.0 PORT=8000
VOLUME /data
EXPOSE 8000
CMD ["python", "-m", "cocow", "serve"]
