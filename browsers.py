"""Trình duyệt có sẵn trên máy để tool mở cửa sổ đăng nhập."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from config import DATA_DIR, USER_DATA_DIR

BROWSER_FILE = DATA_DIR / "browser.json"


def _exists(path: Path) -> bool:
    return path.is_file()


def _chrome_candidates() -> list[Path]:
    if sys.platform == "darwin":
        home = Path.home()
        return [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            home / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
    program = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    program_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    return [
        program / "Google" / "Chrome" / "Application" / "chrome.exe",
        program_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]


def _edge_candidates() -> list[Path]:
    if sys.platform == "darwin":
        return [Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    program = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    program_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    return [
        program / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        program_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]


def installed_browsers() -> list[dict]:
    """Chrome và Edge đang cài trên máy, cộng Chrome đi kèm tool."""
    browsers = [{"id": "bundled", "name": "Chrome của tool"}]
    if any(_exists(path) for path in _chrome_candidates()):
        browsers.append({"id": "chrome", "name": "Google Chrome"})
    if any(_exists(path) for path in _edge_candidates()):
        browsers.append({"id": "msedge", "name": "Microsoft Edge"})
    return browsers


def desktop_app_exe() -> Path | None:
    """Chrome hoặc Edge để mở cửa sổ app. Không dùng hồ sơ via."""
    for path in [*_chrome_candidates(), *_edge_candidates()]:
        if path.is_file():
            return path
    return None


def selected_browser() -> str:
    choices = {item["id"] for item in installed_browsers()}
    saved = ""
    if BROWSER_FILE.exists():
        try:
            saved = str(json.loads(BROWSER_FILE.read_text(encoding="utf-8")).get("id") or "")
        except json.JSONDecodeError:
            saved = ""
    if saved in choices:
        return saved
    if "chrome" in choices:
        return "chrome"
    return "bundled"


def chrome_profiles() -> list[dict]:
    """Hồ sơ Google Chrome trên máy, gồm via đang đăng nhập sẵn."""
    root = _chrome_user_data()
    state_file = root / "Local State"
    if not state_file.is_file():
        return []
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    cache = state.get("profile", {}).get("info_cache", {})
    if not isinstance(cache, dict):
        return []
    profiles = []
    for folder, info in cache.items():
        if not isinstance(info, dict) or not (root / folder).is_dir():
            continue
        name = str(info.get("name") or folder).strip()
        account = str(info.get("gaia_name") or info.get("user_name") or "").strip()
        label = name if not account or account.casefold() == name.casefold() else f"{name} · {account}"
        profiles.append({"id": folder, "name": label})
    counts: dict[str, int] = {}
    for item in profiles:
        counts[item["name"]] = counts.get(item["name"], 0) + 1
    for item in profiles:
        if counts[item["name"]] > 1:
            item["name"] = f"{item['name']} ({item['id']})"
    profiles.sort(key=lambda item: item["name"].casefold())
    return profiles


def selected_profile() -> str:
    profiles = {item["id"] for item in chrome_profiles()}
    saved = ""
    if BROWSER_FILE.exists():
        try:
            saved = str(json.loads(BROWSER_FILE.read_text(encoding="utf-8")).get("profile") or "")
        except json.JSONDecodeError:
            saved = ""
    if saved in profiles:
        return saved
    if "Default" in profiles:
        return "Default"
    return next(iter(profiles), "")


def save_browser(browser_id: str, profile: str = "") -> str:
    choices = {item["id"] for item in installed_browsers()}
    if browser_id not in choices:
        raise ValueError("Máy không có trình duyệt này.")
    payload: dict[str, str] = {"id": browser_id}
    if browser_id == "chrome":
        folders = {item["id"] for item in chrome_profiles()}
        chosen = profile or selected_profile()
        if folders and chosen not in folders:
            raise ValueError("Không thấy hồ sơ Chrome này.")
        if chosen:
            payload["profile"] = chosen
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BROWSER_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return browser_id


def prepare_chrome_profile(folder: str) -> Path:
    """Lấy phiên đăng nhập của hồ sơ Chrome sang thư mục riêng của tool."""
    root = _chrome_user_data()
    source = root / folder
    if not source.is_dir():
        raise RuntimeError("Không thấy hồ sơ Chrome này trên máy.")
    dest_root = USER_DATA_DIR / "via" / folder.replace(" ", "_")
    default = dest_root / "Default"
    if dest_root.exists():
        try:
            shutil.rmtree(dest_root)
        except OSError as exc:
            raise RuntimeError(
                "Cửa sổ Chrome của tool vẫn đang mở. Bấm Đóng cửa sổ rồi mở lại."
            ) from exc
    default.mkdir(parents=True, exist_ok=True)
    local_state = root / "Local State"
    if local_state.is_file():
        _copy_file(local_state, dest_root / "Local State", required=True)
    for name in ("Preferences", "Secure Preferences", "Login Data", "Web Data"):
        src = source / name
        if src.is_file():
            _copy_file(src, default / name, required=name == "Preferences")
    cookie = source / "Network" / "Cookies"
    legacy = source / "Cookies"
    if cookie.is_file():
        _copy_cookie_db(cookie, default / "Network" / "Cookies")
    elif legacy.is_file():
        _copy_cookie_db(legacy, default / "Cookies")
    else:
        raise RuntimeError(
            "Hồ sơ này chưa có phiên đăng nhập. Hãy mở đúng hồ sơ Chrome, đăng nhập via, rồi bấm lại."
        )
    for name in ("Local Storage", "Session Storage"):
        src = source / name
        if src.is_dir():
            _copy_tree(src, default / name)
    _mark_clean_exit(default / "Preferences")
    secure = default / "Secure Preferences"
    if secure.exists():
        try:
            secure.unlink()
        except OSError:
            pass
    _retarget_local_state(dest_root / "Local State", folder)
    return dest_root


def channel_for(browser_id: str) -> str | None:
    if browser_id == "chrome":
        return "chrome"
    if browser_id == "msedge":
        return "msedge"
    return None


def profile_dir(browser_id: str) -> Path:
    if browser_id == "bundled":
        return USER_DATA_DIR
    return USER_DATA_DIR / browser_id


def _chrome_user_data() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    return local / "Google" / "Chrome" / "User Data"


def _copy_file(src: Path, dst: Path, required: bool) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, dst)
        return
    except PermissionError:
        if sys.platform == "win32" and (
            _copy_shared(src, dst) or _copy_backup(src, dst) or _copy_with_esentutl(src, dst)
        ):
            return
    if required:
        raise RuntimeError(
            f"Chrome đang giữ file {src.name} nên chưa mở được. Hãy tắt hẳn Google Chrome, kể cả icon dưới khay giờ, rồi bấm lại."
        )


def _copy_cookie_db(src: Path, dst: Path) -> None:
    """Đọc cookie ngay cả khi Chrome đang mở, ra một file SQLite sạch."""
    if _copy_sqlite(src, dst):
        return
    _copy_file(src, dst, required=True)
    for suffix in ("-wal", "-shm"):
        extra = src.with_name(src.name + suffix)
        if extra.is_file():
            _copy_file(extra, dst.with_name(dst.name + suffix), required=False)


def _copy_sqlite(src: Path, dst: Path) -> bool:
    import sqlite3

    dst.parent.mkdir(parents=True, exist_ok=True)
    source = None
    for query in ("?mode=ro", "?immutable=1"):
        try:
            source = sqlite3.connect(src.as_uri() + query, uri=True, timeout=2)
            break
        except sqlite3.Error:
            source = None
    if source is None:
        return False
    target = None
    try:
        if dst.exists():
            dst.unlink()
        target = sqlite3.connect(dst)
        source.backup(target)
        return True
    except (sqlite3.Error, OSError):
        return False
    finally:
        if target is not None:
            target.close()
        source.close()


def _copy_backup(src: Path, dst: Path) -> bool:
    """Đọc file đang bị khóa nếu Windows cho phép quyền backup."""
    if not _enable_backup_privilege():
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(
        str(src),
        0x80000000,
        0x1 | 0x2 | 0x4,
        None,
        3,
        0x80 | 0x02000000,
        None,
    )
    if handle == wintypes.HANDLE(-1).value:
        return False
    try:
        chunks: list[bytes] = []
        buf = ctypes.create_string_buffer(1024 * 1024)
        read = wintypes.DWORD()
        while True:
            ok = kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(read), None)
            if not ok or read.value == 0:
                break
            chunks.append(buf.raw[: read.value])
        if not chunks:
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"".join(chunks))
        return True
    except OSError:
        return False
    finally:
        kernel32.CloseHandle(handle)


def _enable_backup_privilege() -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    class TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES)]

    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(LUID)]
    advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
    advapi32.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE,
        wintypes.BOOL,
        ctypes.POINTER(TOKEN_PRIVILEGES),
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x20 | 0x8, ctypes.byref(token)):
        return False
    luid = LUID()
    if not advapi32.LookupPrivilegeValueW(None, "SeBackupPrivilege", ctypes.byref(luid)):
        kernel32.CloseHandle(token)
        return False
    privileges = TOKEN_PRIVILEGES()
    privileges.PrivilegeCount = 1
    privileges.Privileges.Luid = luid
    privileges.Privileges.Attributes = 0x2
    ok = bool(advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(privileges), 0, None, None))
    kernel32.CloseHandle(token)
    return ok and ctypes.get_last_error() == 0


def _copy_with_esentutl(src: Path, dst: Path) -> bool:
    """Đọc file Chrome đang khóa. Không in nội dung file."""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "esentutl.exe"
    if not exe.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists():
            dst.unlink()
        result = subprocess.run(
            [str(exe), "/y", str(src), "/d", str(dst), "/o"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and dst.is_file() and dst.stat().st_size > 0


def _copy_shared(src: Path, dst: Path) -> bool:
    """Đọc file Chrome đang giữ khóa, bằng quyền chia sẻ của Windows."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(str(src), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        return False
    try:
        chunks: list[bytes] = []
        buf = ctypes.create_string_buffer(1024 * 1024)
        read = wintypes.DWORD()
        while True:
            ok = kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(read), None)
            if not ok or read.value == 0:
                if not chunks and kernel32.GetLastError():
                    return False
                break
            chunks.append(buf.raw[: read.value])
        dst.write_bytes(b"".join(chunks))
        return True
    except OSError:
        return False
    finally:
        kernel32.CloseHandle(handle)


