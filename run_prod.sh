#!/bin/bash
# FB Marketplace Dashboard - Production Runner
# Menjalankan uvicorn dengan multiple workers agar lebih ringan & responsif menangani concurrency

# Masuk ke direktori project
cd "$(dirname "$0")"

# Aktivasi virtual environment jika ada
if [ -d "venv" ]; then
    source venv/bin/activate
fi

# Tentukan jumlah worker berdasarkan core CPU (ideal: 2 x num_cores + 1)
# Untuk aplikasi scraping yang banyak IO/network, kita set ke 4
WORKERS=4
PORT=8501
HOST="0.0.0.0"

echo "Mulai FB Marketplace Dashboard (Production Mode)"
echo "Host: $HOST | Port: $PORT | Workers: $WORKERS"

# Jalankan Uvicorn
exec uvicorn app.app:app \
    --host $HOST \
    --port $PORT \
    --workers $WORKERS \
    --log-level info \
    --proxy-headers \
    --forwarded-allow-ips='*' \
    --timeout-keep-alive 75
