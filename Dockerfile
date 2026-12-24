# syntax=docker/dockerfile:1
# 核心控制面 + A 线（HTML/CSS 模板与动效卡片渲染）镜像。
# 说明：B 线 ReelMimic 依赖本机交互授权的豆包 CLI 与外部 HyperFrames 运行时，建议在宿主机运行，不在本镜像内打包。
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg fonts-noto-cjk curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.lock pyproject.toml README.md LICENSE ./
RUN pip install -r requirements.lock

# 安装与锁定版本一致的 Chromium 及系统依赖
RUN python -m playwright install --with-deps chromium

# 可选：打包抖音投稿 CLI（sau），配合 docker-compose.douyin.yml 使用
ARG INSTALL_DOUYIN_CLI=false
ARG SAU_REF=ea113097bd14956975129f0008ecccd221d02218
RUN if [ "$INSTALL_DOUYIN_CLI" = "true" ]; then \
        apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* && \
        git clone https://github.com/dreammis/social-auto-upload.git /opt/social-auto-upload && \
        git -C /opt/social-auto-upload checkout "$SAU_REF" && \
        cp /opt/social-auto-upload/conf.example.py /opt/social-auto-upload/conf.py && \
        pip install -e /opt/social-auto-upload && \
        patchright install --with-deps chromium; \
    fi

COPY run.py ./
COPY zk ./zk
COPY tools ./tools
COPY templates ./templates
COPY mcp_servers ./mcp_servers
COPY config.example.json ./

# 非回环监听必须配置 ZK_API_TOKEN（代码强制校验，缺省拒绝启动）
ENV ZK_HOST=0.0.0.0 ZK_PORT=8780
EXPOSE 8780

# 生产/长期运行请挂载 config.json 到 /app/config.json（及挂载字体目录）
CMD ["python", "run.py", "serve", "--host", "0.0.0.0", "--port", "8780"]
