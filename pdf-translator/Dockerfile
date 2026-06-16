FROM python:3.12-slim

WORKDIR /app

# 安装系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖
RUN pip install --no-cache-dir pdf2zh-next flask tomli-w -i https://pypi.tuna.tsinghua.edu.cn/simple

# 设置 HuggingFace 镜像（国内加速）
ENV HF_ENDPOINT=https://hf-mirror.com

# 预热：下载字体和模型（避免首次运行时等待）
RUN pdf2zh_next --warmup 2>&1 || true

# 复制项目文件
COPY translate.py /app/
COPY config.toml /app/ 2>/dev/null || true

# 创建必要目录
RUN mkdir -p /app/translated /app/uploads

# 暴露端口
EXPOSE 8890

# 启动 Web 服务
CMD ["python", "translate.py", "--serve", "--port", "8890"]
