"""Cửa sổ V9tool. Logic chạy Inbox giữ như app cũ, chỉ đổi lớp giao diện."""

from __future__ import annotations

import html
import math
import sys
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCalendarWidget,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QFileDialog,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app_gui import (
    DATA_DIR,
    LOGS_DIR,
    USER_DATA_DIR,
    InboxApp,
    ORDER_STATUSES,
    RANGES,
    STAGES,
    _page_id_from_link,
    _range_dates,
    _saved_account_label,
    read_customers,
)
from excel_reader import ExcelReadError
from meta_post import browser_alive, collect_videos, post_reels

def _theme_folder() -> Path:
    import sys

    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        return base / "v9tool_theme"
    return Path(__file__).resolve().parent / "v9tool_theme"


def load_theme(mode: str = "light") -> str:
    folder = _theme_folder()
    name = "v9tool_dark.qss" if mode == "dark" else "v9tool.qss"
    qss_file = folder / name
    qss = qss_file.read_text(encoding="utf-8")
    check_svg = (folder / "assets" / "check.svg").as_posix()
    return qss.replace("url(assets/check.svg)", f'url("{check_svg}")')


def _read_theme() -> str:
    path = DATA_DIR / "ui_theme.json"
    try:
        mode = __import__("json").loads(path.read_text(encoding="utf-8")).get("mode", "light")
    except (OSError, ValueError):
        mode = "light"
    return "dark" if mode == "dark" else "light"


def _collect_browser_pids(rows: list[tuple[int, int, str]], root: str) -> set[int]:
    children: dict[int, list[int]] = {}
    seeds: set[int] = set()
    folded_root = root.casefold()
    for pid, parent, command in rows:
        folded = command.casefold()
        children.setdefault(parent, []).append(pid)
        if "browser_data" in folded and folded_root in folded:
            seeds.add(pid)
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen


def _darwin_browser_pids() -> set[int]:
    import subprocess

    result = subprocess.run(
        ["ps", "-ax", "-o", "pid=,ppid=,command="],
        capture_output=True,
        text=True,
        check=False,
    )
    rows: list[tuple[int, int, str]] = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        parent = int(parts[1]) if parts[1].isdigit() else 0
        rows.append((int(parts[0]), parent, parts[2]))
    return _collect_browser_pids(rows, str(USER_DATA_DIR.resolve().parent))


def _set_tool_chrome_darwin(show: bool, still=None) -> int:
    import subprocess

    pids = _darwin_browser_pids()
    if not pids:
        return 0
    if still is not None and not still():
        return 0
    visible = "true" if show else "false"
    pid_list = ", ".join(str(pid) for pid in sorted(pids))
    script = (
        'tell application "System Events"\n'
        "set changed to 0\n"
        "repeat with proc in (every process whose background only is false)\n"
        "try\n"
        f"if unix id of proc is in {{{pid_list}}} then\n"
        f"set visible of proc to {visible}\n"
        + ("set frontmost of proc to true\n" if show else "")
        + "set changed to changed + 1\n"
        "end if\n"
        "end try\n"
        "end repeat\n"
        "return changed\n"
        "end tell"
    )
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return 0
    try:
        return int(result.stdout.strip() or "0")
    except ValueError:
        return 0


