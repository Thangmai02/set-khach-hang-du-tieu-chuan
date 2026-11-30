"""Nhân hồ sơ trình duyệt gốc. Mỗi hồ sơ một cửa sổ, mỗi tên chỉ một hồ sơ."""

from __future__ import annotations

import ctypes
import multiprocessing as mp
import queue
import shutil
import sqlite3
import sys
from multiprocessing.queues import Queue as MpQueue
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path

_SKIP_DIRS = {
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "ShaderCache",
    "Crashpad",
    "BrowserMetrics",
    "chrome",
    "msedge",
}
_SKIP_FILES = {"SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"}


def machine_slots() -> tuple[int, str]:
    """Số tab Inbox nên mở, dựa trên RAM còn trống. Tối đa 20."""
    avail_mb = _available_ram_mb()
    slots = max(1, min(20, (avail_mb - 1600) // 550))
    text = f"RAM trống khoảng {avail_mb} MB. Máy này nên mở tối đa {slots} luồng."
    return slots, text


def _available_ram_mb() -> int:
    if sys.platform == "darwin":
        return _darwin_available_ram_mb()
    class _MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 4096
    return int(status.ullAvailPhys // (1024 * 1024))


def _darwin_available_ram_mb() -> int:
    import subprocess

    try:
        page = subprocess.run(["pagesize"], capture_output=True, text=True, check=False)
        page_size = int((page.stdout or "4096").strip())
        vm = subprocess.run(["vm_stat"], capture_output=True, text=True, check=False)
        free_pages = 0
        for line in vm.stdout.splitlines():
            if line.startswith(("Pages free", "Pages inactive", "Pages speculative")):
                free_pages += int(line.split(":")[1].strip().rstrip("."))
        if free_pages <= 0:
            return 8192
        return int(free_pages * page_size // (1024 * 1024))
    except (OSError, ValueError):
        return 8192


class _LineWriter:
    def __init__(self, sink: MpQueue, holder: list[str]) -> None:
        self._sink = sink
        self._holder = holder
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit(line)
        return len(text)

    def flush(self) -> None:
        if self._buf:
            self._emit(self._buf)
            self._buf = ""

    def _emit(self, line: str) -> None:
        if not line:
            return
        if line.startswith("@@"):
            self._sink.put(line + "\n")
            return
        current = self._holder[0]
        if current:
            self._sink.put(f"@@LOG|{current}|{line}\n")
        else:
            self._sink.put(line + "\n")


def _cookies_file(profile: Path) -> Path | None:
    for relative in ("Default/Network/Cookies", "Default/Cookies"):
        path = profile / relative
        if path.is_file():
            return path
    return None


def _cookie_db_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text or "unable to open" in text


def profile_session_state(profile: Path) -> str:
    """missing: chưa có thư mục. empty: chưa đăng nhập. busy: Chrome đang giữ file. ready: có phiên Facebook."""
    if not profile.exists():
        return "missing"
    cookies = _cookies_file(profile)
    if cookies is None:
        return "empty"
    try:
        connection = sqlite3.connect(f"{cookies.as_uri()}?mode=ro", uri=True, timeout=1)
    except sqlite3.OperationalError as exc:
        if _cookie_db_busy(exc):
            return "busy"
        return "empty"
    try:
        row = connection.execute(
            "select 1 from cookies where name = 'c_user' and host_key like '%facebook.com%' limit 1"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _cookie_db_busy(exc):
            return "busy"
        return "empty"
    finally:
        connection.close()
    return "ready" if row else "empty"


def prepare_profile_copies(source: Path, count: int) -> list[Path]:
    """Chép hồ sơ gốc thành từng bản riêng. Mỗi bản chỉ một cửa sổ."""
    state = profile_session_state(source)
    if state in ("missing", "empty"):
        raise RuntimeError(
            "Chưa có phiên Facebook trong browser_data. "
            "Bấm Đổi tài khoản, đăng nhập, giải captcha trên cửa sổ Chrome, đóng cửa sổ đó, rồi chạy luồng. "
            "Tool không nhân hồ sơ trống."
        )
    if state == "busy":
        raise RuntimeError(
            "Chrome của tool đang mở browser_data. Đóng cửa sổ đó rồi chạy lại. Tool không nhân hồ sơ đang mở."
        )
    root = source.parent / "browser_data_slots"
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index in range(count):
        dest = root / str(index + 1)
        try:
            shutil.copytree(source, dest, ignore=_ignore_profile)
        except OSError as exc:
            raise RuntimeError(
                "Không nhân được hồ sơ. Hãy đóng cửa sổ trình duyệt cũ của tool rồi chạy lại. "
                f"({exc})"
            ) from exc
        paths.append(dest)
    return paths


def _ignore_profile(folder: str, names: list[str]) -> list[str]:
    del folder
    skipped = []
    for name in names:
        if name in _SKIP_DIRS or name in _SKIP_FILES or name.endswith(".lock"):
            skipped.append(name)
    return skipped


def slot_worker(
    profile: str,
    asset_id: str,
    fast: bool,
    task_q: MpQueue,
    result_q: MpQueue,
    log_q: MpQueue,
    stop: MpEvent,
    pause: MpEvent | None = None,
) -> None:
    """Một hồ sơ sao. Mở Inbox như lúc đầu, hết tên thì đóng cửa sổ."""
    holder = [""]
    sys.stdout = _LineWriter(log_q, holder)
    sys.stderr = sys.stdout
    from meta_inbox import MetaInboxAutomation

    bot = MetaInboxAutomation(login_timeout_sec=300, wait_ui=True, browser_id="bundled")
    bot.profile_path = profile
    bot.fast = fast
    try:
        print(f"Mở hồ sơ sao: {profile}")
        bot.start(asset_id)
        while True:
            if stop.is_set():
                break
            if pause is not None and pause.is_set():
                stop.wait(0.3)
                continue
            try:
                item = task_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            index, ten, stage = item
            safe = str(ten).replace("|", "/")
            holder[0] = str(index)
            log_q.put(f"@@BEGIN|{index}|0|{safe}\n")
            try:
                result = bot.update_lead_stage(str(ten), str(stage))
                result_q.put(("done", index, ten, stage, result.status, result.message))
            except Exception as exc:  # noqa: BLE001
                result_q.put(("done", index, ten, stage, "error", str(exc)))
            finally:
                holder[0] = ""
    except Exception as exc:  # noqa: BLE001
        log_q.put(f"Hồ sơ sao không mở được: {exc}\n")
    finally:
        print("Hết tên trên hồ sơ này. Đóng cửa sổ.")
        try:
            bot.close()
        except Exception:  # noqa: BLE001
            pass


def start_slots(
    profile_paths: list[str],
    asset_id: str,
    fast: bool,
    jobs: list[tuple[int, str, str]],
):
    """Mỗi hồ sơ một tiến trình. Ít tên hơn số hồ sơ thì chỉ mở bằng số tên."""
    ctx = mp.get_context("spawn")
    count = len(profile_paths)
    task_q: MpQueue = ctx.Queue()
    result_q: MpQueue = ctx.Queue()
    log_q: MpQueue = ctx.Queue()
    stop: MpEvent = ctx.Event()
    pause: MpEvent = ctx.Event()
    for item in jobs:
        task_q.put(item)
    for _ in range(count):
        task_q.put(None)
    workers = []
    for profile in profile_paths:
        proc = ctx.Process(
            target=slot_worker,
            args=(profile, asset_id, fast, task_q, result_q, log_q, stop, pause),
        )
        proc.start()
        workers.append(proc)
    return count, task_q, result_q, log_q, stop, pause, workers
