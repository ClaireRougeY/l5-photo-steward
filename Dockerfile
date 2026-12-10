FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先安装依赖，利用 Docker 层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 只复制运行所需代码，绝不把 .env、测试图片等本地文件带入镜像
COPY app.py ./
COPY static ./static

EXPOSE 8000

# 必须使用 shell 形式，Koyeb 注入的 PORT 才能在运行时展开
CMD sh -c "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"
