"""Đóng GiaiDoanInbox cho Windows hoặc macOS. Chạy trên máy đang build."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    separator = os.pathsep
    theme = ROOT / "v9tool_theme"
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        "GiaiDoanInbox",
        "--distpath",
        str(ROOT / "dist"),
        "--workpath",
        str(ROOT / "build"),
        "--specpath",
        str(ROOT / "build"),
        "--collect-all",
        "playwright",
        "--collect-all",
        "PySide6",
        "--hidden-import",
        "browsers",
        "--hidden-import",
        "pancake_client",
        "--hidden-import",
        "connections",
        "--hidden-import",
        "store",
        "--hidden-import",
        "secrets_store",
        "--hidden-import",
        "greenlet",
        "--hidden-import",
        "parallel_inbox",
        "--hidden-import",
        "PySide6",
        "--add-data",
        f"{theme}{separator}v9tool_theme",
        str(ROOT / "v9_app.py"),
    ]
    subprocess.check_call(command, cwd=ROOT)
    guide = ROOT / ("Cach-dung-mac.txt" if sys.platform == "darwin" else "Cach-dung.txt")
    if sys.platform == "darwin":
        target = ROOT / "dist" / "Cach-dung.txt"
    else:
        target = ROOT / "dist" / "GiaiDoanInbox" / "Cach-dung.txt"
    if guide.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(guide, target)


if __name__ == "__main__":
    main()
