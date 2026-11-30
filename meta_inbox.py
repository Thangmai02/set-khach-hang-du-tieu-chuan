"""Tự động hóa Meta Business Suite Inbox: tìm khách và set giai đoạn."""

from __future__ import annotations

import re
import socket
import subprocess
import sys
import time
import urllib.request
import unicodedata
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
from typing import Optional

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from config import (
    ELEMENT_TIMEOUT_MS,
    HEADLESS,
    INBOX_URL,
    KNOWN_STAGES,
    LOCALE,
    LOGIN_URL,
    SCREENSHOTS_DIR,
    TOOL_URL,
    SEARCH_SELECTORS,
    SHORT_TIMEOUT_MS,
    TYPE_DELAY_MS,
    USER_DATA_DIR,
    VIEWPORT,
    WAIT_AFTER_CONV_CLICK_MS,
    WAIT_AFTER_DROPDOWN_OPEN_MS,
    WAIT_AFTER_MARK_LEAD_MS,
    WAIT_AFTER_SEARCH_MS,
    WAIT_AFTER_STAGE_CLICK_MS,
    WAIT_CONV_STABLE_MS,
    WAIT_PANEL_READY_MS,
    WAIT_POPUP_POLL_MS,
    WAIT_SEARCH_RESULT_MAX_MS,
    WAIT_STAGE_VERIFY_MS,
)


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_cdp_http(port: int, proc: subprocess.Popen) -> str:
    """Đợi Chrome nghe đúng cổng đã chọn. Ống nội bộ của Playwright không mở cổng này."""
    url = f"http://127.0.0.1:{port}/json/version"
    deadline = time.time() + 20
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                "Trình duyệt gốc đã đóng. Hãy đóng cửa sổ trình duyệt cũ của tool rồi chạy lại."
            )
        try:
            with urllib.request.urlopen(url, timeout=0.5) as resp:
                if resp.status == 200:
                    return f"http://127.0.0.1:{port}"
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    raise RuntimeError("Không mở được cổng của trình duyệt gốc để chia luồng.")


@dataclass
class UpdateResult:
    status: str  # success | not_found | error
    message: str


def _is_login_url(url: str) -> bool:
    """Trang đăng nhập hoặc đang chờ người dùng xác minh. Không được điều hướng đi."""
    text = url.lower()
    marks = (
        "login",
        "checkpoint",
        "two_step",
        "two_factor",
        "auth_platform",
        "recover",
        "challenge",
        "authentication",
        "approvals",
    )
    return any(mark in text for mark in marks)


def _is_facebook_url(url: str) -> bool:
    return "facebook.com" in url.lower()


def _pages_from_document(tab: Page) -> list[dict]:
    raw = tab.evaluate(
        """() => {
          const pages = [];
          const seen = new Set();
          for (const a of document.querySelectorAll('a[href]')) {
            const href = a.href || '';
            const byId = href.match(/[?&]id=(\\d{8,})/);
            const byPath = href.match(/facebook\\.com\\/(\\d{8,})(?:\\/|\\?|$)/);
            const id = (byId && byId[1]) || (byPath && byPath[1]) || '';
            const name = (a.innerText || '').trim().split('\\n')[0];
            if (!id || !name || name.length > 80 || seen.has(id)) continue;
            if (/^(trang|pages|xem trang|facebook)$/i.test(name)) continue;
            seen.add(id);
            pages.push({ id, name });
          }
          return pages.slice(0, 80);
        }"""
    )
    if not isinstance(raw, list):
        return []
    pages = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        page_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if page_id and name:
            pages.append({"id": page_id, "name": name})
    return pages


