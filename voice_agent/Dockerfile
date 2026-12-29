FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY voice_agent/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY voice_agent/ ./voice_agent/
COPY project_tools/ ./project_tools/
WORKDIR /app/voice_agent
CMD ["python", "main.py"]