def _copy_tree(src: Path, dst: Path) -> None:
    for item in src.rglob("*"):
        if not item.is_file() or item.name in {"LOCK", "LOG", "LOG.old"} or item.name.endswith(("-journal", ".lock")):
            continue
        try:
            if item.stat().st_size > 30_000_000:
                continue
        except OSError:
            continue
        _copy_file(item, dst / item.relative_to(src), required=False)


def _retarget_local_state(path: Path, source_folder: str) -> None:
    """Chrome tắt ngay nếu Local State trỏ hồ sơ không có trong bản sao."""
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    profile = data.get("profile")
    if not isinstance(profile, dict):
        profile = {}
        data["profile"] = profile
    cache = profile.get("info_cache") if isinstance(profile.get("info_cache"), dict) else {}
    chosen = cache.get(source_folder) or cache.get("Default") or {}
    if not isinstance(chosen, dict):
        chosen = {}
    profile["info_cache"] = {"Default": chosen}
    profile["last_used"] = "Default"
    profile["profiles_order"] = ["Default"]
    profile["last_active_profiles"] = ["Default"]
    try:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return


def _mark_clean_exit(preferences: Path) -> None:
    if not preferences.is_file():
        return
    try:
        data = json.loads(preferences.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    profile = data.get("profile")
    if not isinstance(profile, dict):
        profile = {}
        data["profile"] = profile
    profile["exit_type"] = "Normal"
    profile["exited_cleanly"] = True
    try:
        preferences.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return
