"""Đăng thước phim lên page Facebook qua màn Tải hàng loạt trên Meta Business Suite."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from config import SCREENSHOTS_DIR
from meta_inbox import MetaInboxAutomation, _is_login_url

VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
BULK_URL = "https://business.facebook.com/latest/bulk_upload_composer?asset_id={asset_id}"
CALENDAR_URL = "https://business.facebook.com/latest/content_calendar?asset_id={asset_id}"
Log = Callable[[str], None]


def collect_videos(folder: Path, shared_caption: str, use_sidecar: bool) -> list[tuple[Path, str]]:
    """Video trong thư mục, mô tả lấy từ file .txt cùng tên nếu có."""
    if not folder.is_dir():
        return []
    files = sorted(
        (path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in VIDEO_EXTS),
        key=lambda path: path.name.casefold(),
    )
    items: list[tuple[Path, str]] = []
    for path in files:
        caption = shared_caption.strip()
        sidecar = path.with_suffix(".txt")
        if use_sidecar and sidecar.is_file():
            try:
                caption = sidecar.read_text(encoding="utf-8-sig").strip()
            except UnicodeError:
                caption = sidecar.read_text(encoding="utf-8", errors="replace").strip()
        items.append((path, caption))
    return items


def browser_alive(bot: MetaInboxAutomation | None) -> bool:
    if bot is None or bot.ui_page is None:
        return False
    try:
        _ = bot.ui_page.url
    except Exception:  # noqa: BLE001
        return False
    return True


def post_reels(
    asset_id: str,
    items: list[tuple[Path, str]],
    *,
    batch_size: int,
    gap_sec: float,
    log: Log,
    stop: threading.Event,
    bot: MetaInboxAutomation | None = None,
) -> MetaInboxAutomation:
    """Mở composer, tải video, điền mô tả, bấm Đăng. Giữ Chrome mở để xem kết quả."""
    if not items:
        raise RuntimeError("Chưa có video. Chọn file mp4, mov hoặc m4v.")
    bot = _ensure_browser(bot, log)
    page = bot.ui_page
    assert page is not None
    size = 1 if batch_size <= 1 else min(batch_size, 50)
    posted = 0
    total = len(items)
    try:
        for start in range(0, total, size):
            if stop.is_set():
                log(f"Đã dừng. Đăng được {posted}/{total} video.")
                break
            chunk = items[start : start + size]
            label = chunk[0][0].name if len(chunk) == 1 else f"{len(chunk)} video"
            log(f"Đăng {posted + 1}–{posted + len(chunk)}/{total}: {label}")
            _open_composer(page, asset_id, log)
            _add_videos(page, [path for path, _caption in chunk], log)
            _fill_captions(page, [caption for _path, caption in chunk], log)
            _wait_ready(page, log, stop)
            if stop.is_set():
                log(f"Đã dừng trước khi bấm Đăng. Xong {posted}/{total} video.")
                break
            _click_publish(page, log)
            _wait_sent(page, log)
            posted += len(chunk)
            log(f"Đã gửi {posted}/{total}.")
            if posted < total and gap_sec > 0 and not stop.is_set():
                log(f"Nghỉ {int(gap_sec)} giây trước bài sau.")
                _sleep(gap_sec, stop)
        if posted == total:
            log(f"Xong {posted} video. Chrome vẫn mở để bạn xem trên Business Suite.")
    except Exception:
        _snap(page, "post_error")
        raise
    return bot


def _ensure_browser(bot: MetaInboxAutomation | None, log: Log) -> MetaInboxAutomation:
    if browser_alive(bot):
        log("Dùng lại cửa sổ Chrome đang mở.")
        return bot  # type: ignore[return-value]
    log("Mở Chrome của tool. Nếu chưa đăng nhập, hãy đăng nhập trên cửa sổ đó.")
    fresh = MetaInboxAutomation()
    try:
        fresh.open_login()
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "processsingleton" in text or "profile is already in use" in text or "singletonlock" in text:
            raise RuntimeError(
                "Chrome của tool đang mở ở chỗ khác. Hãy đóng cửa sổ Chrome đó rồi bấm Đăng lại."
            ) from exc
        raise
    return fresh


def _open_composer(page: Page, asset_id: str, log: Log) -> None:
    log("Mở Tải hàng loạt thước phim lên.")
    page.bring_to_front()
    page.goto(BULK_URL.format(asset_id=asset_id), wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(800)
    if _is_login_url(page.url or ""):
        raise RuntimeError("Chrome đang ở trang đăng nhập. Đăng nhập Facebook trên cửa sổ này, rồi bấm Đăng lại.")
    try:
        page.get_by_role("button", name=re.compile(r"Thêm video")).first.wait_for(state="visible", timeout=20000)
        return
    except PlaywrightTimeout:
        log("Trang tải video chưa hiện. Mở từ lịch nội dung.")
    page.goto(CALENDAR_URL.format(asset_id=asset_id), wait_until="domcontentloaded", timeout=60000)
    if _is_login_url(page.url or ""):
        raise RuntimeError("Chrome đang ở trang đăng nhập. Đăng nhập Facebook trên cửa sổ này, rồi bấm Đăng lại.")
    page.get_by_role("button", name=re.compile(r"Tạo bài viết")).first.click(timeout=20000)
    page.get_by_text(re.compile(r"Tải hàng loạt thước phim")).first.click(timeout=15000)
    page.get_by_role("button", name=re.compile(r"Thêm video")).first.wait_for(state="visible", timeout=25000)


def _add_videos(page: Page, paths: list[Path], log: Log) -> None:
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise RuntimeError("Không thấy file: " + ", ".join(missing[:5]))
    log("Thêm video: " + ", ".join(path.name for path in paths[:4]) + ("…" if len(paths) > 4 else ""))
    files = [str(path) for path in paths]
    target = _file_input(page)
    if target is not None:
        target.set_input_files(files)
    else:
        with page.expect_file_chooser(timeout=8000) as picked:
            page.get_by_role("button", name=re.compile(r"Thêm video")).first.click()
        picked.value.set_files(files)
    deadline = time.time() + 90
    while time.time() < deadline:
        if len(_textboxes(page)) >= len(paths):
            return
        page.wait_for_timeout(500)
    raise RuntimeError("Video chưa hiện trên trang. Hãy xem Chrome, đúng page và đúng định dạng mp4 hoặc mov.")


def _fill_captions(page: Page, captions: list[str], log: Log) -> None:
    boxes = _textboxes(page)
    if len(boxes) < len(captions):
        raise RuntimeError(f"Có {len(captions)} video nhưng chỉ thấy {len(boxes)} ô mô tả.")
    boxes = boxes[-len(captions) :]
    filled = 0
    for box, caption in zip(boxes, captions):
        if not caption:
            continue
        box.click(timeout=5000)
        page.wait_for_timeout(200)
        box.fill(caption)
        filled += 1
    log(f"Đã ghi mô tả cho {filled} video. Giữ Đăng ngay.")
    _ensure_post_now(page)


def _ensure_post_now(page: Page) -> None:
    later = page.get_by_role("button", name=re.compile(r"Lên lịch|Schedule"))
    for index in range(later.count()):
        button = later.nth(index)
        try:
            if not button.is_visible():
                continue
            button.click(timeout=3000)
            page.get_by_role("menuitem", name=re.compile(r"Đăng ngay|Publish now|Post now")).first.click(timeout=4000)
        except Exception:  # noqa: BLE001
            continue


def _wait_ready(page: Page, log: Log, stop: threading.Event) -> None:
    log("Đợi video tải lên và nút Đăng sáng.")
    deadline = time.time() + 15 * 60
    started = time.time()
    seen_upload = False
    stable_since: float | None = None
    while time.time() < deadline:
        if stop.is_set():
            return
        text = _plain_text(page)
        numbers = [int(item) for item in re.findall(r"(\d{1,3})\s*%", text)]
        if numbers:
            seen_upload = True
        pending = any(number < 100 for number in numbers)
        ready_text = "100%" in text or "bản quyền" in text.casefold()
        publish = _publish_button(page)
        enabled = False
        if publish is not None:
            try:
                enabled = publish.is_enabled()
            except Exception:  # noqa: BLE001
                enabled = False
        warmed = seen_upload or ready_text or (time.time() - started) >= 25
        if enabled and not pending and warmed and _textboxes(page):
            if stable_since is None:
                stable_since = time.time()
            elif time.time() - stable_since >= 2:
                return
        else:
            stable_since = None
        page.wait_for_timeout(1000)
    raise RuntimeError("Video chưa tải xong hoặc nút Đăng chưa bật. Xem cửa sổ Chrome.")


def _click_publish(page: Page, log: Log) -> None:
    button = _publish_button(page)
    if button is None:
        raise RuntimeError("Không thấy nút Đăng.")
    log("Bấm Đăng.")
    button.click(timeout=10000)
    page.wait_for_timeout(1200)
    dialog = page.get_by_role("dialog")
    if dialog.count():
        confirm = dialog.last.get_by_role("button", name=re.compile(r"^\s*Đăng\s*$"))
        if confirm.count():
            confirm.last.click(timeout=8000)


def _wait_sent(page: Page, log: Log) -> None:
    log("Đợi Business Suite nhận bài.")
    deadline = time.time() + 180
    while time.time() < deadline:
        url = page.url or ""
        if "bulk_upload_composer" not in url and "facebook.com" in url and not _is_login_url(url):
            return
        text = _plain_text(page)
        if re.search(r"không thể đăng|đã xảy ra lỗi|thử lại|thất bại|failed to publish", text, re.I):
            snippet = " ".join(text.split())[:180]
            raise RuntimeError(f"Business Suite báo lỗi: {snippet}")
        if re.search(r"đã đăng|đang đăng|đã lên lịch|scheduled|published", text, re.I):
            return
        if "Tải lên tối đa 50 video" in text and not _textboxes(page):
            return
        page.wait_for_timeout(1000)
    raise RuntimeError("Đã bấm Đăng nhưng bài vẫn nằm trên trang. Hãy xem Chrome rồi đăng lại bài đó.")


def _publish_button(page: Page):
    buttons = page.get_by_role("button", name=re.compile(r"^\s*Đăng\s*$"))
    count = buttons.count()
    if not count:
        return None
    return buttons.nth(count - 1)


def _textboxes(page: Page) -> list:
    found = page.get_by_role("textbox")
    visible = []
    for index in range(found.count()):
        box = found.nth(index)
        try:
            if box.is_visible():
                visible.append(box)
        except Exception:  # noqa: BLE001
            continue
    return visible


def _file_input(page: Page):
    inputs = page.locator('input[type="file"]')
    fallback = None
    for index in range(inputs.count()):
        field = inputs.nth(index)
        accept = (field.get_attribute("accept") or "").lower()
        if "video" in accept:
            return field
        if fallback is None:
            fallback = field
    return fallback


def _plain_text(page: Page) -> str:
    try:
        return page.evaluate(
            """() => {
              const root = document.body.cloneNode(true);
              root.querySelectorAll('textarea, input, [contenteditable="true"]').forEach((el) => el.remove());
              return root.innerText || '';
            }"""
        )
    except Exception:  # noqa: BLE001
        return ""


def _sleep(seconds: float, stop: threading.Event) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if stop.is_set():
            return
        time.sleep(0.25)


def _snap(page: Page, prefix: str) -> None:
    try:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        page.screenshot(path=str(SCREENSHOTS_DIR / f"{prefix}_{stamp}.png"), timeout=5000)
    except Exception:  # noqa: BLE001
        pass
