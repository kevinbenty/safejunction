# Build from the repository root:  docker build -f server/Dockerfile .
FROM python:3.11-slim
WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt
COPY edge/ edge/
RUN pip install --no-cache-dir ./edge
COPY server/ server/
WORKDIR /app/server
RUN useradd --system sj && chown -R sj /app
USER sj
EXPOSE 8000
CMD ["uvicorn", "sj_server.api:app", "--host", "0.0.0.0", "--port", "8000"]
