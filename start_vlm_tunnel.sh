#!/bin/bash
# 本地模型跳板隧道：把本机 Ollama(127.0.0.1:11434) 通过 SSH 反向隧道
# 暴露到服务器的 Docker 内网网关 172.18.0.1:15434（公网不可达）。
#
# 用法（在装有 Ollama 的本机执行）：
#   VLM_KEY="/path/to/private_key.pem" VLM_HOST="服务器IP" bash start_vlm_tunnel.sh
# 也可按需覆盖 VLM_USER / VLM_REMOTE_BIND / VLM_LOCAL_OLLAMA。
# 保持窗口常开；断线自动重连。停止：Ctrl+C。
#
# 前提：服务器 sshd 需配置 GatewayPorts clientspecified（见服务器部署方案）。

KEY="${VLM_KEY:?请设置 VLM_KEY 为 SSH 私钥路径}"
HOST="${VLM_HOST:?请设置 VLM_HOST 为服务器公网 IP}"
USER="${VLM_USER:-ubuntu}"
REMOTE_BIND="${VLM_REMOTE_BIND:-172.18.0.1:15434}"
LOCAL_OLLAMA="${VLM_LOCAL_OLLAMA:-127.0.0.1:11434}"

echo " tunnel: $REMOTE_BIND(服务器内网) -> $LOCAL_OLLAMA(本机 Ollama)"
while true; do
  echo "[$(date '+%H:%M:%S')] 连接中..."
  ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no \
      -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
      -o ExitOnForwardFailure=yes -o ConnectTimeout=15 \
      -N -R "$REMOTE_BIND:$LOCAL_OLLAMA" "$USER@$HOST"
  echo "[$(date '+%H:%M:%S')] 断开,5秒后重连..."
  sleep 5
done
