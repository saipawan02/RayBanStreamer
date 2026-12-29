FROM python:3.11-slim

WORKDIR /app
COPY project_tools/dashboard_server.py ./project_tools/dashboard_server.py
COPY project_tools/dashboard/ ./project_tools/dashboard/
CMD ["python", "project_tools/dashboard_server.py", "--host", "0.0.0.0", "--port", "8090"]
