#!/bin/bash
set -e

echo "=================================================="
echo "  Starting Mahiru Assistant 24/7 Cloud Container  "
echo "=================================================="

# Start WhatsApp Web Bridge on port 8001
echo "[Mahiru Cloud] Starting WhatsApp Web Bridge..."
cd /app/wa_bridge && node server.js &

# Wait 2 seconds for bridge initialization
sleep 2

# Start FastAPI Backend on port 7860
echo "[Mahiru Cloud] Starting FastAPI Backend on port ${PORT:-7860}..."
cd /app/backend && exec python -m uvicorn main:app --host 0.0.0.0 --port ${PORT:-7860}
