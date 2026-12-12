#!/usr/bin/env bash
systemctl --user start pdfstudio.service

python3 - << 'PY'
import socket, time
for _ in range(40):
    try:
        with socket.create_connection(("127.0.0.1", 8000), timeout=0.25):
            break
    except OSError:
        time.sleep(0.25)
PY

xdg-open "http://127.0.0.1:8000" >/dev/null 2>&1 &
