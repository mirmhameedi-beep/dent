# Isolated Dent physical-rock preview image.
# Build context: web-preview/ (railway up ./web-preview --path-as-root)
# Uses the prebuilt GLB under static/mesh; does not open any database.
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV HOST=0.0.0.0
ENV PORT=8080
EXPOSE 8080

CMD ["python", "server.py"]
