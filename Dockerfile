FROM python:3.11-slim

# Instalar dependencias del sistema: Tesseract, libs de OpenCV/EasyOCR, fuentes
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    libglib2.0-0 \
    libgl1 \
    libgomp1 \
    libsm6 \
    libxext6 \
    libxrender1 \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Instalar dependencias Python primero (mejor cache)
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copiar el código
COPY main.py .

# Crear usuario no root
RUN useradd -m -u 1000 botuser && chown -R botuser:botuser /app
USER botuser

# Variables de entorno por defecto
ENV PYTHONUNBUFFERED=1
ENV TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata

# Healthcheck opcional
HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import os; exit(0 if os.getenv('DISCORD_TOKEN') else 1)"

CMD ["python", "-u", "main.py"]
