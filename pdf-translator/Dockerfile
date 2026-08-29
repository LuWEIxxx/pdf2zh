FROM python:3.12-slim

WORKDIR /app

# 设置 HuggingFace 镜像（国内加速）
ENV HF_ENDPOINT=https://hf-mirror.com
ENV PYTHONUNBUFFERED=1
ENV XDG_CACHE_HOME=/app/.cache
ENV HF_HOME=/app/.cache/huggingface

# 安装与 Windows 部署完全相同的依赖版本
COPY requirements.txt /app/
RUN python -m pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

# 复制项目文件
COPY translate.py /app/
COPY config.toml /app/

# 预热失败时中止镜像构建，避免把故障推迟到第一次翻译
RUN pdf2zh_next --warmup

# 使用非 root 用户运行服务；UID 可在构建时匹配宿主机用户
ARG APP_UID=1000
RUN useradd --create-home --uid ${APP_UID} appuser \
    && mkdir -p /app/translated /app/uploads \
    && chown -R appuser:appuser /app
USER appuser

# 暴露端口
EXPOSE 8890

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8890/health', timeout=3)"

CMD ["python", "translate.py", "--serve", "--host", "0.0.0.0", "--port", "8890"]
