FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DATA_DIR=/app/data

# tesseract（中文 OCR，用于切题和离线批改）+ 中文字体（生成答题卡、导出批红 PDF）
# 国内服务器可先替换 apt 源，例如：sed -i 's/deb.debian.org/mirrors.tuna.tsinghua.edu.cn/g' /etc/apt/sources.list.d/debian.sources
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-chi-sim fonts-noto-cjk libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt .
RUN pip install -i "$PIP_INDEX_URL" -r requirements.txt

COPY app ./app
COPY static ./static
COPY models.example.json ./

RUN groupadd -g 1000 hongbi \
    && useradd -u 1000 -g 1000 -m -s /usr/sbin/nologin hongbi \
    && mkdir -p /app/data \
    && chown -R hongbi:hongbi /app
VOLUME ["/app/data"]
USER hongbi
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3).status==200 else 1)"
# 只信任 FORWARDED_ALLOW_IPS 里的反向代理改写客户端 IP（uvicorn 默认 127.0.0.1）。
# 前面有 Nginx 时在 .env 里设置为 Nginx 的地址或网段；不要设成 *，否则任何人都能伪造 IP。
ENV FORWARDED_ALLOW_IPS=127.0.0.1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
