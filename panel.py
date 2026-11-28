"""Bảng điều khiển: via chọn page Meta, Pancake lọc đơn, một Chrome chạy danh sách."""

from __future__ import annotations

import json
import queue
import random
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook

import store
from browsers import chrome_profiles, installed_browsers, save_browser, selected_browser, selected_profile
from config import PANEL_PORT
from connections import find_page, meta_api_status, open_page_in_chrome, pancake_status
from modules import MODULES
from pancake_client import PancakeError, fetch_orders, list_shops

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "panel" / "index.html"
PANCAKE_SHOPS: list[dict] = []
PANCAKE_LOADED = False
PANCAKE_ERROR = ""
CHROME = {
    "status": "disconnected",
    "label": "Chưa kết nối",
    "message": "Chưa kết nối Chrome. Hãy mở Chrome, đăng nhập Facebook, rồi bấm Mở Page.",
    "confirmed": False,
    "url": "",
}


class BrowserWorker:
    """Một luồng giữ Chrome. Via đăng nhập và chọn page ở đây, rồi chạy danh sách."""

    def __init__(self) -> None:
        self.commands: queue.Queue[tuple[str, dict]] = queue.Queue()
        self.busy = False
        self.running = False
        self.browser_open = False
        self.progress = ""
        self.last_error = ""
        self.via_pages: list[dict] = []
        self.login_state = "closed"
        self.current_url = ""
        self._guard = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, op: str, **kwargs) -> None:
        with self._guard:
            if self.busy:
                raise RuntimeError("Chrome đang bận. Đợi thao tác hiện tại xong.")
            self.busy = True
            self.last_error = ""
        self.commands.put((op, kwargs))

    def _loop(self) -> None:
        from meta_inbox import MetaInboxAutomation

        bot: MetaInboxAutomation | None = None
        while True:
            try:
                op, kwargs = self.commands.get(timeout=2)
            except queue.Empty:
                self._watch_login(bot)
                continue
            try:
                if op == "open":
                    if not _same_browser(bot):
                        if bot is not None:
                            bot.close()
                        self.progress = "Đang mở cửa sổ đăng nhập..."
                        bot = _automation(MetaInboxAutomation)
                    bot.open_login()
                    self.browser_open = True
                    self.login_state, self.current_url = bot.poll_session()
                elif op == "pages":
                    if bot is None or bot.page is None:
                        raise RuntimeError("Hãy mở Chrome và đăng nhập via trước.")
                    self.via_pages = bot.list_via_pages()
                    if not self.via_pages:
                        raise RuntimeError("Via này chưa thấy page nào.")
                elif op == "use":
                    if bot is None or bot.page is None:
                        raise RuntimeError("Hãy mở Chrome và đăng nhập via trước.")
                    page_id = str(kwargs.get("page_id") or "")
                    name = str(kwargs.get("name") or page_id)
                    bot.use_page(page_id)
                    store.save_meta_page(name, page_id)
                elif op == "close":
                    if bot is not None:
                        bot.close()
                    bot = None
                    self.browser_open = False
                    self.login_state = "closed"
                    self.current_url = ""
                    self.via_pages = []
                elif op == "run":
                    self.running = True
                    bot = self._run_queue(bot, MetaInboxAutomation, kwargs["mode"])
            except Exception as exc:  # noqa: BLE001
                self.last_error = _friendly_browser_error(exc)
                print(f"Lỗi: {self.last_error}", flush=True)
                if bot is not None and _browser_closed(str(exc)):
                    bot = None
                    self.browser_open = False
            finally:
                self.running = False
                self.progress = ""
                with self._guard:
                    self.busy = False

    def _ensure_browser(self, bot, automation_cls):
        if not _same_browser(bot):
            if bot is not None:
                bot.close()
            bot = _automation(automation_cls)
            bot.open_login()
        self.browser_open = True
        return bot

    def _run_queue(self, bot, automation_cls, mode: str):
        meta = store.load_meta_page()
        if not meta.get("page_id"):
            raise RuntimeError("Chưa chọn page. Đăng nhập via, tải page, rồi bấm Chọn page này.")
        batch = store.latest_batch()
        if batch is None:
            raise RuntimeError("Chưa có danh sách từ Pancake.")
        items = store.queued_items(batch["id"])
        if not items:
            raise RuntimeError("Không có dòng nào trong hàng đợi.")
        bot = self._ensure_browser(bot, automation_cls)
        assert bot.page is not None
        bot.use_page(meta["page_id"])
        total = len(items)
        for index, item in enumerate(items, start=1):
            self.progress = f"{index}/{total}"
            store.set_status(item["id"], "running", f"Đang xử lý {index}/{total}")
            if mode == "recheck":
                result = bot.check_lead_stage(item["ten"])
                status, checked = _recheck_status(result.message, result.status, item["giai_doan"])
            else:
                result = bot.update_lead_stage(item["ten"], item["giai_doan"])
                status = result.status if result.status in {"success", "not_found", "error"} else "error"
                checked = item["giai_doan"] if status == "success" else ""
            store.set_status(item["id"], status, result.message, checked)
            if _browser_closed(result.message):
                self.last_error = "Trình duyệt bị đóng. Dòng chưa chạy vẫn nằm trong hàng đợi."
                self.browser_open = False
                return None
            if index < total:
                time.sleep(random.uniform(2.0, 4.0))
        return bot

    def _watch_login(self, bot) -> None:
        if bot is None or bot.ui_page is None:
            self.login_state = "closed"
            self.current_url = ""
            return
        try:
            self.login_state, self.current_url = bot.poll_session()
            self.browser_open = self.login_state != "closed"
        except Exception:  # noqa: BLE001
            self.login_state = "closed"
            self.current_url = ""
            self.browser_open = False


