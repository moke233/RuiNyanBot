#!/usr/bin/env python3
"""ssh ProxyCommand helper: tunnel through an outbound HTTP proxy.

Usage (in ssh config / command line):
    -o ProxyCommand="python3 connect_proxy.py %h %p"

Why this exists: some sandboxed/agent machines can only reach the
internet through an HTTP proxy (https_proxy env var). Tools that
ignore that proxy simply cannot connect out. ngrok's free tier, for
example, refuses to let its agent run through an http proxy
(ERR_NGROK_9009), so the tunnel never comes up. ssh, however,
accepts a ProxyCommand: this script speaks HTTP CONNECT to the
proxy, then pumps bytes between stdin/stdout and the proxied socket,
so `ssh -R` (e.g. to pinggy) works through the proxy.

The proxy address is read from the environment (https_proxy /
HTTPS_PROXY / http_proxy / HTTP_PROXY); nothing is hard-coded.
Credentials in the proxy URL, if any, are sent as Basic auth and
never printed.
"""
import base64
import os
import socket
import sys
import threading
from urllib.parse import unquote, urlparse


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("usage: connect_proxy.py <host> <port>\n")
        return 2
    target_host, target_port = sys.argv[1], int(sys.argv[2])
    proxy_url = (
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("HTTP_PROXY")
    )
    if not proxy_url:
        sys.stderr.write("connect_proxy: no https_proxy/http_proxy in env\n")
        return 1
    p = urlparse(proxy_url)
    if not p.hostname or not p.port:
        sys.stderr.write("connect_proxy: proxy URL missing host/port\n")
        return 1
    s = socket.create_connection((p.hostname, p.port), timeout=15)
    lines = [
        f"CONNECT {target_host}:{target_port} HTTP/1.1",
        f"Host: {target_host}:{target_port}",
    ]
    if p.username:
        user = unquote(p.username)
        password = unquote(p.password or "")
        auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {auth}")
    s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            return 1
        buf += chunk
    if b" 200" not in buf.split(b"\r\n")[0]:
        sys.stderr.write(buf.decode(errors="ignore"))
        return 1
    # Any bytes after the CONNECT response headers already belong to
    # the tunnelled stream; forward them first.
    rest = buf.split(b"\r\n\r\n", 1)[1]
    if rest:
        os.write(1, rest)

    def pump(src, dst):
        try:
            while True:
                data = src.recv(65536) if hasattr(src, "recv") else os.read(src, 65536)
                if not data:
                    break
                if hasattr(dst, "sendall"):
                    dst.sendall(data)
                else:
                    os.write(dst, data)
        except Exception:
            pass
        try:
            s.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass

    threading.Thread(target=pump, args=(0, s), daemon=True).start()
    pump(s, 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
