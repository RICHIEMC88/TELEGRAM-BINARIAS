FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# git (para instalar pyquotex desde GitHub) y tesseract-ocr (OCR de BIN3_TOPBIN)
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    tesseract-ocr \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements_binarias.txt ./
RUN pip install --upgrade pip && pip install -r requirements_binarias.txt

COPY bot_binarias_quotex.py listar_canales.py resumen_binarias.py test_parser.py ./

RUN mkdir -p /app/datos

CMD ["python", "bot_binarias_quotex.py"]
