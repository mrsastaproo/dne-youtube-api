FROM python:3.11-slim

# Install ffmpeg — required by yt-dlp for audio processing
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Render/HF set the PORT environment variable
EXPOSE 8000

CMD ["python", "app.py"]
