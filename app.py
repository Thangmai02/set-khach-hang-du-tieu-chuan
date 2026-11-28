"""Mở app. Nếu bảng chưa chạy thì bật lên, rồi mở cửa sổ app."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

from browsers import desktop_app_exe
from config import PANEL_PORT

ROOT = Path(__file__).resolve().parent
URL = f"http://127.0.0.1:{PANEL_PORT}"


def _up() -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", PANEL_PORT)) == 0


def main() -> None:
    if not _up():
        subprocess.Popen(
            [sys.executable, str(ROOT / "panel.py")],
            cwd=str(ROOT),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        for _ in range(40):
            if _up():
                break
            time.sleep(0.25)
    if not _up():
        raise SystemExit("Chưa mở được app. Chạy python panel.py trong thư mục tool.")
    exe = desktop_app_exe()
    if exe is None:
        raise SystemExit("Máy chưa có Google Chrome hoặc Microsoft Edge.")
    subprocess.Popen([str(exe), f"--app={URL}"])
    print(f"Đã mở app: {URL}")


if __name__ == "__main__":
    main()
