ARG PYTHON_IMAGE=python:3.10-slim-bookworm
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WB_HOST=0.0.0.0 \
    WB_STATE_DIR=/data \
    HOME=/data

WORKDIR /app
# 代码归 root、对运行用户只读；运行数据只写挂载的 /data（WB_STATE_DIR）。
COPY . /app

# 以固定的普通用户 uid/gid 10001 运行（不是 root）。用数字 uid/gid 而不是 useradd：
# 这样 Dockerfile 仍然没有 RUN 步骤，在 ARM 主机上构建 amd64 镜像也不需要 QEMU。
# 已有部署第一次升级前，要在宿主机执行一次：chown -R 10001:10001 state/（见 docs/CONTAINER.md）。
USER 10001:10001

EXPOSE 18080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18080/login', timeout=4).close()"]

CMD ["python3", "app.py", "18080"]
