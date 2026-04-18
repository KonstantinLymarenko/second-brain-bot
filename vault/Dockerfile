FROM python:3.11-slim
WORKDIR /app

# System deps for Playwright + Chromium
RUN apt-get update && apt-get install -y \
    wget curl gnupg ca-certificates \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
    libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
    libgbm1 libasound2 libpango-1.0-0 libcairo2 libxshmfence1 \
    fonts-liberation libappindicator3-1 xdg-utils \
    --no-install-recommends && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    flask openai qdrant-client pypdf2 python-docx \
    requests beautifulsoup4 lxml openpyxl \
    playwright

# Install only Chromium (lightest option)
RUN playwright install chromium

COPY server.py .
COPY indexer.py .
CMD ["python3", "server.py"]
