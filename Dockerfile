FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# ffprobe: 원본 영상 목록의 해상도·소리 확인 (12-04 analyzer 에서 옮김, domain/common/sources.py)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
# 개발용. 운영 전환 시 gunicorn으로 교체
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
