FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Only the data directory is writable by the application user.
RUN useradd --create-home --uid 10001 stocksense \
    && mkdir -p /app/data \
    && chown stocksense:stocksense /app/data
USER stocksense

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health/live' % os.getenv('PORT', '7860'), timeout=3)"

CMD ["python3", "main.py"]