def _installed_chrome() -> bool:
    """Google Chrome đã cài trên máy. Hồ sơ vẫn là browser_data của tool."""
    if sys.platform == "darwin":
        candidates = (
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        )
        return any(path.is_file() for path in candidates)
    roots = (
        os.environ.get("PROGRAMFILES", ""),
        os.environ.get("PROGRAMFILES(X86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
    )
    return any((Path(root) / "Google/Chrome/Application/chrome.exe").is_file() for root in roots if root)


class MetaInboxAutomation:
    """Điều khiển trình duyệt persistent để cập nhật lead stage."""

    def __init__(
        self,
        login_timeout_sec: float = 300.0,
        wait_ui: bool = False,
        browser_id: str = "",
        profile_folder: str = "",
    ) -> None:
        self._pw: Optional[Playwright] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.login_timeout_sec = login_timeout_sec
        self.wait_ui = wait_ui
        self.inbox_url = INBOX_URL
        self.browser_id = browser_id or "bundled"
        self.profile_folder = profile_folder
        self.ui_page: Optional[Page] = None
        self.via_ready = False
        self.single_window = False
        self.profile_path = ""
        self.fast = False
        self.prefer_installed_chrome = True
        self.share_port = False
        self.cdp_url = ""
        self._chrome_proc: subprocess.Popen | None = None
        self._cdp_browser = None

    def start(self, asset_id: str = "") -> Page:
        """Mở trình duyệt gốc trong browser_data, đợi login thủ công, rồi set giai đoạn."""
        self.single_window = False
        if not self.browser_id:
            self.browser_id = "bundled"
        from browsers import profile_dir

        profile = Path(self.profile_path) if self.profile_path else profile_dir(self.browser_id)
        print(f"Trình duyệt gốc: {profile}")
        self._launch(asset_id)
        self._ensure_work_page()
        assert self.page is not None
        self.page.goto(self.inbox_url, wait_until="domcontentloaded")

        print("\n=== Meta Business Suite Inbox ===")
        print(f"Đã mở: {self.inbox_url}")
        print("Nếu chưa đăng nhập, hãy login thủ công trên cửa sổ trình duyệt.")
        print("Session được giữ trong browser_data — lần sau thường không cần login lại.")
        self._wait_until_ready()

        if "inbox" not in (self.page.url or "").lower():
            self.page.goto(self.inbox_url, wait_until="domcontentloaded")
            self.page.wait_for_timeout(2000)

        self.via_ready = True
        return self.page

    def open_login(self) -> Page:
        """Mở Chrome cho via. Trang đang xác minh thì để nguyên, không chuyển đi."""
        self._launch("")
        assert self.ui_page is not None
        try:
            current = self.ui_page.url or ""
        except Exception:  # noqa: BLE001
            current = ""
        if not _is_login_url(current):
            self._open_url("https://www.facebook.com/", self.ui_page)
            state, url = self.poll_session()
            if state != "ready" and not _is_login_url(url):
                self._open_url(LOGIN_URL, self.ui_page)
        print(f"Chrome via: {self.ui_page.url}", flush=True)
        try:
            self.ui_page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        return self.ui_page

    def poll_session(self) -> tuple[str, str]:
        """closed | login | ready, và địa chỉ cửa sổ app."""
        if self.ui_page is None:
            return "closed", ""
        try:
            url = self.ui_page.url or ""
        except Exception:  # noqa: BLE001
            self.ui_page = None
            self.page = None
            self.via_ready = False
            return "closed", ""
        if _is_login_url(url):
            self.via_ready = False
            return "login", url
        if self.via_ready:
            return "ready", url
        if _is_facebook_url(url) and self._has_session():
            self.via_ready = True
            return "ready", url
        return "login", url

    def _open_url(self, url: str, page: Optional[Page] = None) -> None:
        target = page or self.ui_page or self.page
        assert target is not None
        last_error: Optional[Exception] = None
        for _ in range(2):
            try:
                target.goto(url, wait_until="commit", timeout=20000)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
            current = target.url or ""
            if current and not current.startswith("about:"):
                return
            target.wait_for_timeout(700)
        detail = str(last_error or "").strip()
        if detail and "\\" not in detail and len(detail) < 160:
            raise RuntimeError(f"Chrome đã mở nhưng chưa vào Facebook. {detail}")
        raise RuntimeError("Chrome đã mở nhưng chưa vào Facebook. Đóng cửa sổ đó rồi bấm mở lại.")

    def session_status(self) -> str:
        """closed | login | ready."""
        state, _url = self.poll_session()
        return state

    def list_via_pages(self) -> list[dict]:
        """Đọc các page mà via đang đăng nhập được phép cầm."""
        if self.context is None or not self.via_ready:
            raise RuntimeError("Via chưa đăng nhập. Hãy đăng nhập Facebook trên cửa sổ app.")

        tab = self.context.new_page()
        try:
            for url in (
                "https://www.facebook.com/pages/?category=your_pages",
                "https://www.facebook.com/bookmarks/pages",
            ):
                tab.goto(url, wait_until="domcontentloaded", timeout=45000)
                tab.wait_for_timeout(1800)
                if _is_login_url(tab.url or ""):
                    raise RuntimeError(
                        "Via chưa đăng nhập. Hãy đăng nhập trên cửa sổ Chrome rồi tải page lại."
                    )
                pages = _pages_from_document(tab)
                if pages:
                    return pages
        finally:
            tab.close()
        raise RuntimeError(
            "Đã đăng nhập nhưng chưa thấy page nào. Hãy kiểm tra via này có đang cầm page không."
        )

    def use_page(self, page_id: str) -> None:
        """Chuyển Inbox sang page vừa chọn, không rời màn hình tool."""
        if not self.via_ready:
            raise RuntimeError("Via chưa đăng nhập.")
        page_id = page_id.strip()
        if not page_id:
            raise RuntimeError("Chưa chọn page.")
        self.inbox_url = f"{INBOX_URL}?asset_id={page_id}"
        work = self._ensure_work_page()
        work.goto(self.inbox_url, wait_until="domcontentloaded", timeout=45000)
        if self.ui_page is not None:
            try:
                self.ui_page.bring_to_front()
            except Exception:  # noqa: BLE001
                pass

    def _launch(self, asset_id: str) -> None:
        if self.context is not None and self.ui_page is not None:
            try:
                if self.ui_page.url is not None:
                    return
            except Exception:  # noqa: BLE001
                self.close()
        from browsers import channel_for, profile_dir

        profile = Path(self.profile_path) if self.profile_path else profile_dir(self.browser_id)
        profile.mkdir(parents=True, exist_ok=True)
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        options = {
            "user_data_dir": str(profile),
            "headless": HEADLESS,
            "no_viewport": True,
            "locale": LOCALE,
            "chromium_sandbox": True,
            "ignore_default_args": True,
            "args": [
                f"--user-data-dir={profile}",
                "--remote-debugging-pipe",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        }
        channel = channel_for(self.browser_id)
        if channel:
            options["channel"] = channel
        elif self.prefer_installed_chrome and _installed_chrome():
            options["channel"] = "chrome"
            print("Mở Google Chrome của tool, hồ sơ riêng browser_data. Captcha hiện để bạn tự giải.")
        try:
            self.context = self._open_persistent_context(options)
        except Exception:
            if options.get("channel") == "chrome" and not channel:
                print("Google Chrome không mở được. Đổi sang Chromium của tool. Captcha có thể không hiện.")
                options.pop("channel", None)
                try:
                    self.context = self._open_persistent_context(options)
                except Exception:
                    self._pw.stop()
                    self._pw = None
                    raise
            else:
                self._pw.stop()
                self._pw = None
                raise
        self.ui_page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.ui_page.set_default_timeout(ELEMENT_TIMEOUT_MS)
        self.page = None
        self.inbox_url = f"{INBOX_URL}?asset_id={asset_id}" if asset_id else INBOX_URL

    def _open_persistent_context(self, options: dict) -> BrowserContext:
        assert self._pw is not None
        try:
            return self._pw.chromium.launch_persistent_context(**options)
        except Exception:
            if not options.get("chromium_sandbox", True):
                raise
            relaxed = dict(options)
            relaxed["chromium_sandbox"] = False
            return self._pw.chromium.launch_persistent_context(**relaxed)

    def _launch_shared(self, profile: Path) -> None:
        """Mở trình duyệt gốc với cổng cục bộ để các luồng cùng nối vào."""
        assert self._pw is not None
        port = _free_local_port()
        proc = subprocess.Popen(
            [
                self._pw.chromium.executable_path,
                f"--user-data-dir={profile}",
                f"--remote-debugging-port={port}",
                "--remote-debugging-address=127.0.0.1",
                "--no-first-run",
                "--no-default-browser-check",
                "--lang=vi-VN",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._chrome_proc = proc
        try:
            self.cdp_url = _wait_cdp_http(port, proc)
            browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        except Exception:
            if proc.poll() is None:
                proc.terminate()
            self._chrome_proc = None
            raise
        self._cdp_browser = browser
        if not browser.contexts:
            raise RuntimeError("Trình duyệt gốc chưa sẵn sàng để chia luồng.")
        self.context = browser.contexts[0]

    def _has_session(self) -> bool:
        if self.context is None:
            return False
        try:
            cookies = self.context.cookies("https://www.facebook.com")
        except Exception:  # noqa: BLE001
            return False
        return any(item.get("name") == "c_user" and item.get("value") for item in cookies)

    def open_account_window(self) -> None:
        """Mở trình duyệt gốc để đổi tài khoản. Không đóng cửa sổ."""
        self._launch("")
        assert self.ui_page is not None
        try:
            current = self.ui_page.url or ""
        except Exception:  # noqa: BLE001
            current = ""
        if not _is_login_url(current):
            self._open_url("https://www.facebook.com/", self.ui_page)
        try:
            self.ui_page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass

    def read_account_label(self) -> tuple[str, bool]:
        """Tên tài khoản đang thấy, và cửa sổ có đang ở trang đăng nhập hay không."""
        page = self.ui_page
        if page is None:
            return "", False
        try:
            url = page.url or ""
        except Exception:  # noqa: BLE001
            return "", False
        if _is_login_url(url):
            return "", True
        try:
            name = page.evaluate(
                """() => {
                  const bad = /facebook|messenger|emoji|sticker|thông báo|notification|menu|tìm kiếm|search|logo/i;
                  const generic = /^(tài khoản|account|your profile|trang cá nhân|menu|đoạn chat|inbox)$/i;
                  const imgs = [];
                  document.querySelectorAll('[role="banner"] img[alt], [role="navigation"] img[alt]')
                    .forEach((img) => imgs.push(img));
                  for (const img of imgs) {
                    const alt = (img.getAttribute('alt') || '').trim();
                    if (!alt || alt.length > 80 || bad.test(alt) || generic.test(alt)) continue;
                    return alt;
                  }
                  const width = window.innerWidth || 1200;
                  for (const el of document.querySelectorAll('[aria-label]')) {
                    const label = (el.getAttribute('aria-label') || '').trim();
                    if (!label || label.length > 80 || bad.test(label) || generic.test(label)) continue;
                    const box = el.getBoundingClientRect();
                    if (box.width > 0 && box.top >= 0 && box.top < 90 && box.right > width * 0.65) return label;
                  }
                  for (const el of document.querySelectorAll('[aria-label]')) {
                    const label = (el.getAttribute('aria-label') || '').trim();
                    const match = label.match(/^(?:Tài khoản|Account|Trang cá nhân của bạn|Your profile)\\s*[:,-]\\s*(.+)$/i);
                    if (match && match[1] && match[1].length <= 80) return match[1].trim();
                  }
                  return '';
                }"""
            )
        except Exception:  # noqa: BLE001
            name = ""
        name = str(name or "").strip()
        if name:
            return name, False
        if self._has_session():
            return "Đã đăng nhập", False
        return "", False

    def _ensure_work_page(self) -> Page:
        """Tab Inbox riêng, để cửa sổ app vẫn là giao diện tool. CLI dùng đúng một cửa sổ."""
        if self.page is not None and (self.single_window or self.page is not self.ui_page):
            try:
                _ = self.page.url
                return self.page
            except Exception:  # noqa: BLE001
                self.page = None
        if self.context is None:
            raise RuntimeError("Cửa sổ app chưa mở.")
        self.page = self.context.new_page()
        self.page.set_default_timeout(ELEMENT_TIMEOUT_MS)
        return self.page

    def _open_fresh_inbox_tab(self) -> Page:
        """Mỗi khách một tab Inbox sạch. Login chỉ hỏi một lần ở start()."""
        if self.context is None:
            raise RuntimeError("Cửa sổ trình duyệt chưa mở.")
        fresh = self.context.new_page()
        fresh.set_default_timeout(ELEMENT_TIMEOUT_MS)
        old = self.page
        self.page = fresh
        print("  Mở tab Inbox mới.", flush=True)
        fresh.goto(self.inbox_url, wait_until="domcontentloaded", timeout=45000)
        if self.via_ready:
            self._wait_for_inbox_search()
        else:
            self._wait_until_ready()
        if old is not None and old is not fresh and (self.single_window or old is not self.ui_page):
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
            if self.single_window:
                self.ui_page = fresh
        return fresh

    def _wait_for_inbox_search(self) -> None:
        """Đợi ô search trên tab mới. Hết session thì quay lại bước login."""
        assert self.page is not None
        deadline = time.time() + 25
        while time.time() < deadline:
            if self._search_box_visible():
                return
            url = (self.page.url or "").lower()
            if _is_login_url(url):
                break
            self.page.wait_for_timeout(400)
        self._wait_until_ready()

    def _search_box_visible(self) -> bool:
        assert self.page is not None
        for selector in SEARCH_SELECTORS:
            try:
                loc = self.page.locator(selector).first
                if loc.is_visible(timeout=500):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _wait_until_ready(self) -> None:
        """Đợi user login: Enter nếu có TTY, hoặc poll UI Inbox."""
        assert self.page is not None

        if self._search_box_visible():
            print("Inbox đã sẵn sàng (đã login).\n")
            return

        deadline = time.time() + self.login_timeout_sec

        if not self.wait_ui and sys.stdin.isatty():
            print("Khi đã thấy Hộp thư (Inbox), quay lại đây và nhấn Enter để tiếp tục.\n")
            try:
                input("Nhấn Enter sau khi đã vào Inbox... ")
                return
            except EOFError:
                print("Không đọc được stdin — chuyển sang đợi UI Inbox...")

        print(
            f"Đang đợi Inbox sẵn sàng (tối đa {int(self.login_timeout_sec)}s). "
            "Hãy login trên cửa sổ Chromium...\n"
        )
        while time.time() < deadline:
            # User có thể login xong rồi redirect — thử về inbox
            url = (self.page.url or "").lower()
            if "login" in url or "checkpoint" in url:
                pass
            elif "business.facebook.com" in url and "inbox" not in url:
                try:
                    self.page.goto(self.inbox_url, wait_until="domcontentloaded", timeout=15000)
                except Exception:  # noqa: BLE001
                    pass

            if self._search_box_visible():
                print("Đã phát hiện Inbox — bắt đầu xử lý.\n")
                return

            remaining = int(deadline - time.time())
            print(f"  ... vẫn đợi login/Inbox ({remaining}s còn lại)", flush=True)
            self.page.wait_for_timeout(1000)

        raise TimeoutError(
            f"Hết thời gian đợi {int(self.login_timeout_sec)}s — "
            "chưa thấy ô search Inbox. Hãy login rồi chạy lại."
        )

    def close(self) -> None:
        try:
            if self._cdp_browser is not None:
                try:
                    self._cdp_browser.close()
                except Exception:  # noqa: BLE001
                    pass
            elif self.context:
                self.context.close()
        finally:
            if self._pw:
                self._pw.stop()
            proc = self._chrome_proc
            self._chrome_proc = None
            self._cdp_browser = None
            if proc is not None and proc.poll() is None:
                proc.terminate()
            self.context = None
            self.page = None
            self.ui_page = None
            self.via_ready = False
            self.single_window = False
            self._pw = None

    def update_lead_stage(self, ten: str, giai_doan: str) -> UpdateResult:
        if not self.via_ready:
            return UpdateResult("error", "Chưa đăng nhập. Hãy mở tool và login trên cửa sổ trình duyệt.")
        try:
            self._open_fresh_inbox_tab()
        except Exception as exc:  # noqa: BLE001
            return UpdateResult("error", str(exc))

        try:
            self._open_messenger_tab()
            self._search_customer(ten)
            conversation = self._wait_for_conversation(ten)
            if conversation is None:
                path = self._save_screenshot(ten, prefix="not_found")
                return UpdateResult(
                    "not_found",
                    f"Không tìm thấy hội thoại trùng tên '{ten}'. Screenshot: {path}",
                )

            self._open_conversation(conversation, ten)

            before = self._read_dropdown_stage()
            self._save_screenshot(ten, prefix="before")
            self._set_stage(giai_doan)
            after = self._confirm_stage(giai_doan)
            self._save_screenshot(ten, prefix="after")

            if self._normalize_name(after or "") != self._normalize_name(giai_doan):
                shown = after or "không đọc được chữ trên ô"
                raise PlaywrightTimeoutError(
                    f"Soát lại ô giai đoạn vẫn là '{shown}' "
                    f"(trước: '{before or '?'}'), chưa phải '{giai_doan}'."
                )

            return UpdateResult(
                "success",
                f"Đã set giai đoạn '{giai_doan}' (trước: '{before or '?'}').",
            )
        except PlaywrightTimeoutError as exc:
            path = self._save_screenshot(ten)
            return UpdateResult(
                "error",
                f"Timeout / giao diện không khớp: {exc}. Screenshot: {path}",
            )
        except Exception as exc:  # noqa: BLE001 — ghi log từng khách, không dừng batch
            path = self._save_screenshot(ten)
            return UpdateResult(
                "error",
                f"{type(exc).__name__}: {exc}. Screenshot: {path}",
            )

    def check_lead_stage(self, ten: str) -> UpdateResult:
        """Mở hội thoại và chỉ đọc giai đoạn, không đổi."""
        if not self.via_ready:
            return UpdateResult("error", "Chưa đăng nhập. Hãy mở tool và login trên cửa sổ trình duyệt.")
        try:
            self._open_fresh_inbox_tab()
        except Exception as exc:  # noqa: BLE001
            return UpdateResult("error", str(exc))
        try:
            self._open_messenger_tab()
            self._search_customer(ten)
            conversation = self._wait_for_conversation(ten)
            if conversation is None:
                path = self._save_screenshot(ten, prefix="not_found")
                return UpdateResult(
                    "not_found",
                    f"Không tìm thấy hội thoại trùng tên '{ten}'. Screenshot: {path}",
                )
            self._open_conversation(conversation, ten)
            stage = self._read_dropdown_stage()
            path = self._save_screenshot(ten, prefix="check")
            if not stage:
                return UpdateResult(
                    "error",
                    f"Đã mở hội thoại nhưng không đọc được dropdown. Screenshot: {path}",
                )
            return UpdateResult("success", f"Đang là '{stage}'. Screenshot: {path}")
        except PlaywrightTimeoutError as exc:
            path = self._save_screenshot(ten, prefix="check")
            return UpdateResult(
                "error",
                f"Timeout / giao diện không khớp: {exc}. Screenshot: {path}",
            )
        except Exception as exc:  # noqa: BLE001
            path = self._save_screenshot(ten, prefix="check")
            return UpdateResult(
                "error",
                f"{type(exc).__name__}: {exc}. Screenshot: {path}",
            )

    def _save_screenshot(self, ten: str, prefix: str = "error") -> str:
        safe = re.sub(r"[^\w\-]+", "_", ten, flags=re.UNICODE)[:40] or "unknown"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SCREENSHOTS_DIR / f"{prefix}_{safe}_{stamp}.png"
        try:
            if self.page:
                self.page.screenshot(path=str(path), full_page=True)
            return str(path)
        except Exception:  # noqa: BLE001
            return "(không chụp được screenshot)"

    def _find_first_visible(self, selectors: tuple[str, ...]) -> Locator:
        assert self.page is not None
        last_error: Optional[Exception] = None
        for selector in selectors:
            locator = self.page.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=SHORT_TIMEOUT_MS)
                return locator
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
        raise PlaywrightTimeoutError(
            f"Không tìm thấy phần tử với các selector: {selectors}. "
            f"Lỗi cuối: {last_error}"
        )

    def _open_messenger_tab(self) -> None:
        """Tab Messenger không có banner Kết nối Instagram che danh sách hội thoại."""
        assert self.page is not None
        tab = self.page.get_by_role("tab", name=re.compile(r"^Messenger$"))
        if tab.count() == 0:
            tab = self.page.get_by_role("button", name=re.compile(r"^Messenger$"))
        if tab.count() == 0:
            tab = self.page.get_by_text("Messenger", exact=True)
        target = None
        for i in range(min(tab.count(), 6)):
            el = tab.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["y"] > 220:
                    continue
                target = el
                break
            except Exception:  # noqa: BLE001
                continue
        if target is None:
            print("  Không thấy tab Messenger — giữ nguyên tab hiện tại.", flush=True)
            return
        selected = (target.get_attribute("aria-selected") or "").lower() == "true"
        if selected:
            print("  Đang ở tab Messenger.", flush=True)
            return
        print("  Chuyển sang tab Messenger.", flush=True)
        target.click()
        self.page.wait_for_timeout(1500)

    def _search_customer(self, ten: str) -> None:
        assert self.page is not None
        search = self._find_first_visible(SEARCH_SELECTORS)
        search.click()
        # Ctrl+A rồi gõ hoặc dán. fill() dễ mất tên Thái/Unicode.
        search.press("Control+a")
        search.press("Backspace")
        if self.fast:
            print("  Dán tên vào ô tìm kiếm.", flush=True)
            self.page.keyboard.insert_text(ten)
        else:
            search.type(ten, delay=TYPE_DELAY_MS)
        search.press("Enter")
        # Chờ cố định trước — list Meta thường “lóa” rồi mới hiện kết quả
        self.page.wait_for_timeout(WAIT_AFTER_SEARCH_MS)

    def _wait_for_conversation(self, ten: str) -> Optional[Locator]:
        """Đợi hội thoại nằm dưới mục Messenger và giữ nguyên vài giây rồi mới click."""
        assert self.page is not None
        deadline = time.time() + (WAIT_SEARCH_RESULT_MAX_MS / 1000.0)
        stable_for = WAIT_CONV_STABLE_MS / 1000.0
        print(
            "  Đợi mục 'Cuộc trò chuyện trên Messenger' "
            f"(bỏ qua 'Mọi người' và 'Không tìm thấy kết quả', ổn định {stable_for:.1f}s)..."
        )
        stable_since: Optional[float] = None
        people_since: Optional[float] = None
        announced_empty = False
        announced_people = False
        while time.time() < deadline:
            found = self._find_conversation(ten)
            now = time.time()
            if found is not None:
                people_since = None
                if stable_since is None:
                    stable_since = now
                    print(
                        f"  Thấy hội thoại '{ten}' dưới Cuộc trò chuyện. "
                        "Đợi list đứng yên rồi mới click."
                    )
                elif now - stable_since >= stable_for:
                    print(
                        f"  Hội thoại ổn định {now - stable_since:.1f}s — tiến hành click."
                    )
                    return found
            else:
                if stable_since is not None:
                    print("  List còn đổi — đợi lại hội thoại...")
                stable_since = None
                if not announced_empty and self._empty_search_visible():
                    print("  Đang 'Không tìm thấy kết quả' — đợi hội thoại load.")
                    announced_empty = True
                people = self._find_people_result(ten)
                if people is None:
                    people_since = None
                else:
                    if people_since is None:
                        people_since = now
                        if not announced_people:
                            print(
                                f"  Thấy chữ tên '{ten}' dưới Mọi người. "
                                "Đợi thêm hội thoại; nếu không có sẽ click tên này."
                            )
                            announced_people = True
                    elif now - people_since >= 1.5:
                        print(
                            "  Không thấy mục Cuộc trò chuyện. "
                            "Click chữ tên đang hiện dưới Mọi người."
                        )
                        return people
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        return self._find_people_result(ten) or self._find_conversation(ten)

    def _empty_search_visible(self) -> bool:
        assert self.page is not None
        empty = self.page.get_by_text("Không tìm thấy kết quả", exact=False)
        try:
            return empty.count() > 0 and empty.first.is_visible()
        except Exception:  # noqa: BLE001
            return False

    def _normalize_name(self, value: str) -> str:
        text = unicodedata.normalize("NFC", value)
        text = text.replace("\u00a0", " ").replace("\u200b", "")
        return re.sub(r"\s+", " ", text).strip().casefold()

    def _name_matches(self, haystack: str, target: str) -> bool:
        norm = self._normalize_name(haystack)
        if not target or not norm:
            return False
        if norm == target or target in norm:
            return True
        # Khớp từng dòng
        for line in norm.splitlines():
            line = line.strip()
            if line == target or target in line or line in target:
                return True
        return False

    def _search_in_thread_box(self, ten: str) -> None:
        """Ô search riêng của hội thoại. Ô trên cùng chỉ ra 'Mọi người'."""
        assert self.page is not None
        box = self.page.get_by_placeholder(
            re.compile(r"Tìm kiếm trong cuộc trò chuyện|Search in conversations", re.I)
        )
        if box.count() == 0:
            box = self.page.get_by_role(
                "searchbox",
                name=re.compile(r"cuộc trò chuyện|conversations", re.I),
            )
        try:
            if box.count() == 0 or not box.first.is_visible():
                return
            current = box.first.input_value(timeout=1000)
        except Exception:  # noqa: BLE001
            return
        if self._normalize_name(current) == self._normalize_name(ten):
            return
        print("  Gõ tên vào ô 'Tìm kiếm trong cuộc trò chuyện'...", flush=True)
        box.first.click()
        box.first.fill("")
        box.first.type(ten, delay=TYPE_DELAY_MS)
        self.page.wait_for_timeout(WAIT_AFTER_SEARCH_MS)

    def _collapse_instagram_promo(self) -> None:
        """Banner 'Kết nối với Instagram' đang mở sẽ che mục hội thoại bên dưới."""
        assert self.page is not None
        later = self.page.get_by_role("button", name=re.compile(r"^Lúc khác$"))
        try:
            expanded = later.count() > 0 and later.first.is_visible()
        except Exception:  # noqa: BLE001
            expanded = False
        if not expanded:
            return
        try:
            print("  Thu gọn banner Kết nối với Instagram để lộ danh sách hội thoại.", flush=True)
            clicked = self.page.evaluate(
                """() => {
                  const nodes = [...document.querySelectorAll('div, span, h2, h3')];
                  const title = nodes.find((n) => (n.innerText || '').trim() === 'Kết nối với Instagram');
                  if (!title) return 'no-title';
                  let el = title;
                  for (let i = 0; i < 8 && el; i += 1) {
                    const role = el.getAttribute && el.getAttribute('role');
                    if (role === 'button' || el.getAttribute('aria-expanded') != null) {
                      el.click();
                      return 'clicked-' + (role || el.tagName);
                    }
                    el = el.parentElement;
                  }
                  title.click();
                  return 'clicked-title';
                }"""
            )
            print(f"  Banner click: {clicked}", flush=True)
            self.page.wait_for_timeout(800)
        except Exception as exc:  # noqa: BLE001
            print(f"  Không thu gọn được banner Instagram: {exc}", flush=True)

    def _scroll_search_results(self) -> None:
        """Cuộn cột kết quả để mục hội thoại (dưới Mọi người) kịp render."""
        assert self.page is not None
        try:
            self.page.evaluate(
                """() => {
                  const nodes = [...document.querySelectorAll('div, span, h2, h3')];
                  const label = nodes.find((n) => {
                    const own = [...n.childNodes]
                      .filter((c) => c.nodeType === Node.TEXT_NODE)
                      .map((c) => c.textContent.trim())
                      .join('');
                    const t = (own || n.innerText || '').trim();
                    return t === 'Mọi người' || t === 'People';
                  });
                  if (!label) return;
                  label.scrollIntoView({block: 'start', inline: 'nearest'});
                  let node = label.parentElement;
                  for (let i = 0; i < 12 && node; i += 1) {
                    const style = getComputedStyle(node);
                    const canScroll = /(auto|scroll)/.test(style.overflowY)
                      && node.scrollHeight > node.clientHeight + 40;
                    if (canScroll) {
                      node.scrollTop = Math.min(node.scrollTop + 420, node.scrollHeight);
                      return;
                    }
                    node = node.parentElement;
                  }
                }"""
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            # Wheel ngay trên cột trái — list Meta thường không scroll bằng scrollTop
            self.page.mouse.move(280, 640)
            self.page.mouse.wheel(0, 700)
        except Exception:  # noqa: BLE001
            pass

    def _left_column_heading_y(self, pattern: re.Pattern[str]) -> Optional[float]:
        """Y của tiêu đề cột trái (Mọi người / Cuộc trò chuyện / Bài viết)."""
        assert self.page is not None
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        left_max_x = viewport_w * 0.42
        loc = self.page.get_by_text(pattern)
        best: Optional[float] = None
        for i in range(min(loc.count(), 8)):
            el = loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                raw = (el.inner_text(timeout=500) or "").strip()
                norm = self._normalize_name(raw)
                # Dòng gợi ý "Tìm kiếm trong cuộc trò chuyện..." không phải tiêu đề mục
                if "tìm kiếm" in norm or "search in" in norm or "search within" in norm:
                    continue
                if len(raw) > 80:
                    continue
                if not pattern.search(norm):
                    continue
                box = el.bounding_box()
                if not box or box["x"] > left_max_x or box["width"] < 40:
                    continue
                y = box["y"]
                if best is None or y < best:
                    best = y
            except Exception:  # noqa: BLE001
                continue
        return best

    def _find_conversation(self, ten: str) -> Optional[Locator]:
        """Chỉ lấy hội thoại dưới 'Cuộc trò chuyện trên Messenger', bỏ 'Mọi người'."""
        assert self.page is not None
        target = self._normalize_name(ten)
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        left_max_x = viewport_w * 0.42

        # Không dùng "Tìm kiếm trong cuộc trò chuyện trên Messenger" (dòng gợi ý
        # hiện cùng lúc với mục Mọi người, trước khi list hội thoại load).
        section_top = self._left_column_heading_y(
            re.compile(
                r"cuộc trò chuyện trên messenger|conversations on messenger",
                re.I,
            )
        )
        if section_top is None:
            return None

        # Không lấy bình luận Facebook nằm dưới mục bài viết
        comments_top = self._left_column_heading_y(
            re.compile(r"bài viết|comments on facebook|facebook comments", re.I)
        )

        candidates = self.page.locator(
            '[role="row"], [role="listitem"], [role="option"], div[role="button"]'
        )
        exact_rows: list[tuple[float, Locator]] = []

        count = min(candidates.count(), 100)
        for i in range(count):
            item = candidates.nth(i)
            try:
                if not item.is_visible():
                    continue
                box = item.bounding_box()
                if not box or box["x"] > left_max_x:
                    continue
                if box["y"] <= section_top + 8:
                    continue
                if comments_top is not None and box["y"] >= comments_top - 4:
                    continue
                if box["height"] < 36 or box["width"] < 120:
                    continue
                text = item.inner_text(timeout=1000)
            except Exception:  # noqa: BLE001
                continue

            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue
            if self._normalize_name(lines[0]) != target:
                continue
            exact_rows.append((box["y"], item))

        if exact_rows:
            exact_rows.sort(key=lambda pair: pair[0])
            return self._expand_click_target(exact_rows[0][1])

        hits = self.page.get_by_text(ten, exact=True)
        scored: list[tuple[float, Locator]] = []
        for i in range(min(hits.count(), 20)):
            el = hits.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["x"] > left_max_x:
                    continue
                if box["y"] <= section_top + 8:
                    continue
                if comments_top is not None and box["y"] >= comments_top - 4:
                    continue
                scored.append((box["y"], el))
            except Exception:  # noqa: BLE001
                continue
        if not scored:
            return None
        scored.sort(key=lambda pair: pair[0])
        return self._expand_click_target(scored[0][1])

    def _find_people_result(self, ten: str) -> Optional[Locator]:
        """Dòng tên dưới mục 'Mọi người' trên tab Messenger."""
        assert self.page is not None
        target = self._normalize_name(ten)
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        left_max_x = viewport_w * 0.42
        people_top = self._left_column_heading_y(re.compile(r"^(?:mọi người|people)$", re.I))
        if people_top is None:
            return None
        conv_top = self._left_column_heading_y(
            re.compile(r"cuộc trò chuyện trên messenger|conversations on messenger", re.I)
        )

        hits = self.page.get_by_text(ten, exact=True)
        scored: list[tuple[float, Locator]] = []
        for i in range(min(hits.count(), 15)):
            el = hits.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["x"] > left_max_x:
                    continue
                if box["y"] <= people_top + 4:
                    continue
                if conv_top is not None and box["y"] >= conv_top - 4:
                    continue
                text = self._normalize_name(el.inner_text(timeout=500) or "")
                if text != target:
                    continue
                scored.append((box["y"], el))
            except Exception:  # noqa: BLE001
                continue
        if not scored:
            return None
        scored.sort(key=lambda pair: pair[0])
        return self._expand_click_target(scored[0][1])

    def _expand_click_target(self, el: Locator) -> Locator:
        """Leo lên hàng hội thoại đủ lớn để click (tránh chỉ click span tên nhỏ)."""
        try:
            box = el.bounding_box()
            if box and box["height"] >= 48 and box["width"] >= 160:
                return el
        except Exception:  # noqa: BLE001
            pass

        for xpath in (
            'xpath=ancestor::*[@role="row"][1]',
            'xpath=ancestor::*[@role="listitem"][1]',
            'xpath=ancestor::*[@role="button"][1]',
            "xpath=ancestor::div[.//img][1]",
        ):
            parent = el.locator(xpath)
            try:
                if parent.count() == 0:
                    continue
                p = parent.first
                if not p.is_visible():
                    continue
                pb = p.bounding_box()
                if pb and pb["height"] >= 40 and pb["width"] >= 120:
                    return p
            except Exception:  # noqa: BLE001
                continue
        return el

    def _left_name_box(self, ten: str) -> Optional[dict]:
        """Hộp đúng chữ tên ở cột trái: ưu tiên hội thoại, không có thì lấy Mọi người."""
        assert self.page is not None
        target = self._normalize_name(ten)
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        left_max_x = viewport_w * 0.42
        conv_top = self._left_column_heading_y(
            re.compile(
                r"cuộc trò chuyện trên messenger|conversations on messenger",
                re.I,
            )
        )
        people_top = self._left_column_heading_y(
            re.compile(r"^(?:mọi người|people)$", re.I)
        )
        comments_top = self._left_column_heading_y(
            re.compile(r"bài viết|comments on facebook|facebook comments", re.I)
        )

        hits = self.page.get_by_text(ten, exact=True)
        best: Optional[tuple[int, float, float, dict]] = None
        for i in range(min(hits.count(), 20)):
            el = hits.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["width"] < 8 or box["height"] < 8:
                    continue
                if box["x"] > left_max_x or box["y"] < 80:
                    continue
                if comments_top is not None and box["y"] >= comments_top - 4:
                    continue
                text = self._normalize_name(el.inner_text(timeout=500) or "")
                if text != target:
                    continue
                y = box["y"]
                if conv_top is not None and y > conv_top + 8:
                    priority = 0
                elif (
                    people_top is not None
                    and y > people_top + 4
                    and (conv_top is None or y < conv_top - 4)
                ):
                    priority = 1
                else:
                    continue
                # Ưu tiên hội thoại, rồi đúng span tên (hộp thấp).
                rank = (priority, box["height"], y)
                if best is None or rank < (best[0], best[1], best[2]):
                    best = (priority, box["height"], y, box)
            except Exception:  # noqa: BLE001
                continue
        return None if best is None else best[3]

    def _click_left_name(self, ten: str, nth: int) -> None:
        """Tìm lại chữ tên ở cột trái, đưa chuột vào giữa chữ rồi click một lần."""
        assert self.page is not None
        box = None
        deadline = time.time() + 8
        while time.time() < deadline and box is None:
            box = self._left_name_box(ten)
            if box is None:
                self.page.wait_for_timeout(300)
        if box is None:
            raise PlaywrightTimeoutError(
                f"Không thấy chữ tên '{ten}' ở cột trái để click lần {nth}."
            )
        x = box["x"] + box["width"] / 2
        y = box["y"] + box["height"] / 2
        print(
            f"  Click lần {nth} vào giữa chữ tên '{ten}' tại ({int(x)}, {int(y)}).",
            flush=True,
        )
        self.page.mouse.move(x, y)
        self.page.wait_for_timeout(200)
        self.page.mouse.click(x, y)

    def _open_conversation(self, conversation: Locator, ten: str) -> None:
        """Click chữ tên, đợi 1,5s, tìm lại chữ tên rồi click lần nữa."""
        assert self.page is not None
        try:
            conversation.scroll_into_view_if_needed()
        except Exception:  # noqa: BLE001
            pass
        self._click_left_name(ten, 1)
        if self.fast:
            print("  Tìm lại chữ tên để click lần 2 ngay.", flush=True)
        else:
            print("  Đợi 1.5s, rồi tìm lại đúng chữ tên để click lần 2.", flush=True)
            self.page.wait_for_timeout(1_500)
        self._click_left_name(ten, 2)
        self.page.wait_for_timeout(WAIT_AFTER_CONV_CLICK_MS)
        self._wait_thread_header(ten)
        self._wait_lead_panel()

    def _thread_header_matches(self, ten: str) -> bool:
        """Tên khách hiện ở header cuộc hội thoại (giữa), không phải ô search."""
        assert self.page is not None
        target = self._normalize_name(ten)
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        hits = self.page.get_by_text(ten, exact=True)
        for i in range(min(hits.count(), 12)):
            el = hits.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box:
                    continue
                if box["y"] > 220:
                    continue
                if not (viewport_w * 0.28 < box["x"] < viewport_w * 0.72):
                    continue
                if self._normalize_name(el.inner_text(timeout=500) or "") == target:
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _wait_thread_header(self, ten: str) -> None:
        """Đợi hội thoại vừa click thực sự mở, tránh panel của khách trước."""
        assert self.page is not None
        deadline = time.time() + (WAIT_PANEL_READY_MS / 1000.0)
        print(f"  Đợi hội thoại '{ten}' mở xong...")
        while time.time() < deadline:
            if self._thread_header_matches(ten):
                print("  Header hội thoại đã khớp tên.")
                return
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        raise PlaywrightTimeoutError(
            f"Đã click 2 lần nhưng tên '{ten}' chưa hiện trên khung chat chính. "
            "Không đổi giai đoạn của hội thoại đang mở."
        )

    def _scroll_right_panel(self) -> None:
        """Cuộn cột chi tiết bên phải để lộ giai đoạn lead (thường nằm dưới fold)."""
        assert self.page is not None
        try:
            self.page.evaluate(
                """() => {
                  const panes = [...document.querySelectorAll('div')].filter((el) => {
                    const r = el.getBoundingClientRect();
                    return r.x > window.innerWidth * 0.62
                      && r.height > 180
                      && el.scrollHeight > el.clientHeight + 40;
                  });
                  panes.sort((a, b) => b.scrollHeight - a.scrollHeight);
                  if (panes[0]) {
                    panes[0].scrollTop = Math.min(
                      panes[0].scrollTop + 320,
                      panes[0].scrollHeight
                    );
                  }
                }"""
            )
        except Exception:  # noqa: BLE001
            pass
        for label in (
            "Giai đoạn khách hàng tiềm năng",
            "Đánh dấu là khách hàng tiềm năng",
        ):
            loc = self.page.get_by_text(label, exact=False)
            if loc.count() == 0:
                continue
            try:
                loc.first.scroll_into_view_if_needed(timeout=1000)
                return
            except Exception:  # noqa: BLE001
                continue

    def _panel_state(self) -> str:
        """dropdown | mark | loading — radio chỉ có sau khi dropdown đã hiện."""
        if self._read_dropdown_stage() is not None:
            return "dropdown"
        assert self.page is not None
        mark = self.page.get_by_role(
            "button",
            name=re.compile(r"Đánh dấu là khách hàng tiềm năng|Mark as lead", re.I),
        )
        try:
            if mark.count() > 0 and mark.first.is_visible():
                return "mark"
        except Exception:  # noqa: BLE001
            pass
        return "loading"

    def _wait_lead_panel(self) -> str:
        """Cuộn và đợi đến khi hiểu panel đang ở nút đánh dấu hay dropdown."""
        assert self.page is not None
        deadline = time.time() + (WAIT_PANEL_READY_MS / 1000.0)
        while time.time() < deadline:
            state = self._panel_state()
            if state == "dropdown":
                current = self._read_dropdown_stage()
                print(f"  Panel giai đoạn đã hiện dropdown '{current}'.")
                return state
            if state == "mark":
                print(
                    "  Chưa có radio. Panel đang là nút "
                    "'Đánh dấu là khách hàng tiềm năng'."
                )
                return state
            print("  Panel phải chưa có giai đoạn — cuộn xuống...")
            self._scroll_right_panel()
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        raise PlaywrightTimeoutError(
            "Panel phải chưa hiện giai đoạn khách hàng tiềm năng."
        )

    def _lead_controls_ready(self) -> bool:
        """True nếu panel phải có dropdown stage hoặc nút đánh dấu lead."""
        assert self.page is not None
        try:
            if self._read_dropdown_stage() is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        mark = self.page.get_by_role(
            "button", name=re.compile(r"Đánh dấu là khách hàng tiềm năng|Mark as lead", re.I)
        )
        try:
            return mark.count() > 0 and mark.first.is_visible()
        except Exception:  # noqa: BLE001
            return False

    def _ensure_lead_dropdown(self) -> None:
        """Chỉ chọn stage khi panel đã hiện dropdown. Nếu mới chỉ có nút đánh dấu thì bấm trước."""
        assert self.page is not None
        state = self._wait_lead_panel()
        if state == "dropdown":
            return

        mark = self.page.get_by_role(
            "button",
            name=re.compile(r"Đánh dấu là khách hàng tiềm năng|Mark as lead", re.I),
        )
        if mark.count() == 0 or not mark.first.is_visible():
            raise PlaywrightTimeoutError(
                "Không thấy dropdown giai đoạn cũng không thấy nút đánh dấu lead."
            )

        print("  Bấm 'Đánh dấu là khách hàng tiềm năng', đợi dropdown hiện...")
        mark.first.click()
        self.page.wait_for_timeout(WAIT_AFTER_MARK_LEAD_MS)
        state = self._wait_lead_panel()
        if state != "dropdown":
            raise PlaywrightTimeoutError(
                "Đã đánh dấu lead nhưng radio/dropdown giai đoạn vẫn chưa hiện."
            )

    def _sharing_popup_visible(self) -> bool:
        """
        Popup chọn stage đang mở khi thấy option kèm mô tả
        (vd. 'Đủ tiêu chuẩn' + câu mô tả), không chỉ tiêu đề 'Chia sẻ dữ liệu'
        vì tiêu đề có thể xuất hiện ở chỗ khác trên trang.
        """
        assert self.page is not None
        # Radio/option list: có từ 2 stage trở lên cùng lúc ở panel phải
        visible_stages = 0
        for stage in ("Tiếp nhận", "Đủ tiêu chuẩn", "Đã chuyển đổi", "Inbound", "Qualified"):
            loc = self.page.get_by_text(stage, exact=True)
            for i in range(min(loc.count(), 6)):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    box = el.bounding_box()
                    if not box or box["width"] < 40:
                        continue
                    # Trong popup, mỗi option thường có chiều cao dòng title
                    visible_stages += 1
                    break
                except Exception:  # noqa: BLE001
                    continue
        if visible_stages >= 2:
            return True

        # Mô tả đặc trưng của option Đủ tiêu chuẩn
        desc = self.page.get_by_text(
            re.compile(r"thực sự quan tâm đến sản phẩm|genuinely interested", re.I)
        )
        try:
            return desc.count() > 0 and desc.first.is_visible()
        except Exception:  # noqa: BLE001
            return False

    def _match_known_stage(self, text: str) -> Optional[str]:
        """Chỉ nhận khi cả cụm text (1 dòng) đúng bằng một stage đã biết."""
        line = self._normalize_name(text.splitlines()[0] if text else "")
        if not line:
            return None
        for stage in KNOWN_STAGES:
            if line == self._normalize_name(stage):
                return stage
        return None

    def _stage_dropdown_trigger(self) -> Locator:
        """
        Ô dropdown giai đoạn (giá trị hiện tại, ví dụ 'Tiếp nhận').
        Không lấy text trong list option khi popup đang mở.
        """
        assert self.page is not None
        if self._sharing_popup_visible():
            raise PlaywrightTimeoutError(
                "Popup chọn giai đoạn đang mở — đóng trước khi đọc dropdown."
            )

        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        right_min_x = viewport_w * 0.55

        heading = self.page.get_by_text("Giai đoạn khách hàng tiềm năng", exact=False)
        if heading.count() == 0:
            heading = self.page.get_by_text(re.compile(r"Lead stage", re.I))
        if heading.count() > 0:
            try:
                heading.first.scroll_into_view_if_needed()
                self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
            except Exception:  # noqa: BLE001
                pass

        def _ok_trigger(el: Locator) -> bool:
            try:
                if not el.is_visible():
                    return False
                box = el.bounding_box()
                if not box or box["x"] < right_min_x:
                    return False
                raw = (el.inner_text(timeout=800) or "").strip()
                if len(raw) > 40:
                    return False
                return self._match_known_stage(raw) is not None
            except Exception:  # noqa: BLE001
                return False

        # 1) Trong khối gần label
        if heading.count() > 0:
            try:
                root = heading.first.locator(
                    "xpath=ancestor::*[self::div or self::section][6]"
                )
                locals_ = root.locator(
                    '[role="combobox"], [role="button"], [aria-haspopup], '
                    "div[tabindex], span[tabindex]"
                )
                for i in range(min(locals_.count(), 30)):
                    el = locals_.nth(i)
                    if _ok_trigger(el):
                        return el
                # Text stage ngay dưới label
                for stage in KNOWN_STAGES:
                    t = root.get_by_text(stage, exact=True)
                    for j in range(min(t.count(), 5)):
                        el = t.nth(j)
                        if not _ok_trigger(el):
                            continue
                        # Leo lên control bọc ngoài nếu có
                        wrap = el.locator(
                            'xpath=ancestor::*[@role="button" or @role="combobox" or @aria-haspopup][1]'
                        )
                        if wrap.count() > 0 and _ok_trigger(wrap.first):
                            return wrap.first
                        return el
            except Exception:  # noqa: BLE001
                pass

        # 2) Toàn trang — panel phải
        for stage in KNOWN_STAGES:
            for role in ("combobox", "button"):
                probe = self.page.get_by_role(
                    role, name=re.compile(f"^{re.escape(stage)}$")
                )
                for i in range(min(probe.count(), 8)):
                    el = probe.nth(i)
                    if _ok_trigger(el):
                        return el
            probe = self.page.locator(
                f'[aria-haspopup]:has-text("{stage}")'
            )
            for i in range(min(probe.count(), 8)):
                el = probe.nth(i)
                if _ok_trigger(el):
                    return el

        raise PlaywrightTimeoutError(
            "Không tìm thấy ô dropdown giai đoạn khách hàng tiềm năng."
        )

    def _read_dropdown_stage(self) -> Optional[str]:
        """Đọc đúng giá trị trên ô dropdown (popup phải đang đóng)."""
        assert self.page is not None
        # Nếu popup còn mở, đợi đóng
        for _ in range(15):
            if not self._sharing_popup_visible():
                break
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        if self._sharing_popup_visible():
            # Esc để đóng rồi đọc
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(WAIT_AFTER_DROPDOWN_OPEN_MS)

        try:
            trigger = self._stage_dropdown_trigger()
            raw = (trigger.inner_text(timeout=1500) or "").strip()
            matched = self._match_known_stage(raw)
            if matched:
                return matched
        except Exception:  # noqa: BLE001
            pass
        return self._read_stage_near_heading()

    def _read_stage_near_heading(self) -> Optional[str]:
        """Đọc chữ giai đoạn ngay dưới nhãn, khi popup đã đóng."""
        assert self.page is not None
        if self._sharing_popup_visible():
            return None
        heading = self.page.get_by_text("Giai đoạn khách hàng tiềm năng", exact=False)
        if heading.count() == 0:
            heading = self.page.get_by_text(re.compile(r"Lead stage", re.I))
        if heading.count() == 0:
            return None
        try:
            label_box = heading.first.bounding_box()
        except Exception:  # noqa: BLE001
            return None
        if not label_box:
            return None
        viewport_w = self.page.viewport_size["width"] if self.page.viewport_size else 1600
        right_min_x = viewport_w * 0.55
        best: Optional[str] = None
        best_dy = 10**9
        for stage in KNOWN_STAGES:
            loc = self.page.get_by_text(stage, exact=True)
            for index in range(min(loc.count(), 6)):
                el = loc.nth(index)
                try:
                    if not el.is_visible():
                        continue
                    box = el.bounding_box()
                except Exception:  # noqa: BLE001
                    continue
                if not box or box["x"] < right_min_x:
                    continue
                dy = box["y"] - label_box["y"]
                if 0 <= dy <= 140 and dy < best_dy:
                    best = stage
                    best_dy = dy
        return best

    def _confirm_stage(self, giai_doan: str) -> Optional[str]:
        """Đọc ô một lần. Chưa khớp thì đóng popup, đợi, đọc lại rồi mới kết luận."""
        assert self.page is not None
        target = self._normalize_name(giai_doan)
        first = self._read_dropdown_stage()
        print(f"  Soát ô giai đoạn: {first or '?'}", flush=True)
        if first and self._normalize_name(first) == target:
            return first
        print("  Chưa chốt. Đóng popup và đọc lại ô giai đoạn.", flush=True)
        self.page.wait_for_timeout(WAIT_AFTER_STAGE_CLICK_MS)
        second = self._read_dropdown_stage()
        print(f"  Soát lại ô giai đoạn: {second or '?'}", flush=True)
        return second

    def _open_stage_dropdown(self) -> None:
        assert self.page is not None
        if self._sharing_popup_visible():
            return
        trigger = self._stage_dropdown_trigger()
        trigger.click()
        # Đợi list option thật (mô tả / nhiều stage), không chỉ tiêu đề
        for _ in range(25):
            if self._sharing_popup_visible():
                break
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        else:
            raise PlaywrightTimeoutError("Dropdown đã click nhưng list giai đoạn chưa mở.")
        self.page.wait_for_timeout(WAIT_AFTER_DROPDOWN_OPEN_MS)

    def _reveal_stage_option(self, giai_doan: str) -> None:
        """Cuộn list giai đoạn để lộ mục nằm dưới, ví dụ Không đủ tiêu chuẩn."""
        assert self.page is not None
        for _ in range(8):
            titles = self.page.get_by_text(giai_doan, exact=True)
            for i in range(min(titles.count(), 12)):
                el = titles.nth(i)
                try:
                    el.scroll_into_view_if_needed(timeout=1_500)
                    if el.is_visible():
                        return
                except Exception:  # noqa: BLE001
                    continue
            self.page.mouse.wheel(0, 280)
            self.page.wait_for_timeout(200)

    def _click_stage_option(self, giai_doan: str) -> None:
        """Click option giai đoạn trong list sau khi mở dropdown."""
        assert self.page is not None

        # Đợi list option (ít nhất thấy mô tả hoặc >=2 stage)
        for _ in range(30):
            if self._sharing_popup_visible():
                break
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        else:
            raise PlaywrightTimeoutError("List chọn giai đoạn chưa mở sau khi click dropdown.")

        # Ưu tiên option có mô tả đặc trưng
        if self._normalize_name(giai_doan) == self._normalize_name("Đủ tiêu chuẩn"):
            desc = self.page.get_by_text(
                re.compile(r"thực sự quan tâm đến sản phẩm|genuinely interested", re.I)
            )
            if desc.count() > 0:
                try:
                    row = desc.first.locator(
                        "xpath=ancestor::*[self::div or self::label or self::li][2]"
                    )
                    target = row.first if row.count() else desc.first
                    target.scroll_into_view_if_needed()
                    target.click(timeout=ELEMENT_TIMEOUT_MS)
                    self._wait_popup_closed()
                    return
                except Exception:  # noqa: BLE001
                    pass

        self._reveal_stage_option(giai_doan)
        pattern = re.compile(re.escape(giai_doan), re.I)
        for role in ("radio", "menuitemradio", "option"):
            radios = self.page.get_by_role(role, name=pattern)
            for i in range(min(radios.count(), 8)):
                el = radios.nth(i)
                try:
                    el.scroll_into_view_if_needed(timeout=2_000)
                    if not el.is_visible():
                        continue
                    el.click(timeout=ELEMENT_TIMEOUT_MS)
                    self._wait_popup_closed()
                    return
                except Exception:  # noqa: BLE001
                    continue

        # Click title exact — chọn phần tử có y nhỏ hơn (trong list, không phải dropdown đáy)
        titles = self.page.get_by_text(giai_doan, exact=True)
        scored: list[tuple[float, Locator]] = []
        for i in range(min(titles.count(), 15)):
            el = titles.nth(i)
            try:
                el.scroll_into_view_if_needed(timeout=2_000)
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box["width"] < 40:
                    continue
                scored.append((box["y"], el))
            except Exception:  # noqa: BLE001
                continue
        scored.sort(key=lambda t: t[0])
        for _, el in scored:
            try:
                el.scroll_into_view_if_needed()
                # Click hàng cha nếu có
                row = el.locator(
                    'xpath=ancestor::*[@role="radio" or @role="option" or self::label][1]'
                )
                clickable = row.first if row.count() else el
                clickable.click(timeout=ELEMENT_TIMEOUT_MS)
                self._wait_popup_closed()
                return
            except Exception:  # noqa: BLE001
                continue

        raise PlaywrightTimeoutError(
            f"Không chọn được option '{giai_doan}' trong list giai đoạn."
        )

    def _wait_popup_closed(self) -> None:
        assert self.page is not None
        self.page.wait_for_timeout(WAIT_AFTER_STAGE_CLICK_MS)
        for _ in range(30):
            if not self._sharing_popup_visible():
                self.page.wait_for_timeout(WAIT_AFTER_STAGE_CLICK_MS)
                return
            self.page.wait_for_timeout(WAIT_POPUP_POLL_MS)
        # Không tự đóng bằng Esc — có thể hủy selection; để verify phát hiện lỗi

    def _set_stage(self, giai_doan: str) -> None:
        assert self.page is not None

        self._ensure_lead_dropdown()

        current = self._read_dropdown_stage()
        if current and self._normalize_name(current) == self._normalize_name(giai_doan):
            return

        self._open_stage_dropdown()
        self._click_stage_option(giai_doan)

        for _ in range(20):
            self.page.wait_for_timeout(WAIT_STAGE_VERIFY_MS)
            if self._sharing_popup_visible():
                continue
            now = self._read_dropdown_stage()
            if now and self._normalize_name(now) == self._normalize_name(giai_doan):
                return

        now = self._read_dropdown_stage()
        if now and self._normalize_name(now) != self._normalize_name(giai_doan):
            raise PlaywrightTimeoutError(
                f"Sau khi chọn, dropdown đang là '{now}' chứ không phải '{giai_doan}'."
            )
        if not now:
            print("  Chưa đọc được ô ngay sau khi chọn. Sẽ soát lại trước khi kết luận.", flush=True)
