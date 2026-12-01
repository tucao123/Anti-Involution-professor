"""本地模型跳板中继：把 loopback 上的 Ollama 端口转发到 SSH 反向隧道端点。

用途：
    部署机内存不足无法本地跑 Ollama 时，把视觉模型的推理请求通过 SSH 反向隧道
    送回发起人的本机。api 容器内的 local_vlm 只认 127.0.0.1:11434（隐私闸门），
    本中继共享 api 的网络命名空间，在该地址监听并转发到隧道端点，闸门无需改动。

安全边界：
    - 隧道端点默认绑在 Docker 内网网关 172.18.0.1:15434，公网网卡无监听、扫不到。
    - 中继只在容器内 loopback 监听，不对外暴露端口。
    - 本脚本只搬字节，不解析、不落盘任何用户数据。

环境变量：
    RELAY_LISTEN   监听地址，默认 127.0.0.1:11434（须保持 loopback）
    RELAY_TARGET   转发目标，默认 172.18.0.1:15434（SSH 隧道在服务器的内网端点）
"""

import os
import socket
import threading


def _split(addr: str) -> tuple[str, int]:
    host, port = addr.rsplit(":", 1)
    return host, int(port)


LISTEN_HOST, LISTEN_PORT = _split(os.environ.get("RELAY_LISTEN", "127.0.0.1:11434"))
TARGET_HOST, TARGET_PORT = _split(os.environ.get("RELAY_TARGET", "172.18.0.1:15434"))
TIMEOUT = int(os.environ.get("RELAY_TIMEOUT", "20"))


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(client: socket.socket) -> None:
    upstream = None
    try:
        upstream = socket.create_connection((TARGET_HOST, TARGET_PORT), timeout=TIMEOUT)
        t1 = threading.Thread(target=_pump, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
    except OSError as exc:
        print(f"[vlm-relay] upstream {TARGET_HOST}:{TARGET_PORT} 失败: {exc}", flush=True)
    finally:
        for sock in (client, upstream):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def main() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((LISTEN_HOST, LISTEN_PORT))
    server.listen(64)
    print(
        f"[vlm-relay] 监听 {LISTEN_HOST}:{LISTEN_PORT} -> 转发 {TARGET_HOST}:{TARGET_PORT}",
        flush=True,
    )
    while True:
        client, _ = server.accept()
        threading.Thread(target=_handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