def _tool_browser_pids() -> set[int]:
    if sys.platform == "darwin":
        return _darwin_browser_pids()
    import subprocess

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    script = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match '^(chrome|chromium)\\.exe$' } | "
        "ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.ParentProcessId, (($_.CommandLine -replace '[\\r\\n]',' ')) }"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        creationflags=flags,
    )
    rows: list[tuple[int, int, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split("|", 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        parent = int(parts[1]) if parts[1].isdigit() else 0
        command = parts[2].replace("/", "\\")
        rows.append((pid, parent, command))
    root = str(USER_DATA_DIR.resolve().parent).replace("/", "\\")
    return _collect_browser_pids(rows, root)


def _set_tool_chrome(show: bool, still=None) -> int:
    """Ẩn hẳn hoặc hiện lại Chrome của tool. Không tắt trình duyệt."""
    if sys.platform == "darwin":
        return _set_tool_chrome_darwin(show, still)
    import ctypes

    pids = _tool_browser_pids()
    if not pids:
        return 0
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _enum(hwnd, _lparam):
        handle = int(hwnd)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        if user32.GetParent(handle):
            return True
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(handle, name, 256)
        if "Chrome_WidgetWin" not in name.value:
            return True
        found.append(handle)
        return True

    user32.EnumWindows(_enum, 0)
    if still is not None and not still():
        return 0
    command = 5 if show else 0
    changed = 0
    for handle in found:
        visible = bool(user32.IsWindowVisible(handle))
        if show and visible:
            continue
        if not show and not visible:
            continue
        user32.ShowWindow(handle, command)
        changed += 1
    if show and found:
        user32.SetForegroundWindow(found[-1])
    return len(found) if show else changed


def brand_mark() -> QPixmap:
    pix = QPixmap(36, 36)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#5B46F0"))
    painter.drawRoundedRect(0, 0, 36, 36, 10, 10)
    painter.setPen(QPen(QColor("#FFFFFF"), 2.1))
    painter.setBrush(Qt.NoBrush)
    painter.drawEllipse(7, 11, 9, 9)
    painter.drawEllipse(16, 11, 9, 9)
    painter.end()
    return pix


def make_icon(kind: str, color: str = "#3A46D8") -> QIcon:
    pix = QPixmap(18, 18)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.6)
    painter.setPen(pen)
    if kind == "home":
        painter.drawRoundedRect(3, 7, 12, 8, 2, 2)
        painter.drawLine(3, 8, 9, 3)
        painter.drawLine(9, 3, 15, 8)
    elif kind == "clock":
        painter.drawEllipse(3, 3, 12, 12)
        painter.drawLine(9, 9, 9, 6)
        painter.drawLine(9, 9, 12, 11)
    elif kind == "sliders":
        painter.drawLine(4, 5, 14, 5)
        painter.drawLine(4, 9, 14, 9)
        painter.drawLine(4, 13, 14, 13)
        painter.drawEllipse(6, 3, 4, 4)
        painter.drawEllipse(9, 7, 4, 4)
    elif kind == "user":
        painter.drawEllipse(6, 3, 6, 6)
        painter.drawArc(3, 10, 12, 8, 20 * 16, 140 * 16)
    elif kind == "box":
        painter.drawRoundedRect(3, 5, 12, 9, 2, 2)
        painter.drawLine(3, 8, 15, 8)
    elif kind == "help":
        painter.drawEllipse(3, 3, 12, 12)
        painter.drawText(QRectF(3, 3, 12, 12), Qt.AlignCenter, "?")
    elif kind == "play":
        painter.setBrush(QColor(color))
        painter.drawPolygon([QPointF(6, 4), QPointF(14, 9), QPointF(6, 14)])
    elif kind == "save":
        painter.drawRoundedRect(4, 3, 10, 12, 2, 2)
        painter.drawRect(7, 3, 4, 4)
    elif kind == "eye":
        painter.drawEllipse(3, 6, 12, 6)
        painter.drawEllipse(7, 7, 4, 4)
    elif kind == "shop":
        painter.drawRoundedRect(3, 6, 12, 8, 2, 2)
        painter.drawLine(6, 6, 7, 3)
        painter.drawLine(12, 6, 11, 3)
    elif kind == "link":
        painter.drawEllipse(3, 6, 5, 5)
        painter.drawEllipse(10, 6, 5, 5)
    elif kind == "refresh":
        painter.drawArc(4, 4, 10, 10, 40 * 16, 250 * 16)
        painter.drawLine(12, 5, 14, 8)
        painter.drawLine(12, 5, 9, 6)
    else:
        painter.drawEllipse(4, 4, 10, 10)
    painter.end()
    return QIcon(pix)


class ProgressRing(QWidget):
    """Vòng phần trăm vẽ bằng QPainter. Số lấy từ tiến trình thật."""

    def __init__(self) -> None:
        super().__init__()
        self._value = 0
        self._track = "#DCE5FB"
        self._arc = "#5834F0"
        self._text = "#1D3498"
        self.setFixedSize(78, 78)

    def setValue(self, value: int) -> None:
        self._value = max(0, min(100, int(value)))
        self.update()

    def setTheme(self, mode: str) -> None:
        if mode == "dark":
            self._track, self._arc, self._text = "#2C3858", "#8B7CFF", "#F4F7FF"
        else:
            self._track, self._arc, self._text = "#D6E2FF", "#1D4ED8", "#111111"
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(8, 8, 62, 62)
        base = QPen(QColor(self._track), 7)
        base.setCapStyle(Qt.RoundCap)
        painter.setPen(base)
        painter.drawArc(rect, 0, 360 * 16)
        arc = QPen(QColor(self._arc), 7)
        arc.setCapStyle(Qt.RoundCap)
        painter.setPen(arc)
        painter.drawArc(rect, 90 * 16, -int(self._value * 3.6 * 16))
        painter.setPen(QColor(self._text))
        painter.setFont(QFont("Segoe UI", 11, QFont.Bold))
        painter.drawText(self.rect(), Qt.AlignCenter, f"{self._value}%")
        painter.end()


class CallBus(QObject):
    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run)

    def _run(self, fn) -> None:
        fn()


class ComboAdapter:
    def __init__(self, box: QComboBox) -> None:
        self.box = box

    def configure(self, values=None, state=None, **_kwargs) -> None:
        if values is not None:
            current = self.box.currentText()
            self.box.blockSignals(True)
            self.box.clear()
            self.box.addItems(list(values))
            if current:
                index = self.box.findText(current)
                if index >= 0:
                    self.box.setCurrentIndex(index)
            self.box.blockSignals(False)
        if state is not None:
            self.box.setEnabled(state != "disabled")


class TextBridge:
    def __init__(self, window: "V9Window", read, write) -> None:
        self.window = window
        self._read = read
        self._write = write

    def get(self) -> str:
        return self._read()

    def set(self, value) -> None:
        text = "" if value is None else str(value)
        self.window._on_gui(lambda: self._write(text))


class Flag:
    def __init__(self, box: QCheckBox) -> None:
        self.box = box

    def get(self) -> bool:
        return self.box.isChecked()


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


class V9Window(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("V9tool - Giai Đoạn Inbox")
        self.resize(1360, 860)
        self.setMinimumSize(880, 520)
        self._bus = CallBus()
        self._log_queue = __import__("queue").Queue()
        self._stop = __import__("threading").Event()
        self._pause = __import__("threading").Event()
        self._worker = None
        self._shops: list[dict] = []
        self._fast_run = False
        self._inbox_run = False
        self._quit_when_idle = False
        self._allow_close = False
        self._log_buf = ""
        self._log_index = [""]
        self._feed: list = []
        self._live: dict[str, list[str]] = {}
        self._steps: dict[str, list[str]] = {}
        self._open_rows: set[str] = set()
        self._times: dict[str, str] = {}
        self._dirty = False
        self._account_thread = None
        self._account_stop = __import__("threading").Event()
        self._account_focus = __import__("threading").Event()
        self._account_bot = None
        self._slot_count = 1
        self._machine_limit = None
        self._run_started = 0.0
        self._run_done = 0
        self._run_total = 0
        self._lane_state: list[dict] = []
        self._lane_by_number: dict[str, int] = {}
        self._theme = _read_theme()
        self._chrome_hidden = False
        self._chrome_lock = __import__("threading").Lock()
        self._posting = False
        self._post_stop = __import__("threading").Event()
        self._post_bot = None
        self._excel_token = 0.0
        self._glyphs: list[tuple[QLabel, str]] = []
        self._nav_buttons: list[tuple[QPushButton, str]] = []
        self._scrolls: list[QScrollArea] = []
        self._build()
        self._apply_theme(self._theme, persist=False)
        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick)
        self._clock.start()
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(120)
        self._log_timer.timeout.connect(self._drain_log)
        self._log_timer.start()
        self._chrome_timer = QTimer(self)
        self._chrome_timer.setInterval(700)
        self._chrome_timer.timeout.connect(self._keep_chrome_hidden)
        self._note("Sẵn sàng. Chọn page hoặc dán Link page, rồi bấm chạy. Bấm một dòng kết quả để xem các bước.")

    def _on_gui(self, fn) -> None:
        if QThread.currentThread() is self.thread():
            fn()
        else:
            self._bus.call.emit(fn)

    def after(self, ms: int, fn) -> None:
        def fire() -> None:
            if ms and ms > 0:
                QTimer.singleShot(ms, fn)
            else:
                fn()

        self._on_gui(fire)

    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._sidebar())
        outer.addWidget(self._main(), 1)

    def _sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("side")
        side.setFixedWidth(228)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(16, 18, 16, 16)
        logo = QLabel()
        logo.setPixmap(brand_mark())
        logo.setFixedSize(36, 36)
        brand = QLabel("V9tool")
        brand.setObjectName("brand")
        version = QLabel("v2.5.0")
        version.setObjectName("version")
        layout.addWidget(logo)
        layout.addWidget(brand)
        layout.addWidget(version)
        layout.addSpacing(12)
        self._stack = QStackedWidget()
        layout.addStretch(1)
        self.side_status = QLabel("●  Sẵn sàng")
        self.side_status.setObjectName("sideStatus")
        layout.addWidget(self.side_status)
        return side

    def _main(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(self._header())
        self._stack.addWidget(self._home())
        layout.addWidget(self._stack, 1)
        return wrap

    def _header(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 0, 4, 8)
        mark = QLabel()
        mark.setPixmap(brand_mark().scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        text = QVBoxLayout()
        title = QLabel("Giai Đoạn Inbox")
        title.setObjectName("title")
        sub = QLabel("Lấy danh sách khách, rồi set giai đoạn trên Inbox")
        sub.setObjectName("sub")
        self._heading = title
        self._heading_sub = sub
        text.addWidget(title)
        text.addWidget(sub)
        row.addWidget(mark)
        row.addSpacing(8)
        row.addLayout(text, 1)
        self.account_label = QLabel(_saved_account_label())
        self.account_label.setObjectName("accountBadge")
        self._account_name = TextBridge(self, self.account_label.text, self.account_label.setText)
        switch = QPushButton("Đổi tài khoản")
        switch.setObjectName("switchAccount")
        switch.setIcon(make_icon("user"))
        switch.clicked.connect(lambda: self._switch_account())
        self._chrome_btn = QPushButton("Ẩn Chrome")
        self._chrome_btn.setObjectName("secondary")
        self._chrome_btn.clicked.connect(lambda _checked=False: self._toggle_chrome())
        row.addWidget(self.account_label)
        row.addWidget(self._chrome_btn)
        row.addWidget(switch)
        return bar

    def _home(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._work_group = QButtonGroup(self)
        self._work_group.setExclusive(True)
        self._work_stack = QStackedWidget()
        for index, label in enumerate(("Lấy danh sách", "Set đủ tiêu chuẩn")):
            tab = QPushButton(label)
            tab.setObjectName("sourceTab")
            tab.setCheckable(True)
            tab.setChecked(index == 0)
            tab.clicked.connect(lambda _checked=False, i=index: self._work_stack.setCurrentIndex(i))
            self._work_group.addButton(tab)
            bar.addWidget(tab)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._work_stack.addWidget(self._fetch_page())
        self._work_stack.addWidget(self._set_page())
        layout.addWidget(self._work_stack, 1)
        return page

    def _fetch_page(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self._scroll(self._left_column()), 5)
        row.addWidget(self._scroll(self._filter_column()), 7)
        return page

    def _set_page(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self._scroll(self._excel_column()), 5)
        row.addWidget(self._scroll(self._monitor_column()), 7)
        self._set_excel(str(__import__("app_gui").DEFAULT_EXCEL if __import__("app_gui").DEFAULT_EXCEL.exists() else ""))
        return page

    def _scroll(self, widget: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        area.setWidget(widget)
        self._scrolls.append(area)
        return area

    def _card(self, title: str, icon: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self._last_head = None
        if title:
            head = QHBoxLayout()
            head.setSpacing(8)
            if icon:
                mark = QLabel()
                mark.setObjectName("cardGlyph")
                self._glyphs.append((mark, icon))
                head.addWidget(mark)
            label = QLabel(title)
            label.setObjectName("cardTitle")
            head.addWidget(label)
            head.addStretch(1)
            layout.addLayout(head)
            self._last_head = head
        return frame, layout

    def _field(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    def _left_column(self) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        link_card, link_layout = self._card("Kết nối Pancake", "link")
        self.link_badge = QLabel("Chưa kết nối")
        self.link_badge.setObjectName("warningBadge")
        self._last_head.addWidget(self.link_badge)
        link_layout.addWidget(self._field("API key"))
        key_row = QHBoxLayout()
        self.api_edit = QLineEdit()
        self.api_edit.setEchoMode(QLineEdit.Password)
        self.api_edit.setPlaceholderText("Dán API key Pancake")
        self._api = TextBridge(self, self.api_edit.text, self.api_edit.setText)
        eye = QPushButton("Hiện")
        eye.setObjectName("secondary")
        eye.setIcon(make_icon("eye", "#2944AF"))
        self._eye_btn = eye
        eye.setFixedWidth(78)
        eye.clicked.connect(lambda: self._toggle_key())
        self._shops_btn = QPushButton("Tải shop")
        self._shops_btn.setObjectName("secondary")
        self._shops_btn.setIcon(make_icon("refresh", "#2944AF"))
        self._shops_btn.clicked.connect(lambda: self._load_shops())
        key_row.addWidget(self.api_edit, 1)
        key_row.addWidget(eye)
        key_row.addWidget(self._shops_btn)
        link_layout.addLayout(key_row)
        layout.addWidget(link_card)

        shop_card, shop_layout = self._card("Shop & Page", "shop")
        shop_layout.addWidget(self._field("Shop"))
        self.shop_box = QComboBox()
        self._shop_box = ComboAdapter(self.shop_box)
        self._shop = TextBridge(self, self.shop_box.currentText, self._set_combo_text(self.shop_box))
        self.shop_box.currentIndexChanged.connect(lambda _index: self._fill_pages())
        shop_layout.addWidget(self.shop_box)
        shop_layout.addWidget(self._field("Page"))
        page_row = QHBoxLayout()
        self.page_box = QComboBox()
        self.page_box.currentIndexChanged.connect(lambda _index: self._on_page_pick())
        open_btn = QPushButton("Mở")
        open_btn.setObjectName("link")
        open_btn.setFixedWidth(64)
        open_btn.clicked.connect(lambda: self._open_page_link())
        page_row.addWidget(self.page_box, 1)
        page_row.addWidget(open_btn)
        shop_layout.addLayout(page_row)
        shop_layout.addWidget(self._field("Link page"))
        self.link_edit = QLineEdit()
        self.link_edit.setPlaceholderText("Dán link Inbox nếu muốn chỉ định page")
        self._page_link = TextBridge(self, self.link_edit.text, self.link_edit.setText)
        self._page_now = TextBridge(self, lambda: "", lambda _text: None)
        shop_layout.addWidget(self.link_edit)
        layout.addWidget(shop_card)

        source, source_layout = self._card("Lưu danh sách", "save")
        banner = QLabel("Lấy tên khách từ Pancake theo bộ lọc bên phải, rồi lưu Excel. Tab này chưa set giai đoạn.")
        banner.setObjectName("infoBanner")
        banner.setWordWrap(True)
        source_layout.addWidget(banner)
        self._save_btn = QPushButton("Lưu Excel")
        self._save_btn.setObjectName("primary")
        self._save_btn.setIcon(make_icon("save", "#FFFFFF"))
        self._save_btn.clicked.connect(lambda: self._fetch_names())
        source_layout.addWidget(self._save_btn)
        self.fetch_state = QLabel("Sẵn sàng")
        self.fetch_state.setObjectName("progressTitle")
        self.fetch_count = QLabel("Chưa có file")
        self.fetch_count.setObjectName("progressMain")
        self.fetch_detail = QLabel("Chưa lấy danh sách.")
        self.fetch_detail.setObjectName("muted")
        self.fetch_detail.setWordWrap(True)
        self.fetch_bar = QProgressBar()
        self.fetch_bar.setRange(0, 100)
        self.fetch_bar.setValue(0)
        self.fetch_bar.setTextVisible(False)
        source_layout.addWidget(self.fetch_state)
        source_layout.addWidget(self.fetch_count)
        source_layout.addWidget(self.fetch_detail)
        source_layout.addWidget(self.fetch_bar)
        layout.addWidget(source)
        layout.addStretch(1)
        return column

    def _excel_column(self) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        source, source_layout = self._card("File và giai đoạn", "box")
        banner = QLabel("Chọn file đã lưu. Mọi tên trong file được set theo giai đoạn đích bên dưới.")
        banner.setObjectName("infoBanner")
        banner.setWordWrap(True)
        source_layout.addWidget(banner)
        source_layout.addWidget(self._field("File Excel"))
        file_row = QHBoxLayout()
        self.excel_edit = QLineEdit()
        self._excel = TextBridge(self, self.excel_edit.text, self._set_excel)
        choose = QPushButton("Chọn file")
        choose.setObjectName("secondary")
        choose.clicked.connect(lambda: self._pick_excel())
        file_row.addWidget(self.excel_edit, 1)
        file_row.addWidget(choose)
        source_layout.addLayout(file_row)
        self.excel_meta = QLabel("Chưa chọn file")
        self.excel_meta.setObjectName("muted")
        source_layout.addWidget(self.excel_meta)
        source_layout.addWidget(self._field("Giai đoạn đích"))
        self.stage_box = QComboBox()
        self.stage_box.addItems(STAGES)
        self.stage_box.setCurrentText("Đủ tiêu chuẩn")
        self._stage = TextBridge(self, self.stage_box.currentText, self.stage_box.setCurrentText)
        source_layout.addWidget(self.stage_box)
        speed_row = QHBoxLayout()
        speed_row.addWidget(self._field("Tốc độ"))
        self.speed_box = QComboBox()
        self.speed_box.addItems(("Thường", "Nhanh"))
        self._speed = TextBridge(self, self.speed_box.currentText, self.speed_box.setCurrentText)
        speed_row.addWidget(self.speed_box)
        speed_row.addWidget(self._field("Số luồng"))
        self.slot_box = QSpinBox()
        self.slot_box.setRange(1, 20)
        self.slot_box.setValue(1)
        self._slots = TextBridge(self, lambda: str(self.slot_box.value()), self._set_slots)
        speed_row.addWidget(self.slot_box)
        self._check_btn = QPushButton("Kiểm tra máy")
        self._check_btn.setObjectName("secondary")
        self._check_btn.clicked.connect(lambda: self._check_machine())
        speed_row.addWidget(self._check_btn)
        speed_row.addStretch(1)
        source_layout.addLayout(speed_row)
        self.machine_label = QLabel("Bấm Kiểm tra máy để xem nên mở bao nhiêu luồng. Số bạn chọn vẫn được chạy.")
        self.machine_label.setWordWrap(True)
        self.machine_label.setObjectName("muted")
        self._machine_text = TextBridge(self, self.machine_label.text, self.machine_label.setText)
        source_layout.addWidget(self.machine_label)
        self._run_btn = QPushButton("Chạy set giai đoạn")
        self._run_btn.setObjectName("primary")
        self._run_btn.setIcon(make_icon("play", "#FFFFFF"))
        self._run_btn.clicked.connect(lambda: self._start())
        source_layout.addWidget(self._run_btn)
        layout.addWidget(source)
        layout.addStretch(1)
        return column

    def _filter_column(self) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        filters, filter_layout = self._card("Bộ lọc đơn hàng (Pancake)", "sliders")
        self._filter_toggle = QPushButton("Thu gọn")
        self._filter_toggle.setObjectName("secondary")
        self._filter_collapsed = False
        self._filter_toggle.clicked.connect(lambda _checked=False: self._toggle_filter())
        self._last_head.addWidget(self._filter_toggle)
        self._filter_body = QWidget()
        body = QVBoxLayout(self._filter_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(self._field("Thời gian"))
        self.range_box = QComboBox()
        self.range_box.addItems([label for label, _mode in RANGES])
        self.range_box.setCurrentText("1 tháng")
        self._range = TextBridge(self, self.range_box.currentText, self.range_box.setCurrentText)
        self.range_box.currentIndexChanged.connect(lambda _index: self._toggle_dates())
        top.addWidget(self.range_box)
        top.addWidget(self._field("Từ"))
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("dd/MM/yyyy")
        self.end_date = QDateEdit()
        today = datetime.now().date()
        self._prepare_date(self.start_date, today)
        self._prepare_date(self.end_date, today)
        self._start_date = TextBridge(
            self, lambda: self.start_date.date().toString("yyyy-MM-dd"), self._set_date(self.start_date)
        )
        self._end_date = TextBridge(
            self, lambda: self.end_date.date().toString("yyyy-MM-dd"), self._set_date(self.end_date)
        )
        top.addWidget(self.start_date)
        top.addWidget(self._field("Đến"))
        top.addWidget(self.end_date)
        top.addStretch(1)
        body.addLayout(top)
        self.date_hint = QLabel("")
        self.date_hint.setObjectName("muted")
        self.date_hint.setWordWrap(True)
        body.addWidget(self.date_hint)
        checks = QGridLayout()
        self._status_vars = {}
        for index, (code, label) in enumerate(ORDER_STATUSES.items()):
            box = QCheckBox(label)
            box.setChecked(code == 1)
            self._status_vars[code] = Flag(box)
            checks.addWidget(box, index // 4, index % 4)
        body.addLayout(checks)
        self._filter_summary = QLabel("")
        self._filter_summary.setWordWrap(True)
        self._filter_summary.setObjectName("muted")
        self._filter_summary.hide()
        filter_layout.addWidget(self._filter_body)
        filter_layout.addWidget(self._filter_summary)
        layout.addWidget(filters)
        layout.addStretch(1)
        self._toggle_dates()
        return column

    def _monitor_column(self) -> QWidget:
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        progress, progress_layout = self._card("Tiến trình xử lý", "play")
        head = QHBoxLayout()
        self.progress_ring = ProgressRing()
        head.addWidget(self.progress_ring)
        mid = QVBoxLayout()
        state_row = QHBoxLayout()
        self.run_state = QLabel("Sẵn sàng")
        self.run_state.setObjectName("progressTitle")
        self._status = TextBridge(self, self.run_state.text, self._set_status)
        self._pause_btn = QPushButton("Tạm dừng")
        self._pause_btn.setObjectName("primary")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(lambda _checked=False: self._request_pause())
        self._stop_btn = QPushButton("Dừng hẳn")
        self._stop_btn.setObjectName("stop")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(lambda _checked=False: self._request_stop())
        state_row.addWidget(self.run_state)
        state_row.addStretch(1)
        state_row.addWidget(self._pause_btn)
        state_row.addWidget(self._stop_btn)
        mid.addLayout(state_row)
        self.count_label = QLabel("0 / 0 khách")
        self.count_label.setObjectName("progressMain")
        self._count = TextBridge(self, self.count_label.text, self.count_label.setText)
        self._run_line = TextBridge(self, lambda: "", lambda _text: None)
        mid.addWidget(self.count_label)
        self.load_label = QLabel("")
        self.load_label.setObjectName("progressCaption")
        self.load_label.setWordWrap(True)
        mid.addWidget(self.load_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        mid.addWidget(self.progress_bar)
        head.addLayout(mid, 1)
        times = QVBoxLayout()
        self.elapsed_label = QLabel("Thời gian: 00:00:00")
        self.elapsed_label.setObjectName("progressCaption")
        self.remain_label = QLabel("Còn lại: đang tính...")
        self.remain_label.setObjectName("progressCaption")
        times.addWidget(self.elapsed_label)
        times.addWidget(self.remain_label)
        times.addStretch(1)
        head.addLayout(times)
        progress_layout.addLayout(head)
        stats = QHBoxLayout()
        self.total_label = self._stat(stats, "Tổng", "0", "statAll", "stat")
        self.ok_label = self._stat(stats, "Thành công", "0", "statOk", "statOkValue")
        self.running_label = self._stat(stats, "Đang chạy", "0", "statRun", "statRunValue")
        self.bad_label = self._stat(stats, "Lỗi", "0", "statBad", "statBadValue")
        progress_layout.addLayout(stats)
        layout.addWidget(progress)

        lanes, lane_layout = self._card("Trạng thái luồng", "user")
        self.lane_table = QTableWidget(1, 5)
        self.lane_table.setObjectName("laneTable")
        self.lane_table.setHorizontalHeaderLabels(("Luồng", "Trạng thái", "Khách hàng hiện tại", "Tiến độ", "Ghi chú"))
        self.lane_table.verticalHeader().setVisible(False)
        self.lane_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.lane_table.setSelectionMode(QTableWidget.NoSelection)
        header = self.lane_table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(0, header.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, header.ResizeMode.ResizeToContents)
        self.lane_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.lane_table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.lane_table.setMinimumHeight(140)
        self.lane_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lane_layout.addWidget(self.lane_table)
        self._paint_lanes()
        layout.addWidget(lanes)

        log_card, log_layout = self._card("Nhật ký hoạt động", "clock")
        self.show_detail = QCheckBox("Xem chi tiết")
        self.show_detail.toggled.connect(lambda _checked: self._paint(False))
        save_log = QPushButton("Lưu log")
        save_log.setObjectName("secondary")
        save_log.setIcon(make_icon("save", "#2944AF"))
        self._save_log_btn = save_log
        save_log.clicked.connect(lambda: self._save_log())
        clear_log = QPushButton("Xóa log")
        clear_log.setObjectName("secondary")
        clear_log.clicked.connect(lambda: self._clear_log())
        self._last_head.addWidget(self.show_detail)
        self._last_head.addWidget(save_log)
        self._last_head.addWidget(clear_log)
        self.log_view = QTextBrowser()
        self.log_view.setObjectName("activityLog")
        self.log_view.setOpenLinks(False)
        self.log_view.anchorClicked.connect(self._toggle_anchor)
        self.log_view.setMinimumHeight(160)
        self.log_view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        log_layout.addWidget(self.log_view)
        layout.addWidget(log_card)
        return column

    def _stat(self, row: QHBoxLayout, title: str, value: str, name: str, value_name: str) -> QLabel:
        frame = QFrame()
        frame.setObjectName(name)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(10, 8, 10, 8)
        caption = QLabel(title)
        caption.setObjectName("statLabel")
        number = QLabel(value)
        number.setObjectName(value_name)
        layout.addWidget(caption)
        layout.addWidget(number)
        row.addWidget(frame)
        return number

    def _config_page(self) -> QWidget:
        page, layout = self._card("Cấu hình", "sliders")
        layout.addWidget(self._field("Giao diện"))
        row = QHBoxLayout()
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        for mode, label in (("light", "Sáng"), ("dark", "Tối")):
            button = QPushButton(label)
            button.setObjectName("sourceTab")
            button.setCheckable(True)
            button.setChecked(mode == self._theme)
            button.clicked.connect(lambda _checked=False, picked=mode: self._apply_theme(picked))
            self._theme_group.addButton(button)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        note = QLabel("Sáng bám theo bản thiết kế. Tối đổi toàn bộ màu. Chữ luôn khác nền.")
        note.setObjectName("infoBanner")
        note.setWordWrap(True)
        layout.addWidget(note)
        help_text = QLabel(
            "Tốc độ Thường hoặc Nhanh, số luồng và Link page nằm trên màn Giai Đoạn Inbox.\n"
            "Kiểm tra máy chỉ báo số luồng nên mở. Số bạn chọn vẫn được chạy."
        )
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        layout.addStretch(1)
        return page

    def _history_page(self) -> QWidget:
        page, layout = self._card("Lịch sử chạy", "clock")
        self.history_list = QListWidget()
        refresh = QPushButton("Tải lại")
        refresh.setObjectName("secondary")
        refresh.clicked.connect(lambda: self._load_history())
        layout.addWidget(refresh)
        layout.addWidget(self.history_list)
        self._load_history()
        return page

    def _profile_page(self) -> QWidget:
        page, layout = self._card("Hồ sơ trình duyệt", "user")
        layout.addWidget(QLabel(
            "Phiên Facebook nằm trong thư mục browser_data. Đổi tài khoản mở trình duyệt gốc và để cửa sổ đứng yên."
        ))
        layout.addWidget(QLabel(str(USER_DATA_DIR)))
        button = QPushButton("Đổi tài khoản")
        button.setObjectName("switchAccount")
        button.clicked.connect(lambda: self._switch_account())
        layout.addWidget(button)
        hide = QPushButton("Ẩn Chrome")
        hide.setObjectName("secondary")
        hide.clicked.connect(lambda _checked=False: self._toggle_chrome(False))
        show = QPushButton("Hiện Chrome")
        show.setObjectName("secondary")
        show.clicked.connect(lambda _checked=False: self._toggle_chrome(True))
        layout.addWidget(hide)
        layout.addWidget(show)
        layout.addStretch(1)
        return page

    def _tools_page(self) -> QWidget:
        page, layout = self._card("Tiện ích", "box")
        layout.addWidget(self._field("Nơi lưu bản gửi"))
        row = QHBoxLayout()
        default_dir = str(Path(__file__).resolve().parent / "dist")
        self.exe_dir_edit = QLineEdit(default_dir)
        self._exe_dist = default_dir
        self.exe_dir_edit.textChanged.connect(lambda text: setattr(self, "_exe_dist", text.strip()))
        choose = QPushButton("Chọn thư mục")
        choose.setObjectName("secondary")
        choose.clicked.connect(lambda: self._pick_exe_dir())
        row.addWidget(self.exe_dir_edit, 1)
        row.addWidget(choose)
        layout.addLayout(row)
        note = QLabel("Bản xuất chỉ để mở là chạy. Không kèm mã nguồn, browser_data, nhật ký hay API key.")
        note.setObjectName("infoBanner")
        note.setWordWrap(True)
        layout.addWidget(note)
        button = QPushButton("Xuất file exe")
        button.setObjectName("accent")
        button.clicked.connect(lambda: self._export_exe())
        layout.addWidget(button)
        layout.addStretch(1)
        return page

    def _pick_exe_dir(self) -> None:
        current = self.exe_dir_edit.text().strip() or str(Path(__file__).resolve().parent / "dist")
        chosen = QFileDialog.getExistingDirectory(self, "Chọn nơi lưu bản gửi", current)
        if chosen:
            self.exe_dir_edit.setText(chosen)

    def _toggle_chrome(self, show: bool | None = None) -> None:
        if show is None:
            show = self._chrome_hidden
        self._chrome_hidden = not show
        self._chrome_btn.setText("Hiện Chrome" if self._chrome_hidden else "Ẩn Chrome")
        if self._chrome_hidden:
            self._chrome_timer.start()
            self._keep_chrome_hidden()
            self._note("Đã ẩn Chrome. Cửa sổ mới cũng giữ ẩn cho đến khi bạn bấm Hiện Chrome.")
            return
        self._chrome_timer.stop()
        count = _set_tool_chrome(True)
        self._note("Đã hiện lại cửa sổ Chrome." if count else "Đã tắt ẩn Chrome.")

    def _keep_chrome_hidden(self) -> None:
        if not self._chrome_hidden:
            return
        if not self._chrome_lock.acquire(blocking=False):
            return

        def work() -> None:
            try:
                _set_tool_chrome(False, still=lambda: self._chrome_hidden)
            finally:
                self._chrome_lock.release()

        __import__("threading").Thread(target=work, daemon=True).start()

    def _toggle_filter(self) -> None:
        self._filter_collapsed = not self._filter_collapsed
        self._filter_body.setVisible(not self._filter_collapsed)
        self._filter_summary.setVisible(self._filter_collapsed)
        if self._filter_collapsed:
            self._filter_summary.setText(self._filter_summary_text())
            self._filter_toggle.setText("Mở bộ lọc")
        else:
            self._filter_toggle.setText("Thu gọn")

    def _filter_summary_text(self) -> str:
        picked = [label for code, label in ORDER_STATUSES.items() if self._status_vars[code].get()]
        status = ", ".join(picked) if picked else "chưa chọn trạng thái"
        return f"{self.range_box.currentText()} · {status}"

    def _report_load(self, kind: str, done: int, total: int, count: int, customers: int | None = None) -> None:
        done_n = max(int(done or 0), 0)
        total_n = int(total or 0)
        guests = int(customers or 0)
        if total_n > 0:
            percent = min(100, int(done_n * 100 / total_n))
            if kind == "pancake":
                text = f"Đang tải {done_n}/{total_n} trang · {percent}% · {guests} khách · {count} đơn"
            else:
                text = f"Đang đọc Excel {done_n}/{total_n} dòng · {percent}%"
        elif kind == "pancake":
            percent = 0
            text = f"Đang tải Pancake · {guests} khách · {count} đơn"
        else:
            percent = 0
            text = f"Đang đọc Excel · {done_n} dòng"

        def apply() -> None:
            self.load_label.setText(text)
            self.fetch_detail.setText(text)
            self.fetch_state.setText("Đang lấy danh sách" if kind == "pancake" else "Đang đọc file")
            if kind == "pancake":
                self.fetch_count.setText(f"{guests} khách của page này")
            self.side_status.setText(f"●  {text[:72]}")
            if total_n > 0:
                self.fetch_bar.setRange(0, 100)
                self.fetch_bar.setValue(percent)
            else:
                self.fetch_bar.setRange(0, 0)
            if self._run_total <= 0:
                self.progress_ring.setValue(percent)
                self.progress_bar.setValue(percent)

        self.after(0, apply)

    def _info_page(self, title: str, text: str) -> QWidget:
        page, layout = self._card(title, "help")
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)
        layout.addStretch(1)
        return page

    def _post_page(self) -> QWidget:
        saved = self._read_post_settings()
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        card, form = self._card("Đăng thước phim", "play")
        form.addWidget(QLabel(
            "Tool mở đúng màn Tải hàng loạt thước phim, thêm video, ghi mô tả và bấm Đăng ngay. "
            "Chrome của tool phải đang đăng nhập page đó."
        ))
        form.addWidget(self._field("Link page"))
        self.post_link_edit = QLineEdit(saved.get("link", ""))
        self.post_link_edit.setPlaceholderText(
            "Dán link Business Suite, ví dụ content_calendar?asset_id=..."
        )
        form.addWidget(self.post_link_edit)
        form.addWidget(self._field("Video"))
        folder_row = QHBoxLayout()
        self.post_folder_edit = QLineEdit(saved.get("folder", ""))
        self.post_folder_edit.setReadOnly(True)
        self.post_folder_edit.setPlaceholderText("Chưa chọn thư mục")
        pick = QPushButton("Chọn thư mục")
        pick.setObjectName("secondary")
        pick.clicked.connect(self._pick_post_folder)
        folder_row.addWidget(self.post_folder_edit, 1)
        folder_row.addWidget(pick)
        form.addLayout(folder_row)
        self.post_files = QListWidget()
        self.post_files.setMaximumHeight(140)
        form.addWidget(self.post_files)
        self.post_count = QLabel("Chưa có video")
        form.addWidget(self.post_count)
        form.addWidget(self._field("Mô tả"))
        self.post_caption = QTextEdit()
        self.post_caption.setPlaceholderText("Mô tả dùng chung. Để trống nếu video không cần chữ.")
        self.post_caption.setFixedHeight(88)
        self.post_caption.setPlainText(saved.get("caption", ""))
        form.addWidget(self.post_caption)
        self.post_sidecar = QCheckBox("Nếu có file .txt cùng tên video thì dùng mô tả trong file đó")
        self.post_sidecar.setChecked(bool(saved.get("sidecar", True)))
        self.post_sidecar.toggled.connect(lambda _checked=False: self._refresh_post_files())
        form.addWidget(self.post_sidecar)
        self.post_batch = QCheckBox("Gom một lượt, tối đa 50 video, rồi bấm Đăng một lần")
        self.post_batch.setChecked(bool(saved.get("batch", False)))
        form.addWidget(self.post_batch)
        gap_row = QHBoxLayout()
        gap_row.addWidget(QLabel("Nghỉ giữa các lần đăng (giây)"))
        self.post_gap = QSpinBox()
        self.post_gap.setRange(0, 600)
        self.post_gap.setValue(int(saved.get("gap", 8) or 0))
        gap_row.addWidget(self.post_gap)
        gap_row.addStretch(1)
        form.addLayout(gap_row)
        actions = QHBoxLayout()
        self._post_btn = QPushButton("Đăng lên Facebook")
        self._post_btn.setObjectName("accent")
        self._post_btn.clicked.connect(self._start_post)
        self._post_stop_btn = QPushButton("Dừng")
        self._post_stop_btn.setObjectName("secondary")
        self._post_stop_btn.setEnabled(False)
        self._post_stop_btn.clicked.connect(self._stop_post)
        actions.addWidget(self._post_btn)
        actions.addWidget(self._post_stop_btn)
        actions.addStretch(1)
        form.addLayout(actions)
        layout.addWidget(card)

        log_card, log_layout = self._card("Nhật ký đăng", "clock")
        self.post_log = QTextBrowser()
        self.post_log.setMinimumHeight(160)
        log_layout.addWidget(self.post_log)
        layout.addWidget(log_card, 1)
        self._refresh_post_files()
        return self._scroll(page)

    def _read_post_settings(self) -> dict:
        path = DATA_DIR / "post_settings.json"
        try:
            data = __import__("json").loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_post_settings(self) -> None:
        path = DATA_DIR / "post_settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "link": self.post_link_edit.text().strip(),
            "folder": self.post_folder_edit.text().strip(),
            "caption": self.post_caption.toPlainText(),
            "sidecar": self.post_sidecar.isChecked(),
            "batch": self.post_batch.isChecked(),
            "gap": self.post_gap.value(),
        }
        path.write_text(__import__("json").dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _pick_post_folder(self) -> None:
        current = self.post_folder_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục video", current)
        if not chosen:
            return
        self.post_folder_edit.setText(chosen)
        self._refresh_post_files()
        self._save_post_settings()

    def _refresh_post_files(self) -> None:
        self.post_files.clear()
        raw = self.post_folder_edit.text().strip()
        folder = Path(raw) if raw else None
        items = collect_videos(folder, "", self.post_sidecar.isChecked()) if folder is not None and folder.is_dir() else []
        for path, caption in items:
            note = " · có file mô tả" if caption else ""
            self.post_files.addItem(f"{path.name}{note}")
        if items:
            self.post_count.setText(f"{len(items)} video (mp4, mov, m4v)")
        else:
            self.post_count.setText("Chưa có video mp4, mov hoặc m4v trong thư mục này")

    def _append_post_log(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.post_log.append(f"{stamp}  {text}")
        self.side_status.setText(f"●  {text[:80]}")

    def _start_post(self) -> None:
        if self._posting:
            return
        if self._inbox_run or (self._worker and self._worker.is_alive()):
            QMessageBox.warning(self, "Đang chạy Inbox", "Hãy đợi Inbox xong rồi mới đăng bài.")
            return
        if self._account_thread and self._account_thread.is_alive():
            QMessageBox.warning(self, "Đang đổi tài khoản", "Hãy đăng nhập xong rồi mới đăng bài.")
            return
        self._refresh_post_files()
        asset_id = _page_id_from_link(self.post_link_edit.text())
        if not asset_id:
            QMessageBox.warning(
                self,
                "Thiếu link page",
                "Dán link Business Suite của page. Trên thanh địa chỉ có asset_id.",
            )
            return
        raw_folder = self.post_folder_edit.text().strip()
        folder = Path(raw_folder) if raw_folder else None
        items = []
        if folder is not None and folder.is_dir():
            items = collect_videos(folder, self.post_caption.toPlainText(), self.post_sidecar.isChecked())
        if not items:
            QMessageBox.warning(self, "Chưa có video", "Chọn thư mục có file mp4, mov hoặc m4v.")
            return
        self._save_post_settings()
        if self._chrome_hidden:
            self._toggle_chrome(True)
        self._posting = True
        self._post_stop = __import__("threading").Event()
        self._post_btn.setEnabled(False)
        self._post_stop_btn.setEnabled(True)
        self.post_log.clear()
        self._append_post_log(f"Chuẩn bị đăng {len(items)} video lên page {asset_id}.")
        batch = 50 if self.post_batch.isChecked() else 1
        gap = float(self.post_gap.value())
        thread = __import__("threading").Thread(
            target=self._post_work,
            args=(asset_id, items, batch, gap),
            daemon=True,
        )
        self._post_thread = thread
        thread.start()

    def _stop_post(self) -> None:
        if not self._posting:
            return
        self._post_stop.set()
        self._append_post_log("Sẽ dừng sau bài đang gửi.")
        self._post_stop_btn.setEnabled(False)

    def _post_work(self, asset_id: str, items: list, batch: int, gap: float) -> None:
        def log(text: str) -> None:
            self.after(0, lambda message=text: self._append_post_log(message))

        bot = self._post_bot if browser_alive(self._post_bot) else None
        if bot is None and browser_alive(self._account_bot):
            bot = self._account_bot
        try:
            self._post_bot = post_reels(
                asset_id,
                items,
                batch_size=batch,
                gap_sec=gap,
                log=log,
                stop=self._post_stop,
                bot=bot,
            )
        except Exception as exc:  # noqa: BLE001
            detail = str(exc).strip() or exc.__class__.__name__
            log(f"Lỗi: {detail}")
            shot = sorted(LOGS_DIR.glob("screenshots/post_error_*.png"))
            if shot:
                log(f"Ảnh màn hình: {shot[-1].name}")
        finally:
            def done() -> None:
                self._posting = False
                self._post_btn.setEnabled(True)
                self._post_stop_btn.setEnabled(False)

            self.after(0, done)

    def _show_page_index(self, index: int) -> None:
        headings = (
            ("Giai Đoạn Inbox", "Tự động cập nhật giai đoạn hội thoại trên Meta Business Suite"),
            ("Đăng bài", "Đăng thước phim lên page Facebook qua Meta Business Suite"),
            ("Lịch sử chạy", "Các lần chạy Inbox đã lưu"),
            ("Cấu hình", "Giao diện và cách chạy"),
            ("Hồ sơ trình duyệt", "Phiên Facebook trong browser_data"),
            ("Tiện ích", "Xuất bản chạy được"),
            ("Trợ giúp", "Các bước dùng tool"),
        )
        self._stack.setCurrentIndex(index)
        if 0 <= index < len(headings):
            self._heading.setText(headings[index][0])
            self._heading_sub.setText(headings[index][1])
        self._refresh_icons()
        if index == 1 and hasattr(self, "post_link_edit") and not self.post_link_edit.text().strip():
            self.post_link_edit.setText(self.link_edit.text().strip())
        if index == 2:
            self._load_history()

    def _load_history(self) -> None:
        self.history_list.clear()
        if not LOGS_DIR.exists():
            return
        files = sorted(LOGS_DIR.glob("results_*.csv"), key=lambda path: path.stat().st_mtime, reverse=True)
        for path in files[:30]:
            self.history_list.addItem(path.name)

    def _set_combo_text(self, box: QComboBox):
        def write(text: str) -> None:
            index = box.findText(text)
            if index >= 0:
                box.setCurrentIndex(index)

        return write

    def _set_excel(self, text: str) -> None:
        self.excel_edit.setText(text)
        self._show_excel_count()

    def _set_slots(self, text: str) -> None:
        try:
            self.slot_box.setValue(int(text))
        except ValueError:
            self.slot_box.setValue(1)

    def _set_date(self, widget: QDateEdit):
        def write(text: str) -> None:
            parsed = datetime.strptime(text, "%Y-%m-%d") if text else None
            if parsed:
                widget.setDate(parsed.date())

        return write

    def _show_saved_count(self, count: int, filename: str = "") -> None:
        self.fetch_count.setText(f"File có {count} khách")
        if filename:
            self.fetch_detail.setText(f"{filename} · {count} khách")

    def _prepare_date(self, widget: QDateEdit, day) -> None:
        widget.setCalendarPopup(True)
        widget.setDisplayFormat("dd/MM/yyyy")
        widget.setMinimumWidth(128)
        widget.setDate(day)
        calendar = widget.calendarWidget()
        calendar.setGridVisible(True)
        calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        calendar.setNavigationBarVisible(True)

    def _set_status(self, text: str) -> None:
        clean = (text or "Sẵn sàng").strip()
        short = clean if len(clean) <= 36 else clean[:34] + "…"
        self.run_state.setText(short)
        self.side_status.setText(f"●  {clean[:72]}")
        if not hasattr(self, "fetch_state"):
            return
        self.fetch_state.setText(short)
        if "không có tên" in clean.casefold():
            self.fetch_count.setText("0 khách")
        self.fetch_detail.setText(clean)
        if clean.startswith("Đang lấy"):
            self.fetch_bar.setRange(0, 0)
        elif clean.startswith("Đã lấy") or clean.startswith("File có"):
            self.fetch_bar.setRange(0, 100)
            self.fetch_bar.setValue(100)
        elif clean in {"Sẵn sàng", "Đã hủy", "Không có tên"} or clean.startswith("Lỗi"):
            self.fetch_bar.setRange(0, 100)
            self.fetch_bar.setValue(0)

    def _log_color(self, kind: str) -> str:
        dark = self._theme == "dark"
        if kind == "ok":
            return "#7DDE9A" if dark else "#067A32"
        if kind == "bad":
            return "#FF9AAB" if dark else "#C81E1E"
        if kind == "muted":
            return "#C5D0EA" if dark else "#4B5563"
        return "#E7EDFF" if dark else "#111111"

    def _ink(self, role: str) -> str:
        dark = self._theme == "dark"
        if role in ("on", "action"):
            return "#FFFFFF"
        if role == "glyph":
            return "#E7EDFF" if dark else "#111111"
        return "#FFFFFF" if not dark else "#F4F7FF"

    def _refresh_icons(self) -> None:
        for button, kind in self._nav_buttons:
            color = self._ink("on") if button.isChecked() else self._ink("glyph")
            button.setIcon(make_icon(kind, color))
        for mark, kind in self._glyphs:
            mark.setPixmap(make_icon(kind, self._ink("glyph")).pixmap(18, 18))
        action = self._ink("action")
        self._shops_btn.setIcon(make_icon("refresh", action))
        self._eye_btn.setIcon(make_icon("eye", action))
        self._save_btn.setIcon(make_icon("save", action))
        self._save_log_btn.setIcon(make_icon("save", action))
        self._run_btn.setIcon(make_icon("play", "#FFFFFF"))

    def _apply_theme(self, mode: str, persist: bool = True) -> None:
        self._theme = "dark" if mode == "dark" else "light"
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(load_theme(self._theme))
        surface = "#101522" if self._theme == "dark" else "#FFFFFF"
        for area in self._scrolls:
            view = area.viewport()
            view.setStyleSheet("")
            palette = view.palette()
            palette.setColor(QPalette.ColorRole.Window, QColor(surface))
            view.setPalette(palette)
            view.setAutoFillBackground(True)
        self.progress_ring.setTheme(self._theme)
        self._refresh_icons()
        if persist:
            path = DATA_DIR / "ui_theme.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                __import__("json").dumps({"mode": self._theme}, ensure_ascii=False),
                encoding="utf-8",
            )
        if hasattr(self, "log_view"):
            self._paint(False)

    def _toggle_key(self) -> None:
        hidden = self.api_edit.echoMode() == QLineEdit.Password
        self.api_edit.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)

    def _open_page_link(self) -> None:
        link = self.link_edit.text().strip()
        if link:
            QDesktopServices.openUrl(QUrl(link if link.startswith("http") else f"https://{link}"))

    def _show_excel_count(self) -> None:
        path = Path(self.excel_edit.text().strip())
        if not path.is_file():
            self._mark_meta("muted", "Chưa chọn file")
            return
        token = time.time()
        self._excel_token = token
        self._mark_meta("muted", f"Đang đọc {path.name}… 0%")
        self.load_label.setText(f"Đang đọc {path.name}… 0%")

        def work() -> None:
            try:
                rows = read_customers(path, on_progress=lambda done, total: self._excel_progress(token, path.name, done, total))
            except ExcelReadError as exc:
                self.after(0, lambda: self._finish_excel_meta(token, "fileError", f"{path.name}: {exc}"))
                return
            self.after(0, lambda: self._finish_excel_meta(
                token, "fileReady", f"✓  File có {len(rows)} khách · {path.name}"
            ))

        __import__("threading").Thread(target=work, daemon=True).start()

    def _excel_progress(self, token: float, name: str, done: int, total: int) -> None:
        if self._excel_token != token:
            return
        total_n = int(total or 0)
        percent = min(100, int(done * 100 / total_n)) if total_n else 0
        scope = f"{done}/{total_n}" if total_n else str(done)
        text = f"Đang đọc {name}… {percent}% ({scope} dòng)"

        def apply(text=text, percent=percent) -> None:
            if self._excel_token != token:
                return
            self._mark_meta("muted", text)
            self.load_label.setText(text)
            if self._run_total <= 0:
                self.progress_ring.setValue(percent)
                self.progress_bar.setValue(percent)

        self.after(0, apply)

    def _finish_excel_meta(self, token: float, name: str, text: str) -> None:
        if self._excel_token != token:
            return
        self._mark_meta(name, text)
        self.load_label.setText("" if name == "fileError" else text)
        if name == "fileReady" and hasattr(self, "fetch_count"):
            self.fetch_count.setText(text.replace("✓  ", ""))
        if name == "fileReady" and self._run_total <= 0:
            self.progress_ring.setValue(100)
            self.progress_bar.setValue(100)

    def _mark_meta(self, name: str, text: str) -> None:
        self.excel_meta.setText(text)
        self.excel_meta.setObjectName(name)
        self.excel_meta.style().unpolish(self.excel_meta)
        self.excel_meta.style().polish(self.excel_meta)

    def _toggle_dates(self) -> None:
        custom = self.range_box.currentText() == "Tùy chọn"
        self.start_date.setEnabled(custom)
        self.end_date.setEnabled(custom)
        if custom:
            self.date_hint.setText("Bấm ô Từ hoặc Đến để mở lịch và chọn ngày.")
            return
        mode = next((code for label, code in RANGES if label == self.range_box.currentText()), "1m")
        start, end = _range_dates(mode, "", "")
        if not start or not end:
            self.date_hint.setText("Tất cả: lấy không giới hạn ngày.")
            return
        self._show_range(start, end)
        self.date_hint.setText(
            "Khoảng này tự tính theo mốc đã chọn. Chọn Tùy chọn nếu muốn sửa Từ và Đến."
        )

    def _show_range(self, start: str, end: str) -> None:
        self.start_date.blockSignals(True)
        self.end_date.blockSignals(True)
        self.start_date.setDate(datetime.strptime(start, "%Y-%m-%d").date())
        self.end_date.setDate(datetime.strptime(end, "%Y-%m-%d").date())
        self.start_date.blockSignals(False)
        self.end_date.blockSignals(False)

    def _selected_page(self) -> dict | None:
        shop = self._selected_shop()
        if shop is None:
            return None
        index = self.page_box.currentIndex()
        pages = shop["pages"]
        if index < 0 or index >= len(pages):
            return None
        return pages[index]

    def _fill_pages(self) -> None:
        shop = self._selected_shop()
        pages = shop["pages"] if shop else []
        self.page_box.blockSignals(True)
        self.page_box.clear()
        for page in pages:
            self.page_box.addItem(page["name"])
        saved = __import__("store").load_settings().get("page_id", "")
        index = next((i for i, page in enumerate(pages) if page["id"] == saved), 0 if pages else -1)
        if index >= 0:
            self.page_box.setCurrentIndex(index)
        self.page_box.blockSignals(False)
        connected = bool(self._shops)
        self.link_badge.setText("Đã kết nối" if connected else "Chưa kết nối")
        self.link_badge.setObjectName("successBadge" if connected else "warningBadge")
        self.link_badge.style().unpolish(self.link_badge)
        self.link_badge.style().polish(self.link_badge)
        self._on_page_pick()

    def _busy(self, running: bool) -> None:
        for widget in (
            self._run_btn, self._shops_btn, self._save_btn,
            self._check_btn, self.shop_box, self.page_box,
            self.link_edit, self.speed_box, self.slot_box, self.range_box, self.stage_box,
            self.start_date, self.end_date,
        ):
            widget.setEnabled(not running)
        self._stop_btn.setEnabled(running)
        self._pause_btn.setEnabled(running)
        if not running:
            self._pause.clear()
            self._pause_btn.setText("Tạm dừng")
            self._toggle_dates()

    def _note(self, text: str, tag: str = "") -> None:
        self._feed.append(("note", text.rstrip(), tag, datetime.now().strftime("%H:%M:%S")))
        self._paint()

    def _paint(self, follow: bool = True) -> None:
        detail = self.show_detail.isChecked()
        chunks: list[str] = []
        for item in self._feed:
            kind = item[0]
            if kind == "note":
                if not detail:
                    continue
                stamp = item[3] if len(item) > 3 else ""
                color = self._log_color("bad" if item[2] == "bad" else "text")
                chunks.append(
                    f"<div style='color:{color}'>{stamp}  {html.escape(item[1])}</div>"
                )
            elif kind == "live" and detail:
                for line in self._live.get(item[1], []):
                    chunks.append(f"<div style='color:{self._log_color('muted')}'>{html.escape(line)}</div>")
            elif kind == "done":
                number, text, tag = item[1], item[2], item[3]
                color = self._log_color("ok" if tag == "ok" else "bad")
                stamp = self._times.get(number, "")
                chunks.append(
                    f"<div><a href='row:{html.escape(number)}' style='color:{color};text-decoration:none'>"
                    f"{stamp}  {html.escape(text)}</a></div>"
                )
                if detail and number in self._open_rows:
                    for line in self._steps.get(number, []):
                        chunks.append(f"<div style='color:{color}'>&nbsp;&nbsp;&nbsp;&nbsp;{html.escape(line)}</div>")
        if not chunks:
            chunks.append(f"<div style='color:{self._log_color('muted')}'>Chưa có dòng nào.</div>")
        self.log_view.setHtml("".join(chunks))
        if follow:
            self.log_view.moveCursor(QTextCursor.End)
        self._paint_stats()

    def _toggle_anchor(self, url: QUrl) -> None:
        number = url.toString().split("row:", 1)[-1]
        if number in self._open_rows:
            self._open_rows.discard(number)
        else:
            self._open_rows.add(number)
        self._paint(False)

    def _drain_log(self) -> None:
        try:
            while True:
                self._log_buf += self._log_queue.get_nowait()
        except __import__("queue").Empty:
            pass
        while "\n" in self._log_buf:
            line, self._log_buf = self._log_buf.split("\n", 1)
            self._take_line(line)
        if self._dirty:
            self._paint()
            self._dirty = False

    def _take_line(self, line: str) -> None:
        before = len(self._feed)
        InboxApp._take_line(self, line)
        stamp = datetime.now().strftime("%H:%M:%S")
        if len(self._feed) > before and self._feed[-1][0] == "note":
            item = self._feed[-1]
            self._feed[-1] = (item[0], item[1], item[2], stamp)
        if line.startswith("@@END|"):
            number = line.split("|", 2)[1] if "|" in line else ""
            self._times[number] = stamp
        self._track(line)

    def _track(self, line: str) -> None:
        if line.startswith("@@BEGIN|"):
            parts = line.split("|", 3)
            number = parts[1] if len(parts) > 1 else ""
            name = parts[3] if len(parts) > 3 else ""
            lane = self._free_lane()
            self._lane_by_number[number] = lane
            state = self._lane_state[lane]
            state["status"] = "Đang xử lý"
            state["name"] = name
            state["step"] = "Đang mở hội thoại"
            self._paint_lanes()
        elif line.startswith("@@LOG|"):
            parts = line.split("|", 2)
            number = parts[1] if len(parts) > 1 else ""
            text = parts[2] if len(parts) > 2 else ""
            lane = self._lane_by_number.get(number)
            if lane is None or lane >= len(self._lane_state):
                return
            lowered = text.casefold()
            if any(word in lowered for word in ("captcha", "checkpoint", "xác minh", "người máy")):
                self._lane_state[lane]["status"] = "Chờ xác minh"
                self._lane_state[lane]["step"] = "Đang chờ bạn xác minh"
            else:
                self._lane_state[lane]["step"] = text[:90]
            self._paint_lanes()
        elif line.startswith("@@END|"):
            parts = line.split("|", 4)
            number = parts[1] if len(parts) > 1 else ""
            kind = parts[3] if len(parts) > 3 else "bad"
            label = parts[4] if len(parts) > 4 else "Chưa hoàn thành"
            lane = self._lane_by_number.get(number)
            if lane is not None and lane < len(self._lane_state):
                self._lane_state[lane]["status"] = "Hoàn thành" if kind == "ok" else "Chưa hoàn thành"
                self._lane_state[lane]["step"] = label
                self._lane_state[lane]["done"] = int(self._lane_state[lane].get("done", 0)) + 1
            self._paint_lanes()
        elif line.startswith("@@PROGRESS|"):
            parts = line.split("|", 3)
            try:
                self._run_done = int(parts[1])
                self._run_total = int(parts[2])
            except (ValueError, IndexError):
                return
            self._paint_progress()

    def _free_lane(self) -> int:
        if not self._lane_state:
            self._lane_state = [{"status": "Chờ", "name": "—", "step": "Sẵn sàng", "done": 0}]
        for index, lane in enumerate(self._lane_state):
            if lane["status"] not in ("Đang xử lý", "Chờ xác minh"):
                return index
        return 0

    def _paint_lanes(self) -> None:
        rows = self._lane_state or [{"status": "Chờ", "name": "—", "step": "Bấm chạy để bắt đầu", "done": 0}]
        share = math.ceil(self._run_total / len(rows)) if self._run_total else 0
        self.lane_table.setRowCount(len(rows))
        names = {
            "Hoàn thành": "workerActive",
            "Đang xử lý": "workerActive",
            "Chờ xác minh": "workerWaiting",
            "Chưa hoàn thành": "workerError",
            "Chờ": "workerIdle",
        }
        for index, lane in enumerate(rows):
            progress = f"{lane.get('done', 0)}/{share}" if share else str(lane.get("done", 0))
            values = (f"Luồng {index + 1}", lane["name"], progress, lane["step"])
            self.lane_table.setItem(index, 0, QTableWidgetItem(values[0]))
            badge = QLabel(lane["status"])
            badge.setObjectName(names.get(lane["status"], "workerIdle"))
            self.lane_table.setCellWidget(index, 1, badge)
            for column, value in enumerate(values[1:], start=2):
                self.lane_table.setItem(index, column, QTableWidgetItem(value))

    def _paint_progress(self) -> None:
        total = self._run_total
        done = self._run_done
        percent = int(done * 100 / total) if total else 0
        self.progress_ring.setValue(percent)
        self.progress_bar.setValue(percent)
        self.count_label.setText(f"{done} / {total} khách")
        if total:
            self.load_label.setText("")
        self._paint_stats()

    def _paint_stats(self) -> None:
        ok = sum(1 for item in self._feed if item[0] == "done" and item[3] == "ok")
        bad = sum(1 for item in self._feed if item[0] == "done" and item[3] == "bad")
        running = sum(1 for item in self._feed if item[0] == "live")
        self.total_label.setText(str(self._run_total))
        self.ok_label.setText(str(ok))
        self.running_label.setText(str(running))
        self.bad_label.setText(str(bad))

    def _tick(self) -> None:
        if not self._inbox_run or not self._run_started:
            return
        elapsed = time.time() - self._run_started
        self.elapsed_label.setText(f"Thời gian: {_fmt_duration(elapsed)}")
        waiting = any(lane["status"] == "Chờ xác minh" for lane in self._lane_state)
        if waiting:
            self.remain_label.setText("Còn lại: đang chờ xác minh")
            return
        if self._run_done <= 0 or self._run_total <= 0:
            self.remain_label.setText("Còn lại: đang tính...")
            return
        workers = max(1, min(self._slot_count, max(self._run_total - self._run_done, 1)))
        remain = (self._run_total - self._run_done) * (elapsed / self._run_done) / workers
        self.remain_label.setText(f"Còn lại: ~{_fmt_duration(remain)}")

    def _arm_run(self, page_id: str) -> None:
        InboxApp._arm_run(self, page_id)
        self._run_started = time.time()
        self._run_done = 0
        self._run_total = 0
        count = max(1, int(self._slot_count))
        self._lane_by_number = {}
        self._lane_state = [
            {"status": "Chờ", "name": "—", "step": "Sẵn sàng", "done": 0}
            for _ in range(count)
        ]
        self.elapsed_label.setText("Thời gian: 00:00:00")
        self.remain_label.setText("Còn lại: đang tính...")
        self._paint_lanes()
        self._paint_progress()

    def _save_log(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        chosen, _filter = QFileDialog.getSaveFileName(
            self, "Lưu nhật ký", str(LOGS_DIR / f"nhat_ky_{stamp}.txt"), "Text (*.txt)"
        )
        if not chosen:
            return
        lines = []
        for item in self._feed:
            if item[0] == "note":
                lines.append(item[1])
            elif item[0] == "done":
                lines.append(item[2])
                for step in self._steps.get(item[1], []):
                    lines.append(f"    {step}")
        Path(chosen).write_text("\n".join(lines), encoding="utf-8")
        self._note(f"Đã lưu nhật ký: {chosen}")

    def _clear_log(self) -> None:
        self._feed.clear()
        self._live.clear()
        self._steps.clear()
        self._open_rows.clear()
        self._times.clear()
        self._paint()

    def _pick_excel(self) -> None:
        InboxApp._pick_excel(self)
        self._show_excel_count()

    def _offer_leftover(self, remaining: list[tuple[str, str]], failed: list[tuple[str, str, str]]) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if remaining:
            answer = QMessageBox.question(
                self,
                "Dừng hẳn",
                f"Có {len(remaining)} tên chưa chạy. Lưu file Excel không?",
            )
            if answer != QMessageBox.Yes:
                self._note("Không lưu tên chưa chạy.")
            else:
                chosen, _filter = QFileDialog.getSaveFileName(
                    self,
                    "Lưu tên chưa chạy",
                    str(DATA_DIR / f"chay_tiep_{stamp}.xlsx"),
                    "Excel (*.xlsx)",
                )
                if chosen:
                    self._write_pair(Path(chosen), remaining)
                    self._excel.set(chosen)
                    self._note(f"Đã lưu {len(remaining)} tên chưa chạy: {chosen}")
        if failed:
            answer = QMessageBox.question(
                self,
                "Dừng hẳn",
                f"Có {len(failed)} tên chưa hoàn thành. Lưu file Excel không?",
            )
            if answer != QMessageBox.Yes:
                self._note("Không lưu tên chưa hoàn thành.", "bad")
            else:
                chosen, _filter = QFileDialog.getSaveFileName(
                    self,
                    "Lưu tên chưa hoàn thành",
                    str(DATA_DIR / f"ten_loi_{stamp}.xlsx"),
                    "Excel (*.xlsx)",
                )
                if chosen:
                    self._write_failed(Path(chosen), failed)
                    self._note(f"Đã lưu {len(failed)} tên chưa hoàn thành: {chosen}", "bad")

    def closeEvent(self, event) -> None:
        if self._allow_close:
            self._account_stop.set()
            event.accept()
            return
        if self._posting:
            answer = QMessageBox.question(
                self,
                "Đang đăng bài",
                "Đóng cửa sổ sẽ dừng sau bài đang gửi.",
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self._post_stop.set()
            self._account_stop.set()
            event.accept()
            return
        if self._worker and self._worker.is_alive():
            if self._inbox_run:
                answer = QMessageBox.question(
                    self,
                    "Đang chạy",
                    "Dừng sau tên đang chạy, rồi lưu file tên chưa chạy?",
                )
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return
                self._pause.clear()
                self._stop.set()
                self._status.set("Sẽ dừng sau tên này")
                self._quit_when_idle = True
                event.ignore()
                return
            answer = QMessageBox.question(self, "Đang chạy", "Tool đang bận. Đóng cửa sổ sẽ dừng giữa chừng.")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        self._account_stop.set()
        event.accept()

    def destroy(self) -> None:
        self._allow_close = True
        self.close()


for _name in (
    "_start", "_request_stop", "_selected_shop", "_selected_page_id", "_require_page",
    "_show_page", "_on_page_pick", "_load_shops", "_load_shops_work", "_fetch_and_run",
    "_fetch_names", "_fetch_work", "_write_sheet", "_save_names", "_run", "_finish_worker",
    "_check_machine", "_prepare_slots", "_account_blocks_run", "_switch_account",
    "_account_work", "_open_account_browser", "_account_open_failed", "_apply_account_label",
    "_new_bot", "_execute", "_run_one_by_one", "_run_pool", "_wait_offer", "_request_pause", "_wait_if_paused", "_mark_pause",
    "_write_pair", "_write_failed", "_export_exe", "_run_command", "_build_exe",
):
    setattr(V9Window, _name, getattr(InboxApp, _name))


def _block_if_posting(self) -> bool:
    if not getattr(self, "_posting", False):
        return False
    QMessageBox.warning(
        self,
        "Đang đăng bài",
        "Hãy đợi đăng thước phim xong, hoặc bấm Dừng, rồi mới chạy Inbox.",
    )
    return True


_inbox_start = V9Window._start
_inbox_fetch = V9Window._fetch_and_run


def _start_while_posting(self, *args, **kwargs):
    if _block_if_posting(self):
        return None
    return _inbox_start(self, *args, **kwargs)


def _fetch_while_posting(self, *args, **kwargs):
    if _block_if_posting(self):
        return None
    return _inbox_fetch(self, *args, **kwargs)


V9Window._start = _start_while_posting
V9Window._fetch_and_run = _fetch_while_posting


def main() -> None:
    app = QApplication([])
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    window = V9Window()
    window.show()
    app.exec()


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    main()
