FROM python:3.11-slim

WORKDIR /app

# системные зависимости для OCR, PDF и C++-toolchain
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        nlohmann-json3-dev \
        libsimdjson-dev \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-rus \
        tesseract-ocr-kaz \
        ocrmypdf \
        poppler-utils \
        ghostscript \
    && rm -rf /var/lib/apt/lists/*

# Python-зависимости
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копируем весь проект (включая cpp/)
COPY . .

# Сборка C++-ядра плагиата (k=9 шинглы)
RUN set -ex && \
    ls -R cpp && \
    g++ -O3 -std=c++17 -fPIC -shared \
        cpp/plagio_core.cpp \
        -o /usr/local/lib/libplagio.so

ENV LD_LIBRARY_PATH=/usr/local/lib:${LD_LIBRARY_PATH}

# если у тебя сервис поднимается как plagio-b, логичнее стартовать main, а не main_ops
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8003"]
