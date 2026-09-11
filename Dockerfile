FROM python:3.10-slim

# Install system dependencies (Node.js 20, ffmpeg, procps, curl, git)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    gnupg \
    ffmpeg \
    procps \
    git \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy backend requirements and install
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r ./backend/requirements.txt

# Copy wa_bridge package definition and install
COPY wa_bridge/package*.json ./wa_bridge/
RUN cd wa_bridge && npm install --omit=dev

# Copy entire application
COPY backend ./backend
COPY frontend ./frontend
COPY wa_bridge ./wa_bridge
COPY start.sh ./start.sh

RUN chmod +x ./start.sh

EXPOSE 7860

ENV PORT=7860
ENV PYTHONUNBUFFERED=1

CMD ["./start.sh"]
