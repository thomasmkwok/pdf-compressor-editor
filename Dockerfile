# Development/test environment for compressor.py (the Windows exe does not need Docker).
#   docker build -t pdf-compressor-dev .
#   docker run --rm -v "%cd%:/data" pdf-compressor-dev /data/in.pdf /data/out.pdf 500000
FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY compressor.py ./

ENTRYPOINT ["python", "-u", "/app/compressor.py"]
