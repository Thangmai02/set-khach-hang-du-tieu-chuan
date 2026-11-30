"""Cấu hình tool Meta Business Suite Inbox lead stage."""

import sys
from pathlib import Path


def _app_dir() -> Path:
    """Thư mục tool. Bản đóng gói giữ phiên đăng nhập cạnh file chạy."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        if sys.platform == "darwin" and exe.parent.name == "MacOS":
            bundle = exe.parent.parent.parent
            if bundle.suffix == ".app":
                return bundle.parent
        return exe.parent
    return Path(__file__).resolve().parent


BASE_DIR = _app_dir()

# Paths
USER_DATA_DIR = BASE_DIR / "browser_data"
LOGS_DIR = BASE_DIR / "logs"
SCREENSHOTS_DIR = LOGS_DIR / "screenshots"
DEFAULT_EXCEL = BASE_DIR / "data" / "mau_khach_hang.xlsx"
DATA_DIR = BASE_DIR / "data"
QUEUE_DB = DATA_DIR / "queue.sqlite"
PAGES_FILE = DATA_DIR / "pages.json"
PANCAKE_SETTINGS = DATA_DIR / "pancake_settings.json"
META_PAGE_FILE = DATA_DIR / "meta_page.json"
PANEL_PORT = 8765
TOOL_URL = f"http://127.0.0.1:{PANEL_PORT}"
PANCAKE_API = "https://pos.pages.fm/api/v1"

# Meta Inbox
INBOX_URL = "https://business.facebook.com/latest/inbox/all"
LOGIN_URL = "https://www.facebook.com/login"

# Timing (giây giữa các khách; ms cho chờ UI)
DEFAULT_DELAY_MIN = 2.0
DEFAULT_DELAY_MAX = 5.0
ELEMENT_TIMEOUT_MS = 30_000
SHORT_TIMEOUT_MS = 8_000

# Chờ UI Meta Inbox (ms) — tăng nếu mạng/chậm
WAIT_AFTER_SEARCH_MS = 1_500  # gõ xong là dò kết quả, không chờ cố định lâu
WAIT_AFTER_CONV_CLICK_MS = 600
WAIT_SEARCH_RESULT_MAX_MS = 12_000  # tối đa đợi mục hội thoại hiện trước khi click
# Hội thoại vừa hiện là click, chỉ giữ một nhịp ngắn để list khỏi nhảy.
WAIT_CONV_STABLE_MS = 1_500
WAIT_PANEL_READY_MS = 8_000  # đợi panel phải hiện giai đoạn / nút đánh dấu lead
WAIT_AFTER_MARK_LEAD_MS = 1_500
WAIT_AFTER_DROPDOWN_OPEN_MS = 1_200
WAIT_AFTER_STAGE_CLICK_MS = 1_500
WAIT_POPUP_POLL_MS = 400
WAIT_STAGE_VERIFY_MS = 600
TYPE_DELAY_MS = 60

# Browser
VIEWPORT = {"width": 1600, "height": 900}
LOCALE = "vi-VN"
HEADLESS = False

# Excel columns (lowercase for matching)
COL_NAME = "ten"
COL_STAGE = "giai_doan"

# Known lead stage labels on Vietnamese Meta UI (for dropdown open heuristics)
KNOWN_STAGES = (
    "Tiếp nhận",
    "Đủ tiêu chuẩn",
    "Không đủ tiêu chuẩn",
    "Đã chuyển đổi",
    "Inbound",
    "Qualified",
    "Converted",
)

# Search input fallbacks (tried in order)
SEARCH_SELECTORS = (
    'input[placeholder*="Tìm kiếm" i]',
    'input[placeholder*="Search" i]',
    'input[type="search"]',
    '[role="searchbox"]',
    'input[aria-label*="Tìm kiếm" i]',
    'input[aria-label*="Search" i]',
)
