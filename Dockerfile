FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home gateway
COPY app ./app
USER 10001:10001
EXPOSE 8188
CMD ["uvicorn","app.gateway:app","--host","0.0.0.0","--port","8188","--no-access-log","--workers","1"]
