"""Trạng thái Pancake, Chrome và Meta API. Ba kết nối không dùng chung một cờ."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

PAGE_ID_RE = re.compile(r"^\d{6,20}$")
INBOX_URL = "https://business.facebook.com/latest/inbox/all"

PANCAKE_LABELS = {
    "disconnected": "Chưa kết nối",
    "checking": "Đang kiểm tra",
    "saved": "Đã lưu khóa",
    "connected": "Đã kết nối",
    "invalid_key": "API key không hợp lệ",
    "no_access": "Không có quyền truy cập",
    "empty": "Không có Shop",
    "no_pages": "Không có Page Facebook",
}

CHROME_LABELS = {
    "disconnected": "Chưa kết nối",
    "tab_found": "Đã tìm thấy tab Facebook",
    "needs_login": "Cần đăng nhập",
    "page_confirmed": "Đã xác nhận truy cập Page",
    "opened_unverified": "Đã mở link, chưa xác minh tab",
    "lost": "Mất kết nối",
    "missing_browser": "Chưa có Chrome",
}

META_API_LABELS = {
    "not_granted": "Chưa cấp quyền",
    "granted": "Đã cấp quyền",
    "expired": "Token hết hạn",
    "missing_permission": "Thiếu quyền quản lý Page",
}


def parse_shops(payload: object) -> list[dict]:
    """Đọc trường shops. Page id luôn là chuỗi. Chỉ lấy page Facebook."""
    if not isinstance(payload, dict):
        raise ValueError("Pancake không trả đối tượng JSON.")
    if payload.get("success") is False:
        message = str(payload.get("message") or payload.get("error") or "API từ chối.")
        raise PermissionError(message)
    raw_shops = payload.get("shops")
    if not isinstance(raw_shops, list):
        raise ValueError("Pancake không trả danh sách shop.")
    shops: list[dict] = []
    for shop in raw_shops:
        if not isinstance(shop, dict):
            continue
        shop_id = str(shop.get("id") or "").strip()
        if not shop_id:
            continue
        pages: list[dict] = []
        seen: set[str] = set()
        for page in shop.get("pages") or []:
            if not isinstance(page, dict):
                continue
            platform = str(page.get("platform") or "facebook").strip().lower()
            if platform not in {"facebook", ""}:
                continue
            page_id = str(page.get("id") or page.get("page_id") or "").strip()
            if not page_id or page_id in seen:
                continue
            seen.add(page_id)
            pages.append({
                "id": page_id,
                "name": str(page.get("name") or page_id),
                "platform": "facebook",
            })
        shops.append({
            "id": shop_id,
            "name": str(shop.get("name") or shop_id),
            "pages": pages,
        })
    return shops


def pancake_status(has_key: bool, shops: list[dict] | None, error_code: str = "") -> dict:
    if error_code == "invalid_key":
        return _pancake("invalid_key", "API key không hợp lệ. Kiểm tra lại khóa trên Pancake rồi kết nối lại.")
    if error_code == "no_access":
        return _pancake("no_access", "Khóa không có quyền truy cập Shop hoặc Page.")
    if error_code == "network":
        return _pancake("disconnected", "Không gọi được Pancake. Kiểm tra mạng rồi tải lại.")
    if not has_key:
        return _pancake("disconnected", "Chưa kết nối Pancake.")
    if shops is None:
        return _pancake("saved", "Đã lưu khóa. Bấm tải lại để lấy Shop và Page.")
    if not shops:
        return _pancake("empty", "API key hợp lệ nhưng không có Shop nào.")
    page_count = sum(len(shop["pages"]) for shop in shops)
    if page_count == 0:
        return _pancake(
            "no_pages",
            "Đã kết nối Pancake nhưng không có Page Facebook. Hãy gắn Page vào Shop trên Pancake rồi tải lại.",
        )
    return _pancake("connected", f"Đã kết nối. {len(shops)} shop, {page_count} page Facebook.")


def _pancake(status: str, message: str) -> dict:
    return {"status": status, "label": PANCAKE_LABELS[status], "message": message}


def chrome_status_after_open(opened: bool, detail: str = "") -> dict:
    """Mở link không đồng nghĩa đã đăng nhập hay đã xác nhận Page."""
    if not opened:
        return {
            "status": "missing_browser",
            "label": CHROME_LABELS["missing_browser"],
            "message": detail or "Chưa tìm thấy Google Chrome.",
            "confirmed": False,
        }
    return {
        "status": "opened_unverified",
        "label": CHROME_LABELS["opened_unverified"],
        "message": (
            "Đã mở link Page trên Chrome. Tool chưa xác minh tab, đăng nhập "
            "hay quyền quản lý Page. Không đánh dấu đã đăng nhập."
        ),
        "confirmed": False,
    }


def meta_api_status() -> dict:
    return {
        "status": "not_granted",
        "label": META_API_LABELS["not_granted"],
        "message": "Chưa cấp quyền Meta API. Phiên Chrome hay khóa Pancake không thay cho quyền này.",
    }


def find_page(shops: list[dict], shop_id: str, page_id: str) -> tuple[dict, dict]:
    shop = next((item for item in shops if item["id"] == shop_id), None)
    if shop is None:
        raise LookupError("Shop không có trong danh sách vừa tải. Hãy tải lại.")
    page = next((item for item in shop["pages"] if item["id"] == page_id), None)
    if page is None:
        raise LookupError("Page không thuộc Shop đang chọn, hoặc Shop này không có Page Facebook.")
    return shop, page


def inbox_url_for(page_id: str) -> str:
    page_id = page_id.strip()
    if not PAGE_ID_RE.fullmatch(page_id):
        raise ValueError("Page ID không hợp lệ. Chỉ dùng đúng ID số từ Pancake.")
    return f"{INBOX_URL}?asset_id={page_id}"


def chrome_executable() -> Path | None:
    import os
    import sys

    if sys.platform == "darwin":
        candidates = (
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        )
    else:
        program = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        program_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        candidates = (
            program / "Google" / "Chrome" / "Application" / "chrome.exe",
            program_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
            local / "Google" / "Chrome" / "Application" / "chrome.exe",
        )
    for path in candidates:
        if path.is_file():
            return path
    return None


def open_page_in_chrome(page_id: str) -> dict:
    """Mở Chrome thường của người dùng. Không đọc cookie hay mật khẩu."""
    url = inbox_url_for(page_id)
    exe = chrome_executable()
    if exe is None:
        status = chrome_status_after_open(False, "Máy chưa có Google Chrome. Hãy cài Chrome và đăng nhập Facebook bằng trình duyệt đó.")
        status["url"] = ""
        return status
    subprocess.Popen([str(exe), url])
    status = chrome_status_after_open(True)
    status["url"] = url
    return status
