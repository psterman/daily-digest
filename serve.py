#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 output/ 目录以本地 HTTP 提供出去，方便 RSS 阅读器订阅测试。
运行： py -3.12 serve.py
订阅地址： http://127.0.0.1:8000/feed.xml （汇总）
          http://127.0.0.1:8000/board-<fid>.xml （单板块）
          http://127.0.0.1:8000/ （说明页）
"""
import http.server
import socketserver
from pathlib import Path

PORT = 8000
HERE = Path(__file__).resolve().parent
HOST = "0.0.0.0"  # 监听所有网卡，方便手机等同局域网设备订阅


SERVE_DIR = HERE / "output"
if not SERVE_DIR.exists():
    SERVE_DIR = HERE  # 兼容旧版 feed.xml 直接放在根目录


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(SERVE_DIR), **kw)


if __name__ == "__main__":
    with socketserver.TCPServer((HOST, PORT), Handler) as httpd:
        print(f"RSS 服务已启动:")
        print(f"  本机:   http://127.0.0.1:{PORT}/feed.xml")
        print(f"  局域网: http://192.168.31.169:{PORT}/feed.xml")
        print("按 Ctrl+C 停止")
        httpd.serve_forever()
