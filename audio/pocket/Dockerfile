FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 OMP_NUM_THREADS=4
RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 ffmpeg \
    && rm -rf /var/lib/apt/lists/*
# CPU-only torch keeps this image ~1 GB instead of ~4 GB
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu \
        pocket-tts uvicorn soundfile scipy
WORKDIR /app
COPY app.py /app/app.py
EXPOSE 8882
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8882"]
