FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/relay/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY server/relay/app_task8.py server/relay/timestamped_publisher.py ./
CMD ["python", "app_task8.py"]