WORKER = BrowserWorker()


def _automation(cls):
    return cls(login_timeout_sec=120, wait_ui=True, browser_id=selected_browser(), profile_folder="")


def _same_browser(bot) -> bool:
    if bot is None or bot.ui_page is None:
        return False
    return bot.browser_id == selected_browser() and not getattr(bot, "profile_folder", "")


def _friendly_browser_error(exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    if "existing browser session" in lowered or "user data directory" in lowered or "singleton" in lowered:
        return "Cửa sổ Chrome của tool đang bị khóa. Bấm Đóng cửa sổ rồi mở lại."
    if "has been closed" in lowered or "target page, context or browser" in lowered:
        return "Cửa sổ vừa mở đã tắt ngay. Bấm Mở cửa sổ đăng nhập thêm lần nữa."
    if len(text) > 280:
        return text[:280]
    return text


def _browser_closed(message: str) -> bool:
    text = message.lower()
    return "targetclosed" in text or "has been closed" in text or "browser has been closed" in text


def _recheck_status(message: str, status: str, expected: str) -> tuple[str, str]:
    if status != "success":
        return status if status in {"not_found", "error"} else "error", ""
    match = re.search(r"Đang là '([^']+)'", message)
    actual = match.group(1) if match else ""
    if actual and _same(actual, expected):
        return "success", actual
    if actual:
        return "lech", actual
    return "error", ""


def _same(left: str, right: str) -> bool:
    return " ".join(left.casefold().split()) == " ".join(right.casefold().split())


def _state() -> dict:
    batch = store.latest_batch()
    items = store.items_of(batch["id"]) if batch else []
    settings = store.load_settings()
    has_key = bool(store.load_api_key())
    return {
        "ok": True,
        "running": WORKER.running,
        "busy": WORKER.busy,
        "browser_open": WORKER.browser_open,
        "login_state": WORKER.login_state,
        "current_url": WORKER.current_url,
        "via_pages": WORKER.via_pages,
        "progress": WORKER.progress,
        "last_error": WORKER.last_error,
        "meta_page": store.load_meta_page(),
        "browsers": installed_browsers(),
        "browser_id": selected_browser(),
        "modules": MODULES,
        "chrome_profiles": chrome_profiles(),
        "chrome_profile": selected_profile(),
        "shops": PANCAKE_SHOPS,
        "settings": {
            "shop_id": settings["shop_id"],
            "shop_name": settings["shop_name"],
            "page_id": settings["page_id"],
            "page_name": settings["page_name"],
            "has_key": has_key,
        },
        "connections": {
            "pancake": pancake_status(has_key, PANCAKE_SHOPS if PANCAKE_LOADED else None, PANCAKE_ERROR),
            "chrome": CHROME,
            "meta_api": meta_api_status(),
        },
        "ready_for_orders": bool(has_key and settings["shop_id"] and settings["page_id"]),
        "batch": batch,
        "counts": store.counts(batch["id"]) if batch else {},
        "items": items,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path in {"/", "/index.html"}:
            body = INDEX.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/state":
            self._json(200, _state())
            return
        if path == "/api/export.xlsx":
            self._export()
            return
        self._json(404, {"ok": False, "error": "Không có đường dẫn này."})

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        try:
            data = self._read()
            if path == "/api/browser":
                if WORKER.browser_open:
                    raise RuntimeError("Đóng cửa sổ đang mở trước khi đổi trình duyệt.")
                chosen = save_browser(str(data.get("id") or ""), str(data.get("profile") or ""))
                self._json(200, {"ok": True, "browser_id": chosen, "chrome_profile": selected_profile()})
                return
            if path == "/api/meta/open":
                WORKER.submit("open")
                self._json(200, {"ok": True})
                return
            if path == "/api/meta/pages":
                WORKER.submit("pages")
                self._json(200, {"ok": True})
                return
            if path == "/api/meta/use":
                WORKER.submit(
                    "use",
                    page_id=str(data.get("page_id") or ""),
                    name=str(data.get("name") or ""),
                )
                self._json(200, {"ok": True})
                return
            if path == "/api/meta/close":
                WORKER.submit("close")
                self._json(200, {"ok": True})
                return
            if path == "/api/pancake/pages":
                self._load_pancake_pages(data)
                return
            if path == "/api/pancake/select":
                self._select_page(data)
                return
            if path == "/api/chrome/open":
                self._open_chrome(data)
                return
            if path == "/api/preview":
                if WORKER.running:
                    raise RuntimeError("Đang chạy, chưa lấy danh sách mới.")
                self._preview(data)
                return
            if path == "/api/run":
                self._queue_and_start(data, str(data.get("mode") or "set"))
                return
            if path == "/api/retry":
                self._retry(data)
                return
            self._json(404, {"ok": False, "error": "Không có đường dẫn này."})
        except PancakeError as exc:
            self._json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._json(400, {"ok": False, "error": str(exc)})

    def _load_pancake_pages(self, data: dict) -> None:
        global PANCAKE_SHOPS, PANCAKE_LOADED, PANCAKE_ERROR
        current = store.load_settings()
        typed = str(data.get("api_key") or "").strip()
        key = typed or store.load_api_key()
        if not key:
            PANCAKE_ERROR = "invalid_key"
            raise PancakeError("Chưa có API key Pancake.", "invalid_key")
        store.save_settings(str(data.get("shop_id") or current["shop_id"]), key)
        try:
            shops = list_shops(store.load_api_key())
        except PancakeError as exc:
            PANCAKE_ERROR = exc.code if exc.code in {"invalid_key", "no_access", "network"} else "invalid_key"
            PANCAKE_LOADED = False
            raise
        PANCAKE_ERROR = ""
        PANCAKE_LOADED = True
        PANCAKE_SHOPS = shops
        self._json(200, {"ok": True, "shops": shops, "pancake": pancake_status(True, shops)})

    def _select_page(self, data: dict) -> None:
        if not PANCAKE_LOADED:
            raise RuntimeError("Hãy kết nối Pancake và tải danh sách trước khi chọn Page.")
        shop, page = find_page(
            PANCAKE_SHOPS,
            str(data.get("shop_id") or ""),
            str(data.get("page_id") or ""),
        )
        saved = store.save_selection(shop["id"], shop["name"], page["id"], page["name"])
        self._json(200, {"ok": True, "selection": saved})

    def _open_chrome(self, data: dict) -> None:
        global CHROME
        page_id = str(data.get("page_id") or store.load_settings()["page_id"] or "")
        if not page_id:
            raise RuntimeError("Hãy chọn Page từ Pancake trước khi mở Chrome.")
        CHROME = open_page_in_chrome(page_id)
        if not CHROME.get("confirmed") and CHROME.get("status") == "missing_browser":
            raise RuntimeError(str(CHROME.get("message") or "Chưa tìm thấy Chrome."))
        self._json(200, {"ok": True, "chrome": CHROME})

    def _preview(self, data: dict) -> None:
        shop_id = str(data.get("shop_id") or "")
        api_key = str(data.get("api_key") or "")
        store.save_settings(shop_id, api_key)
        saved = store.load_settings()
        page_id = str(data.get("page_id") or "")
        if PANCAKE_LOADED:
            shop, page = find_page(PANCAKE_SHOPS, saved["shop_id"] or shop_id, page_id)
            store.save_selection(shop["id"], shop["name"], page["id"], page["name"])
            saved = store.load_settings()
            page_id = page["id"]
        api_key = store.load_api_key()
        if not api_key:
            raise PancakeError("Chưa có API key Pancake.", "invalid_key")
        statuses = data.get("statuses") if isinstance(data.get("statuses"), list) else [1]
        rows = fetch_orders(
            shop_id=saved["shop_id"] or shop_id,
            api_key=api_key,
            statuses=[int(item) for item in statuses],
            start_date=str(data.get("start_date") or ""),
            end_date=str(data.get("end_date") or ""),
            page_id=page_id,
        )
        giai_doan = str(data.get("giai_doan") or "Đủ tiêu chuẩn")
        store.replace_batch(
            page_name=saved.get("page_name") or str(data.get("page_name") or ""),
            page_id=page_id,
            giai_doan=giai_doan,
            rows=rows,
        )
        self._json(200, {"ok": True, "total": len(rows)})

    def _queue_and_start(self, data: dict, mode: str) -> None:
        if not store.load_settings().get("page_id"):
            raise RuntimeError("Chưa chọn Page từ Pancake. Kết nối Pancake, chọn Shop và Page, rồi lưu.")
        batch = store.latest_batch()
        if batch is None:
            raise RuntimeError("Chưa có danh sách từ Pancake.")
        ids = data.get("ids") if isinstance(data.get("ids"), list) else []
        giai_doan = str(data.get("giai_doan") or batch["giai_doan"] or "Đủ tiêu chuẩn")
        count = store.mark_queued(batch["id"], [int(item) for item in ids], giai_doan)
        if count <= 0:
            raise RuntimeError("Không có dòng hợp lệ để chạy.")
        if mode not in {"set", "recheck"}:
            raise RuntimeError("Chế độ chạy không hợp lệ.")
        WORKER.submit("run", mode=mode)
        self._json(200, {"ok": True, "queued": count})

    def _retry(self, data: dict) -> None:
        if not store.load_settings().get("page_id"):
            raise RuntimeError("Chưa chọn Page từ Pancake.")
        batch = store.latest_batch()
        if batch is None:
            raise RuntimeError("Chưa có danh sách.")
        giai_doan = str(data.get("giai_doan") or batch["giai_doan"] or "Đủ tiêu chuẩn")
        count = store.requeue(batch["id"], ["error", "not_found", "lech"])
        if count <= 0:
            raise RuntimeError("Không có dòng lỗi để chạy lại.")
        store.set_queued_stage(batch["id"], giai_doan)
        WORKER.submit("run", mode="set")
        self._json(200, {"ok": True, "queued": count})

    def _export(self) -> None:
        batch = store.latest_batch()
        items = store.items_of(batch["id"]) if batch else []
        book = Workbook()
        sheet = book.active
        sheet.append(["ten", "ten_don", "phone", "order_id", "order_status", "giai_doan", "status", "message", "note"])
        for item in items:
            sheet.append([
                item["ten"], item["ten_don"], item["phone"], item["order_id"],
                item["order_status"], item["giai_doan"], item["status"], item["message"], item["note"],
            ])
        buffer = BytesIO()
        book.save(buffer)
        body = buffer.getvalue()
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.send_header("Content-Disposition", "attachment; filename=danh_sach_lead.xlsx")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _autoload_shops() -> None:
    """Có khóa đã lưu thì tải Shop/Page ngay, để người dùng chọn được mà không bấm lại."""
    global PANCAKE_SHOPS, PANCAKE_LOADED, PANCAKE_ERROR
    key = store.load_api_key()
    if not key:
        return
    try:
        shops = list_shops(key)
    except PancakeError as exc:
        PANCAKE_ERROR = exc.code if exc.code in {"invalid_key", "no_access", "network"} else "invalid_key"
        PANCAKE_LOADED = False
        return
    PANCAKE_SHOPS = shops
    PANCAKE_LOADED = True
    PANCAKE_ERROR = ""


def main() -> None:
    threading.Thread(target=_autoload_shops, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PANEL_PORT), Handler)
    print(f"Mở bảng điều khiển: http://127.0.0.1:{PANEL_PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
