"""Cửa sổ app: chọn Excel, chạy Inbox, xuất file exe."""

from __future__ import annotations

import calendar
import json
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

if getattr(sys, "frozen", False):
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path(sys.executable).resolve().parent / "ms-playwright"),
    )
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = sys.stdout

from config import DATA_DIR, DEFAULT_DELAY_MAX, DEFAULT_DELAY_MIN, DEFAULT_EXCEL, LOGS_DIR, USER_DATA_DIR
from connections import inbox_url_for
from excel_reader import ExcelReadError, read_customers
from main import create_log_writer, log_result
from meta_inbox import MetaInboxAutomation
from parallel_inbox import machine_slots, prepare_profile_copies, start_slots
from openpyxl import Workbook
from pancake_client import ORDER_STATUSES, PancakeError, fetch_orders, list_shops
import store

ROOT = Path(__file__).resolve().parent
RANGES = (
    ("1 tháng", "1m"),
    ("7 ngày", "7d"),
    ("3 tháng", "3m"),
    ("6 tháng", "6m"),
    ("Tất cả", "all"),
    ("Tùy chọn", "custom"),
)
STAGES = ("Đủ tiêu chuẩn", "Không đủ tiêu chuẩn", "Tiếp nhận", "Đã chuyển đổi")


def _shift_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def _range_dates(mode: str, start: str, end: str) -> tuple[str, str]:
    if mode == "all":
        return "", ""
    if mode == "custom":
        return start.strip(), end.strip()
    today = date.today()
    months = {"1m": -1, "3m": -3, "6m": -6}
    if mode == "7d":
        start_day = today - timedelta(days=6)
    else:
        start_day = _shift_months(today, months.get(mode, -1))
    return start_day.isoformat(), today.isoformat()


def _page_id_from_link(text: str) -> str:
    raw = text.strip()
    if not raw:
        return ""
    if raw.isdigit():
        return raw
    match = re.search(r"[?&]asset_id=(\d+)", raw)
    if match:
        return match.group(1)
    match = re.search(r"(\d{6,20})", raw)
    return match.group(1) if match else ""


def _needs_chromium(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "executable doesn't exist" in text or "playwright install" in text


def _profile_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "processsingleton" in text or "profile is already in use" in text or "singletonlock" in text


def _saved_account_label() -> str:
    path = DATA_DIR / "facebook_account.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "Chưa đăng nhập"
    name = str(data.get("name") or "").strip()
    return f"Đang dùng: {name}" if name else "Chưa đăng nhập"


def _save_account_name(name: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / "facebook_account.json"
    path.write_text(json.dumps({"name": name}, ensure_ascii=False), encoding="utf-8")


def _install_chromium() -> None:
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    node, cli = compute_driver_executable()
    subprocess.run([node, cli, "install", "chromium"], check=True, env=get_driver_env())


class _IndexingWriter:
    """Gửi log theo dòng. Dòng của tên đang chạy được gắn số để thu gọn đúng tên đó."""

    def __init__(self, sink: queue.Queue[str], holder: list[str]) -> None:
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
        current = self._holder[0]
        if current and not line.startswith("@@"):
            self._sink.put(f"@@LOG|{current}|{line}\n")
        else:
            self._sink.put(line + "\n")


class _LogWriter:
    def __init__(self, sink: queue.Queue[str]) -> None:
        self._sink = sink

    def write(self, text: str) -> int:
        if text:
            self._sink.put(text)
        return len(text)

    def flush(self) -> None:
        return None


class InboxApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Giai đoạn Inbox")
        self.geometry("1100x760")
        self.minsize(980, 640)
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._worker: threading.Thread | None = None
        self._shops: list[dict] = []
        self._fast_run = False
        self._inbox_run = False
        self._quit_when_idle = False
        self._log_buf = ""
        self._log_index = [""]
        self._feed: list = []
        self._live: dict[str, list[str]] = {}
        self._steps: dict[str, list[str]] = {}
        self._open_rows: set[str] = set()
        self._dirty = False
        self._account_thread: threading.Thread | None = None
        self._account_stop = threading.Event()
        self._account_focus = threading.Event()
        self._account_bot: MetaInboxAutomation | None = None
        self._slots = tk.IntVar(value=1)
        self._slot_count = 1
        self._machine_limit: int | None = None
        self._machine_text = tk.StringVar(
            value="Bấm Kiểm tra máy để xem nên mở bao nhiêu luồng. Số bạn chọn vẫn được chạy."
        )
        self._excel = tk.StringVar(value=str(DEFAULT_EXCEL if DEFAULT_EXCEL.exists() else ""))
        self._status = tk.StringVar(value="Sẵn sàng")
        self._api = tk.StringVar()
        self._shop = tk.StringVar()
        self._page = tk.StringVar()
        self._page_now = tk.StringVar(value="Chưa chọn page. Tải shop, rồi bấm page sẽ chạy.")
        self._page_link = tk.StringVar()
        self._speed = tk.StringVar(value="Thường")
        self._count = tk.StringVar(value="0 / 0")
        self._run_line = tk.StringVar(value="Chưa chạy")
        self._range = tk.StringVar(value="1 tháng")
        self._start_date = tk.StringVar()
        self._end_date = tk.StringVar()
        self._stage = tk.StringVar(value="Đủ tiêu chuẩn")
        self._status_vars = {code: tk.BooleanVar(value=code == 1) for code in ORDER_STATUSES}
        self._build()
        self.after(120, self._drain_log)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build(self) -> None:
        head = ttk.Frame(self)
        head.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Label(head, text="Giai đoạn Inbox", font=("Segoe UI", 16)).pack(side="left")
        account_bar = ttk.Frame(head)
        account_bar.pack(side="right")
        self._account_name = tk.StringVar(value=_saved_account_label())
        ttk.Label(account_bar, textvariable=self._account_name).pack(side="left", padx=(0, 8))
        self._account_btn = ttk.Button(account_bar, text="Đổi tài khoản", command=self._switch_account)
        self._account_btn.pack(side="left")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        left = ttk.Frame(body, width=360)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)

        pancake = ttk.LabelFrame(left, text="Kết nối Pancake")
        pancake.pack(fill="x", pady=(0, 8))
        key_row = ttk.Frame(pancake)
        key_row.pack(fill="x", padx=8, pady=6)
        ttk.Label(key_row, text="API key").pack(anchor="w")
        key_line = ttk.Frame(pancake)
        key_line.pack(fill="x", padx=8)
        ttk.Entry(key_line, textvariable=self._api, show="*").pack(side="left", fill="x", expand=True)
        self._shops_btn = ttk.Button(key_line, text="Tải shop", command=self._load_shops)
        self._shops_btn.pack(side="left", padx=(8, 0))

        shop_row = ttk.Frame(pancake)
        shop_row.pack(fill="x", padx=8, pady=6)
        ttk.Label(shop_row, text="Shop").pack(anchor="w")
        self._shop_box = ttk.Combobox(shop_row, textvariable=self._shop, state="readonly")
        self._shop_box.pack(fill="x", pady=(2, 0))
        self._shop_box.bind("<<ComboboxSelected>>", lambda _event: self._fill_pages())

        ttk.Label(pancake, text="Page cần chạy").pack(anchor="w", padx=8)
        list_row = ttk.Frame(pancake)
        list_row.pack(fill="x", padx=8, pady=4)
        self._page_list = tk.Listbox(list_row, height=7, exportselection=False, activestyle="dotbox")
        page_scroll = ttk.Scrollbar(list_row, command=self._page_list.yview)
        self._page_list.configure(yscrollcommand=page_scroll.set)
        self._page_list.pack(side="left", fill="x", expand=True)
        page_scroll.pack(side="right", fill="y")
        self._page_list.bind("<<ListboxSelect>>", self._on_page_pick)
        ttk.Label(pancake, textvariable=self._page_now).pack(anchor="w", padx=8, pady=(0, 6))

        excel_box = ttk.LabelFrame(left, text="Chạy từ Excel")
        excel_box.pack(fill="x")
        file_row = ttk.Frame(excel_box)
        file_row.pack(fill="x", padx=8, pady=6)
        ttk.Entry(file_row, textvariable=self._excel).pack(side="left", fill="x", expand=True)
        ttk.Button(file_row, text="Chọn file", command=self._pick_excel).pack(side="left", padx=(8, 0))
        link_row = ttk.Frame(excel_box)
        link_row.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(link_row, text="Link page").pack(anchor="w")
        self._link_entry = ttk.Entry(link_row, textvariable=self._page_link)
        self._link_entry.pack(fill="x", pady=(2, 0))
        self._run_btn = ttk.Button(excel_box, text="Chạy file Excel", command=self._start)
        self._run_btn.pack(fill="x", padx=8, pady=(0, 8))

        setup = ttk.LabelFrame(right, text="Thiết lập xử lý")
        setup.pack(fill="x")
        filter_row = ttk.Frame(setup)
        filter_row.pack(fill="x", padx=8, pady=6)
        ttk.Label(filter_row, text="Thời gian").pack(side="left")
        range_box = ttk.Combobox(
            filter_row,
            textvariable=self._range,
            state="readonly",
            width=12,
            values=[label for label, _mode in RANGES],
        )
        range_box.pack(side="left", padx=(6, 12))
        range_box.bind("<<ComboboxSelected>>", lambda _event: self._toggle_dates())
        ttk.Label(filter_row, text="Từ").pack(side="left")
        self._start_entry = ttk.Entry(filter_row, textvariable=self._start_date, width=12)
        self._start_entry.pack(side="left", padx=(6, 8))
        ttk.Label(filter_row, text="Đến").pack(side="left")
        self._end_entry = ttk.Entry(filter_row, textvariable=self._end_date, width=12)
        self._end_entry.pack(side="left", padx=(6, 0))

        stage_row = ttk.Frame(setup)
        stage_row.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(stage_row, text="Giai đoạn").pack(side="left")
        ttk.Combobox(
            stage_row,
            textvariable=self._stage,
            state="readonly",
            width=22,
            values=STAGES,
        ).pack(side="left", padx=(6, 16))
        ttk.Label(stage_row, text="Tốc độ").pack(side="left")
        self._speed_box = ttk.Combobox(
            stage_row,
            textvariable=self._speed,
            state="readonly",
            width=12,
            values=("Thường", "Nhanh"),
        )
        self._speed_box.pack(side="left", padx=(6, 0))
        lane_row = ttk.Frame(setup)
        lane_row.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(lane_row, text="Số luồng").pack(side="left")
        self._slot_box = ttk.Spinbox(lane_row, from_=1, to=20, textvariable=self._slots, width=5)
        self._slot_box.pack(side="left", padx=(6, 8))
        self._check_btn = ttk.Button(lane_row, text="Kiểm tra máy", command=self._check_machine)
        self._check_btn.pack(side="left")
        ttk.Label(setup, textvariable=self._machine_text, wraplength=520).pack(anchor="w", padx=8, pady=(0, 6))
        self._toggle_dates()

        checks = ttk.Frame(setup)
        checks.pack(fill="x", padx=8)
        ttk.Label(checks, text="Trạng thái đơn").grid(row=0, column=0, columnspan=4, sticky="w")
        for index, (code, label) in enumerate(ORDER_STATUSES.items()):
            ttk.Checkbutton(checks, text=label, variable=self._status_vars[code]).grid(
                row=1 + index // 4, column=index % 4, sticky="w", padx=4, pady=1
            )

        fetch_row = ttk.Frame(setup)
        fetch_row.pack(fill="x", padx=8, pady=8)
        self._fetch_btn = ttk.Button(fetch_row, text="Lấy tên và chạy", command=self._fetch_and_run)
        self._fetch_btn.pack(side="left")
        self._save_btn = ttk.Button(fetch_row, text="Chỉ lưu Excel", command=self._fetch_names)
        self._save_btn.pack(side="left", padx=(8, 0))

        progress = ttk.LabelFrame(right, text="Tiến trình")
        progress.pack(fill="x", pady=8)
        top = ttk.Frame(progress)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, textvariable=self._count, font=("Segoe UI", 16)).pack(side="left")
        ttk.Label(top, textvariable=self._status).pack(side="left", padx=8)
        self._stop_btn = ttk.Button(top, text="Dừng", command=self._request_stop, state="disabled")
        self._stop_btn.pack(side="right")
        ttk.Label(progress, textvariable=self._run_line).pack(anchor="w", padx=8, pady=(0, 6))

        log_frame = ttk.LabelFrame(right, text="Nhật ký")
        log_frame.pack(fill="both", expand=True)
        self._log = tk.Text(log_frame, wrap="word", height=16, font=("Segoe UI", 10), borderwidth=0)
        scroll = ttk.Scrollbar(log_frame, command=self._log.yview)
        self._log.configure(yscrollcommand=scroll.set)
        self._log.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        scroll.pack(side="right", fill="y", pady=6, padx=(0, 4))
        self._log.tag_configure("ok", foreground="#1b7f3a")
        self._log.tag_configure("bad", foreground="#c0392b")
        self._log.tag_configure("expand")
        self._log.tag_bind("expand", "<Button-1>", self._toggle_row)
        self._log.tag_bind("expand", "<Enter>", lambda _event: self._log.configure(cursor="hand2"))
        self._log.tag_bind("expand", "<Leave>", lambda _event: self._log.configure(cursor=""))
        self._note("Sẵn sàng. Chọn page hoặc dán Link page, rồi bấm chạy. Bấm một dòng kết quả để xem các bước.")

    def _note(self, text: str, tag: str = "") -> None:
        self._feed.append(("note", text.rstrip(), tag))
        self._paint()

    def _paint(self, follow: bool = True) -> None:
        self._log.delete("1.0", "end")
        for item in self._feed:
            kind = item[0]
            if kind == "note":
                self._log.insert("end", item[1] + "\n", item[2])
            elif kind == "live":
                for line in self._live.get(item[1], []):
                    self._log.insert("end", line + "\n")
            elif kind == "done":
                number, text, tag = item[1], item[2], item[3]
                self._log.insert("end", text + "\n", (tag, "expand", f"row-{number}"))
                if number in self._open_rows:
                    for line in self._steps.get(number, []):
                        self._log.insert("end", f"    {line}\n", tag)
        if follow:
            self._log.see("end")

    def _toggle_row(self, event: tk.Event) -> str:
        index = self._log.index(f"@{event.x},{event.y}")
        number = ""
        for tag in self._log.tag_names(index):
            if tag.startswith("row-"):
                number = tag[4:]
        if not number:
            return ""
        if number in self._open_rows:
            self._open_rows.discard(number)
        else:
            self._open_rows.add(number)
        self._paint(follow=False)
        return "break"

    def _drain_log(self) -> None:
        try:
            while True:
                self._log_buf += self._log_queue.get_nowait()
        except queue.Empty:
            pass
        while "\n" in self._log_buf:
            line, self._log_buf = self._log_buf.split("\n", 1)
            self._take_line(line)
        if self._dirty:
            self._paint()
            self._dirty = False
        self.after(120, self._drain_log)

    def _take_line(self, line: str) -> None:
        if line.startswith("@@BEGIN|"):
            parts = line.split("|", 3)
            number = parts[1] if len(parts) > 1 else ""
            name = parts[3] if len(parts) > 3 else ""
            self._live[number] = [f"Đang chạy {number}. {name}"]
            self._feed.append(("live", number))
            self._dirty = True
            return
        if line.startswith("@@LOG|"):
            parts = line.split("|", 2)
            number = parts[1] if len(parts) > 1 else ""
            text = parts[2] if len(parts) > 2 else ""
            if any(item[0] == "done" and item[1] == number for item in self._feed):
                self._steps.setdefault(number, []).append(text)
            else:
                self._live.setdefault(number, []).append(text)
            self._dirty = True
            return
        if line.startswith("@@END|"):
            parts = line.split("|", 4)
            number = parts[1] if len(parts) > 1 else ""
            name = parts[2] if len(parts) > 2 else ""
            kind = parts[3] if len(parts) > 3 else "bad"
            label = parts[4] if len(parts) > 4 else "Chưa hoàn thành"
            steps = list(self._live.pop(number, []))
            if not steps:
                steps = ["Không có thêm diễn biến."]
            self._steps[number] = steps
            self._feed = [item for item in self._feed if not (item[0] == "live" and item[1] == number)]
            tag = "ok" if kind == "ok" else "bad"
            self._feed.append(("done", number, f"{number}. {name} — {label}", tag))
            self._dirty = True
            return
        if line.startswith("@@PROGRESS|"):
            parts = line.split("|", 3)
            done = parts[1] if len(parts) > 1 else "0"
            total = parts[2] if len(parts) > 2 else "0"
            name = parts[3] if len(parts) > 3 else ""
            self._count.set(f"{done} / {total}")
            if name:
                self._run_line.set(name)
            return
        if line.strip():
            self._feed.append(("note", line.rstrip(), ""))
            self._dirty = True

    def _pick_excel(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Chọn file Excel",
            filetypes=[("Excel", "*.xlsx"), ("Tất cả", "*.*")],
        )
        if chosen:
            self._excel.set(chosen)

    def _busy(self, running: bool) -> None:
        self._run_btn.configure(state="disabled" if running else "normal")
        self._stop_btn.configure(state="normal" if running else "disabled")
        self._shops_btn.configure(state="disabled" if running else "normal")
        self._fetch_btn.configure(state="disabled" if running else "normal")
        self._save_btn.configure(state="disabled" if running else "normal")
        self._shop_box.configure(state="disabled" if running else "readonly")
        self._page_list.configure(state="disabled" if running else "normal")
        self._link_entry.configure(state="disabled" if running else "normal")
        self._speed_box.configure(state="disabled" if running else "readonly")
        self._slot_box.configure(state="disabled" if running else "normal")
        self._check_btn.configure(state="disabled" if running else "normal")

    def _start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        excel = Path(self._excel.get().strip())
        if not excel.is_file():
            messagebox.showerror("Thiếu file", "Hãy chọn file Excel.")
            return
        page_id = _page_id_from_link(self._page_link.get())
        if not page_id:
            page_id = self._require_page()
            if page_id is None:
                return
        if not page_id:
            messagebox.showerror("Thiếu link page", "Dán link Inbox của page, hoặc bấm một page trong danh sách.")
            return
        if self._account_blocks_run():
            return
        if not self._prepare_slots():
            return
        self._fast_run = self._speed.get() == "Nhanh"
        self._inbox_run = True
        self._arm_run(page_id)
        self._log_queue.put(f"Chạy file trên page {page_id}. Mode {self._speed.get()}.\n")
        self._stop.clear()
        self._pause.clear()
        self._busy(True)
        self._status.set("Đang chạy")
        self._worker = threading.Thread(target=self._run, args=(excel, page_id), daemon=True)
        self._worker.start()

    def _arm_run(self, page_id: str) -> None:
        page = self._selected_page()
        page_name = page["name"] if page else page_id
        self._run_line.set(f"{page_name} — {self._stage.get()} — {self._speed.get()}")

    def _request_stop(self) -> None:
        self._pause.clear()
        self._stop.set()
        self._status.set("Sẽ dừng hẳn sau tên này")
        self._log_queue.put("Dừng hẳn sau tên đang chạy. Tên chưa chạy sẽ được hỏi lưu Excel.\n")

    def _request_pause(self) -> None:
        if not self._inbox_run:
            return
        if self._pause.is_set():
            self._pause.clear()
            self._status.set("Đang chạy")
            self._log_queue.put("Chạy tiếp.\n")
            self.after(0, lambda: self._mark_pause(False))
            return
        self._pause.set()
        self._status.set("Tạm dừng")
        self._log_queue.put("Tạm dừng sau tên đang chạy. Cửa sổ Chrome vẫn giữ.\n")
        self.after(0, lambda: self._mark_pause(True))

    def _mark_pause(self, paused: bool) -> None:
        button = getattr(self, "_pause_btn", None)
        if button is not None and hasattr(button, "setText"):
            button.setText("Tiếp tục" if paused else "Tạm dừng")

    def _wait_if_paused(self) -> None:
        while self._pause.is_set() and not self._stop.is_set():
            self._stop.wait(0.3)

    def _toggle_dates(self) -> None:
        custom = self._range.get() == "Tùy chọn"
        state = "normal" if custom else "disabled"
        self._start_entry.configure(state=state)
        self._end_entry.configure(state=state)

    def _selected_shop(self) -> dict | None:
        label = self._shop.get()
        for shop in self._shops:
            if f"{shop['name']} ({shop['id']})" == label:
                return shop
        return None

    def _selected_page(self) -> dict | None:
        shop = self._selected_shop()
        if shop is None:
            return None
        selected = self._page_list.curselection()
        if not selected:
            return None
        index = int(selected[0])
        pages = shop["pages"]
        if index < 0 or index >= len(pages):
            return None
        return pages[index]

    def _selected_page_id(self) -> str:
        page = self._selected_page()
        return str(page["id"]) if page else ""

    def _require_page(self) -> str | None:
        if not self._shops:
            return ""
        page_id = self._selected_page_id()
        if not page_id:
            messagebox.showerror("Chưa chọn page", "Bấm một page trong danh sách. Lần chạy sẽ dùng page đó.")
            return None
        return page_id

    def _show_page(self) -> None:
        page = self._selected_page()
        if page is None:
            self._page_now.set("Chưa chọn page. Bấm một page trong danh sách.")
            return
        self._page_now.set(f"Page sẽ chạy: {page['name']}")
        try:
            self._page_link.set(inbox_url_for(str(page["id"])))
        except ValueError:
            self._page_link.set(str(page["id"]))

    def _on_page_pick(self, _event: object = None) -> None:
        shop = self._selected_shop()
        page = self._selected_page()
        if shop is None or page is None:
            self._show_page()
            return
        store.save_selection(shop["id"], shop["name"], page["id"], page["name"])
        self._show_page()
        self._log_queue.put(f"Đã đổi page. Lần chạy dùng: {page['name']}\n")

    def _fill_pages(self) -> None:
        shop = self._selected_shop()
        pages = shop["pages"] if shop else []
        self._page_list.delete(0, "end")
        for page in pages:
            self._page_list.insert("end", page["name"])
        saved = store.load_settings().get("page_id", "")
        index = next((i for i, page in enumerate(pages) if page["id"] == saved), 0 if pages else None)
        if index is not None:
            self._page_list.selection_clear(0, "end")
            self._page_list.selection_set(index)
            self._page_list.activate(index)
            self._page_list.see(index)
            if shop is not None:
                page = pages[index]
                store.save_selection(shop["id"], shop["name"], page["id"], page["name"])
        self._show_page()

    def _load_shops(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._busy(True)
        self._status.set("Đang tải shop")
        self._worker = threading.Thread(target=self._load_shops_work, args=(self._api.get().strip(),), daemon=True)
        self._worker.start()

    def _load_shops_work(self, typed: str) -> None:
        writer = _LogWriter(self._log_queue)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            key = typed or store.load_api_key()
            if not key:
                print("Nhập API key Pancake.")
                self._status.set("Thiếu API key")
                return
            shops = list_shops(key)
            store.save_settings(store.load_settings().get("shop_id", ""), key)
            self._shops = shops
            labels = [f"{shop['name']} ({shop['id']})" for shop in shops]
            saved = store.load_settings().get("shop_id", "")

            def apply() -> None:
                self._shop_box.configure(values=labels)
                chosen = next((item for item in labels if item.endswith(f"({saved})")), "")
                self._shop.set(chosen or (labels[0] if labels else ""))
                self._fill_pages()

            self.after(0, apply)
            print(f"Đã tải {len(shops)} shop.")
            self._status.set("Đã tải shop")
        except PancakeError as exc:
            print(str(exc))
            self._status.set("Lỗi Pancake")
        except Exception as exc:  # noqa: BLE001
            print(f"Lỗi: {exc}")
            self._status.set("Lỗi")
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
            self.after(0, lambda: self._busy(False))

    def _fetch_and_run(self) -> None:
        self._fetch_names(run_after=True)

    def _fetch_names(self, run_after: bool = False) -> None:
        if self._worker and self._worker.is_alive():
            return
        shop = self._selected_shop()
        page_id = _page_id_from_link(self._page_link.get()) or self._require_page()
        if page_id is None or shop is None or not page_id:
            messagebox.showerror("Thiếu page", "Hãy tải shop rồi chọn page.")
            return
        statuses = [code for code, var in self._status_vars.items() if var.get()]
        if not statuses:
            messagebox.showerror("Thiếu trạng thái", "Chọn ít nhất một trạng thái đơn.")
            return
        mode = next(code for label, code in RANGES if label == self._range.get())
        start_date, end_date = _range_dates(mode, self._start_date.get(), self._end_date.get())
        stage = self._stage.get().strip() or "Đủ tiêu chuẩn"
        key = self._api.get().strip()
        if run_after and self._account_blocks_run():
            return
        if run_after and not self._prepare_slots():
            return
        self._fast_run = self._speed.get() == "Nhanh"
        self._inbox_run = run_after
        if run_after:
            self._arm_run(page_id)
        self._stop.clear()
        self._busy(True)
        self._status.set("Đang lấy tên và chạy" if run_after else "Đang lấy tên")
        self._worker = threading.Thread(
            target=self._fetch_work,
            args=(shop["id"], page_id, statuses, start_date, end_date, stage, key, run_after),
            daemon=True,
        )
        self._worker.start()

    def _report_load(self, kind: str, done: int, total: int, count: int) -> None:
        done_n = max(int(done or 0), 0)
        total_n = max(int(total or 0), 1)
        percent = min(100, int(done_n * 100 / total_n))
        if kind == "pancake":
            text = f"Đang tải Pancake {done_n}/{total_n} trang · {percent}% · {count} đơn"
        else:
            text = f"Đang đọc Excel {done_n}/{total_n} dòng · {percent}%"
        self._status.set(text)

    def _fetch_work(
        self,
        shop_id: str,
        page_id: str,
        statuses: list[int],
        start_date: str,
        end_date: str,
        stage: str,
        typed: str,
        run_after: bool,
    ) -> None:
        writer = _IndexingWriter(self._log_queue, self._log_index)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            key = typed or store.load_api_key()
            store.save_settings(shop_id, key)
            rows = fetch_orders(
                shop_id, key, statuses, start_date, end_date, page_id,
                on_progress=lambda page, pages, count, customers=0: self._report_load(
                    "pancake", page, pages, count, customers
                ),
            )
            named = [row for row in rows if row["ten"]]
            skipped = len(rows) - len(named)
            if not named:
                print(f"Tải xong {len(rows)} dòng nhưng không có tên khách của page này.")
                self._status.set("Tải xong nhưng không có tên khách của page này.")
                self.after(0, lambda: self._busy(False))
                return
            if run_after:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                path = DATA_DIR / f"danh_sach_ten_{stamp}.xlsx"
                self._write_sheet(path, named, stage)
                self.after(0, lambda: self._excel.set(str(path)))
                print(f"Đã lưu {len(named)} tên vào: {path}")
                if skipped:
                    print(f"Bỏ qua {skipped} đơn không có tên.")
                self._status.set("Đang chạy")
                self._execute(path, page_id)
                return
            self._status.set(f"Đã có {len(named)} khách. Chọn nơi lưu file.")
            self.after(0, lambda: self._save_names(named, stage, skipped))
        except PancakeError as exc:
            print(str(exc))
            self._status.set(str(exc))
            self.after(0, lambda: self._busy(False))
        except Exception as exc:  # noqa: BLE001
            print(f"Lỗi: {exc}")
            self._status.set("Lỗi")
            self.after(0, lambda: self._busy(False))
        finally:
            writer.flush()
            sys.stdout = old_out
            sys.stderr = old_err
            self._finish_worker()

    def _write_sheet(self, path: Path, rows: list[dict], stage: str) -> None:
        book = Workbook()
        sheet = book.active
        sheet.append(["ten", "giai_doan", "ten_don", "phone", "order_id", "order_status", "note"])
        for row in rows:
            sheet.append([
                row["ten"],
                stage,
                row["ten_don"],
                row["phone"],
                row["order_id"],
                row["order_status"],
                row["note"],
            ])
        book.save(path)

    def _save_names(self, rows: list[dict], stage: str, skipped: int) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        chosen = filedialog.asksaveasfilename(
            title="Lưu file tên",
            defaultextension=".xlsx",
            initialdir=str(DATA_DIR),
            initialfile=f"danh_sach_ten_{stamp}.xlsx",
            filetypes=[("Excel", "*.xlsx")],
        )
        if not chosen:
            self._log_queue.put("Đã hủy lưu file.\n")
            self._status.set("Đã hủy")
            self._busy(False)
            return
        self._write_sheet(Path(chosen), rows, stage)
        self._excel.set(chosen)
        self._log_queue.put(f"File có {len(rows)} khách: {chosen}\n")
        if skipped:
            self._log_queue.put(f"Bỏ qua {skipped} đơn không có tên.\n")
        show = getattr(self, "_show_saved_count", None)
        if show is not None:
            show(len(rows), Path(chosen).name)
        self._status.set(f"File có {len(rows)} khách")
        self._busy(False)

    def _run(self, excel: Path, page_id: str) -> None:
        writer = _IndexingWriter(self._log_queue, self._log_index)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            self._execute(excel, page_id)
        finally:
            writer.flush()
            sys.stdout = old_out
            sys.stderr = old_err
            self._finish_worker()

    def _finish_worker(self) -> None:
        def apply() -> None:
            self._inbox_run = False
            self._busy(False)
            if self._quit_when_idle:
                self._quit_when_idle = False
                self.destroy()

        self.after(0, apply)

    def _check_machine(self) -> None:
        slots, text = machine_slots()
        self._machine_limit = slots
        try:
            chosen = int(self._slots.get())
        except (TypeError, ValueError):
            chosen = 1
        if chosen > slots:
            text = f"{text} Bạn đang chọn {chosen} luồng. Tool chỉ cảnh báo, không đổi số này."
        self._machine_text.set(text)
        self._note(text)

    def _prepare_slots(self) -> bool:
        try:
            chosen = int(self._slots.get())
        except (TypeError, ValueError):
            messagebox.showerror("Số luồng", "Nhập số luồng từ 1 đến 20.")
            return False
        if chosen < 1 or chosen > 20:
            messagebox.showerror("Số luồng", "Số luồng từ 1 đến 20.")
            return False
        if self._machine_limit is not None and chosen > self._machine_limit:
            self._note(
                f"Máy nên mở {self._machine_limit} luồng. Lần chạy vẫn mở {chosen} cửa sổ như bạn chọn."
            )
        self._slot_count = chosen
        return True

    def _account_blocks_run(self) -> bool:
        thread = self._account_thread
        if thread is not None and thread.is_alive():
            messagebox.showerror(
                "Đổi tài khoản",
                "Cửa sổ đổi tài khoản đang mở. Đóng cửa sổ đó sau khi đăng nhập xong, rồi bấm chạy.",
            )
            return True
        return False

    def _switch_account(self) -> None:
        if self._inbox_run and self._worker and self._worker.is_alive():
            self._note("Cửa sổ trình duyệt đang chạy. Đổi tài khoản trên cửa sổ đó. Tool không tắt cửa sổ này.")
            self._status.set("Đổi trên cửa sổ đang mở")
            return
        if self._account_thread and self._account_thread.is_alive():
            self._account_focus.set()
            self._note("Cửa sổ đổi tài khoản đang mở. Đăng nhập trên cửa sổ đó. Tool không tắt nó.")
            self._status.set("Cửa sổ đang mở")
            return
        self._account_stop.clear()
        self._status.set("Đang mở trình duyệt")
        self._note("Đang mở trình duyệt gốc. Cửa sổ đứng yên để bạn đổi tài khoản.")
        self._account_thread = threading.Thread(target=self._account_work, daemon=True)
        self._account_thread.start()

    def _account_work(self) -> None:
        bot = MetaInboxAutomation(login_timeout_sec=30, wait_ui=True, browser_id="bundled")
        self._account_bot = bot
        try:
            if not self._open_account_browser(bot):
                return
            self.after(0, lambda: self._note("Đã mở trình duyệt gốc. Hãy đổi tài khoản trên cửa sổ đó. Tool không tự tắt cửa sổ này."))
            self.after(0, lambda: self._status.set("Đổi tài khoản trên cửa sổ vừa mở"))
            while not self._account_stop.is_set():
                if self._account_focus.is_set():
                    self._account_focus.clear()
                    try:
                        if bot.ui_page is not None:
                            bot.ui_page.bring_to_front()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    if bot.ui_page is None or not bot.context or not bot.context.pages:
                        break
                    name, on_login = bot.read_account_label()
                    self.after(0, lambda text=name, login=on_login: self._apply_account_label(text, login))
                except Exception:  # noqa: BLE001
                    if bot.context is None:
                        break
                if self._account_stop.wait(2):
                    break
        finally:
            self._account_bot = None
            try:
                if bot.context is not None:
                    bot.close()
            except Exception:  # noqa: BLE001
                pass

    def _open_account_browser(self, bot: MetaInboxAutomation) -> bool:
        try:
            bot.open_account_window()
            return True
        except Exception as exc:
            if _needs_chromium(exc):
                self.after(0, lambda: self._note("Máy này chưa có trình duyệt của tool. Đang tải, cần internet."))
                try:
                    _install_chromium()
                    bot.open_account_window()
                    return True
                except Exception as exc2:
                    return self._account_open_failed(exc2, bot)
            return self._account_open_failed(exc, bot)

    def _account_open_failed(self, exc: BaseException, bot: MetaInboxAutomation) -> bool:
        if _profile_busy(exc):
            self.after(
                0,
                lambda: self._note(
                    "Trình duyệt gốc đang mở. Đổi tài khoản trên cửa sổ đó. Tool không tắt cửa sổ này."
                ),
            )
            self.after(0, lambda: self._status.set("Cửa sổ đang mở"))
            return False
        message = str(exc)
        self.after(0, lambda msg=message: self._note(f"Không mở được trình duyệt: {msg}", "bad"))
        self.after(0, lambda: self._status.set("Lỗi"))
        return bot.ui_page is not None and bot.context is not None

    def _apply_account_label(self, name: str, on_login: bool) -> None:
        clean = name.strip()
        if clean and clean != "Đã đăng nhập":
            self._account_name.set(f"Đang dùng: {clean}")
            _save_account_name(clean)
            return
        if on_login:
            self._account_name.set("Chưa đăng nhập")
            _save_account_name("")
            return
        if clean == "Đã đăng nhập" and self._account_name.get() == "Chưa đăng nhập":
            self._account_name.set("Đang dùng: Đã đăng nhập")

    def _new_bot(self) -> MetaInboxAutomation:
        bot = MetaInboxAutomation(login_timeout_sec=300, wait_ui=True, browser_id="bundled")
        bot.fast = self._fast_run
        return bot

    def _execute(self, excel: Path, page_id: str) -> None:
        file_obj = None
        bot = None
        customers: list = []
        failed: list[tuple[str, str, str]] = []
        stopped_at = 0
        pool_left: list[tuple[str, str]] | None = None
        try:
            customers = read_customers(
                excel,
                on_progress=lambda done, total: self._report_load("excel", done, total, done),
            )
            chosen_stage = self._stage.get().strip()
            if chosen_stage:
                for item in customers:
                    item.giai_doan = chosen_stage
            stopped_at = 0
            total = len(customers)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            log_path = LOGS_DIR / f"results_{stamp}.csv"
            file_obj, csv_writer = create_log_writer(log_path)
            counts = {"success": 0, "not_found": 0, "error": 0}
            print(f"Đọc {total} khách từ: {excel}")
            print(f"Log kết quả: {log_path}")
            if self._fast_run:
                print("Mode Nhanh: dán tên, click lần 2 khi thấy tên, sang tên sau ngay.")
            else:
                print(f"Mode Thường. Nghỉ {DEFAULT_DELAY_MIN}-{DEFAULT_DELAY_MAX} giây giữa các tên.")
            print(f"Link page: {inbox_url_for(page_id) if page_id else ''}")
            print(f"@@PROGRESS|0|{total}|")
            if self._slot_count > 1:
                opened = min(self._slot_count, total)
                print(
                    f"Đã chọn {self._slot_count} luồng. Sheet có {total} tên, "
                    f"nhân {opened} hồ sơ và mở Inbox như lúc đầu."
                )
                failed, pool_left = self._run_pool(page_id, customers, counts, csv_writer, file_obj)
            else:
                print("Đổi page trên trình duyệt gốc, cùng thư mục browser_data.")
                bot = self._new_bot()
                try:
                    bot.start(page_id)
                except Exception as exc:
                    if _needs_chromium(exc):
                        print("Máy này chưa có trình duyệt của tool. Đang tải Chromium, cần internet.")
                        bot.close()
                        bot = None
                        _install_chromium()
                        bot = self._new_bot()
                        bot.start(page_id)
                    elif _profile_busy(exc):
                        print("Trình duyệt gốc đang mở. Đóng cửa sổ trình duyệt của tool rồi chạy lại.")
                        self._status.set("Trình duyệt đang mở")
                        customers = []
                        return
                    else:
                        raise
                stopped_at = self._run_one_by_one(customers, bot, total, counts, csv_writer, file_obj, failed)
            print("\n=== Tổng kết ===")
            print(f"Thành công : {counts.get('success', 0)}")
            print(f"Không thấy : {counts.get('not_found', 0)}")
            print(f"Lỗi        : {counts.get('error', 0)}")
            print(f"Chi tiết   : {log_path}")
            self._status.set("Đã dừng" if self._stop.is_set() else "Xong")
        except ExcelReadError as exc:
            print(f"Lỗi Excel: {exc}")
            self._status.set("Lỗi file Excel")
            customers = []
        except Exception as exc:  # noqa: BLE001
            text = str(exc)
            if text.startswith("Chưa có phiên Facebook"):
                print(text)
                self._status.set("Chưa đăng nhập")
                customers = []
            elif text.startswith("Chrome của tool đang mở"):
                print(text)
                self._status.set("Trình duyệt đang mở")
                customers = []
            else:
                print(f"Lỗi: {text}")
                self._status.set("Lỗi")
        finally:
            if bot is not None:
                bot.close()
            if file_obj is not None:
                file_obj.close()
            if pool_left is not None:
                remaining = pool_left
            else:
                remaining = [(item.ten, item.giai_doan) for item in customers[stopped_at:]]
            self._wait_offer(remaining, failed)

    def _run_one_by_one(self, customers, bot, total, counts, csv_writer, file_obj, failed) -> int:
        stopped_at = 0
        for index, customer in enumerate(customers):
            self._wait_if_paused()
            if self._stop.is_set():
                stopped_at = index
                print("Đã dừng hẳn. Tên chưa chạy sẽ được hỏi lưu.")
                break
            safe = customer.ten.replace("|", "/")
            print(f"@@PROGRESS|{index}|{total}|{safe}")
            print(f"@@BEGIN|{index + 1}|{total}|{safe}")
            self._log_index[0] = str(index + 1)
            result = bot.update_lead_stage(customer.ten, customer.giai_doan)
            self._log_index[0] = ""
            counts[result.status] = counts.get(result.status, 0) + 1
            log_result(csv_writer, customer.ten, customer.giai_doan, result.status, result.message)
            file_obj.flush()
            done_ok = result.status == "success"
            if not done_ok:
                reason = (result.message or "Chưa hoàn thành").replace("\n", " ").strip()
                failed.append((customer.ten, customer.giai_doan, reason))
                print(f"@@LOG|{index + 1}|Dừng ở đây: {reason.replace('|', '/')}")
            label = "Hoàn thành" if done_ok else "Chưa hoàn thành"
            kind = "ok" if done_ok else "bad"
            print(f"@@END|{index + 1}|{safe}|{kind}|{label}")
            print(f"@@PROGRESS|{index + 1}|{total}|{safe}")
            stopped_at = index + 1
            if index < total - 1 and not self._fast_run and not self._stop.is_set():
                delay = random.uniform(DEFAULT_DELAY_MIN, DEFAULT_DELAY_MAX)
                print(f"Đợi {delay:.1f}s trước khách tiếp theo...")
                waited = 0.0
                while waited < delay and not self._stop.is_set():
                    self._wait_if_paused()
                    if self._stop.is_set() or self._stop.wait(0.3):
                        break
                    waited += 0.3
                if self._stop.is_set():
                    print("Đã dừng hẳn. Tên chưa chạy sẽ được hỏi lưu.")
                    break
        return stopped_at

    def _run_pool(self, page_id, customers, counts, csv_writer, file_obj):
        import queue as queue_mod

        jobs = [(index + 1, customer.ten, customer.giai_doan) for index, customer in enumerate(customers)]
        total = len(customers)
        opened = min(self._slot_count, total)
        print(f"Đang nhân {opened} hồ sơ từ browser_data...")
        paths = prepare_profile_copies(USER_DATA_DIR, opened)
        print("Mỗi hồ sơ mở Inbox như lúc đầu. Hết tên thì cửa sổ đó tự đóng.")
        opened, task_q, result_q, log_q, stop, pause, workers = start_slots(
            [str(path) for path in paths],
            page_id,
            self._fast_run,
            jobs,
        )
        print(f"Đã mở {opened} hồ sơ sao.")
        finished: set[int] = set()
        failed: list[tuple[str, str, str]] = []

        def drain() -> None:
            while True:
                try:
                    self._log_queue.put(log_q.get_nowait())
                except queue_mod.Empty:
                    break
            while True:
                try:
                    message = result_q.get_nowait()
                except queue_mod.Empty:
                    break
                _kind, index, ten, stage, status, detail = message
                if int(index) in finished:
                    continue
                finished.add(int(index))
                counts[status] = counts.get(status, 0) + 1
                log_result(csv_writer, ten, stage, status, detail)
                file_obj.flush()
                safe = str(ten).replace("|", "/")
                done_ok = status == "success"
                if not done_ok:
                    reason = str(detail or "Chưa hoàn thành").replace("\n", " ").strip()
                    failed.append((ten, stage, reason))
                    print(f"@@LOG|{index}|Dừng ở đây: {reason.replace('|', '/')}")
                label = "Hoàn thành" if done_ok else "Chưa hoàn thành"
                kind = "ok" if done_ok else "bad"
                print(f"@@END|{index}|{safe}|{kind}|{label}")
                print(f"@@PROGRESS|{len(finished)}|{total}|{safe}")

        try:
            while any(proc.is_alive() for proc in workers) or not log_q.empty() or not result_q.empty():
                if self._stop.is_set():
                    stop.set()
                if self._pause.is_set():
                    pause.set()
                else:
                    pause.clear()
                drain()
                time.sleep(0.05)
        finally:
            stop.set()
            for proc in workers:
                proc.join(timeout=20)
                if proc.is_alive():
                    proc.terminate()
            drain()
        left = [(ten, stage) for index, ten, stage in jobs if index not in finished]
        if left:
            print("Còn tên chưa chạy. Các tên đó được lưu để chạy tiếp.")
        return failed, left

    def _wait_offer(self, remaining: list[tuple[str, str]], failed: list[tuple[str, str, str]]) -> None:
        if not remaining and not failed:
            return
        done = threading.Event()

        def show() -> None:
            try:
                self._offer_leftover(remaining, failed)
            finally:
                done.set()

        self.after(0, show)
        done.wait()

    def _offer_leftover(self, remaining: list[tuple[str, str]], failed: list[tuple[str, str, str]]) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if remaining:
            if not messagebox.askyesno(
                "Dừng hẳn",
                f"Có {len(remaining)} tên chưa chạy. Lưu file Excel không?",
            ):
                self._note("Không lưu tên chưa chạy.")
            else:
                chosen = filedialog.asksaveasfilename(
                    title="Lưu tên chưa chạy để lần sau chạy tiếp",
                    defaultextension=".xlsx",
                    initialdir=str(DATA_DIR),
                    initialfile=f"chay_tiep_{stamp}.xlsx",
                    filetypes=[("Excel", "*.xlsx")],
                )
                if chosen:
                    self._write_pair(Path(chosen), remaining)
                    self._excel.set(chosen)
                    self._note(f"Đã lưu {len(remaining)} tên chưa chạy: {chosen}")
        if failed:
            if not messagebox.askyesno(
                "Dừng hẳn",
                f"Có {len(failed)} tên chưa hoàn thành. Lưu file Excel không?",
            ):
                self._note("Không lưu tên chưa hoàn thành.", "bad")
            else:
                chosen = filedialog.asksaveasfilename(
                    title="Lưu tên chưa hoàn thành",
                    defaultextension=".xlsx",
                    initialdir=str(DATA_DIR),
                    initialfile=f"ten_loi_{stamp}.xlsx",
                    filetypes=[("Excel", "*.xlsx")],
                )
                if chosen:
                    self._write_failed(Path(chosen), failed)
                    self._note(f"Đã lưu {len(failed)} tên chưa hoàn thành: {chosen}", "bad")

    def _write_pair(self, path: Path, rows: list[tuple[str, str]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        book = Workbook()
        sheet = book.active
        sheet.append(["ten", "giai_doan"])
        for ten, stage in rows:
            sheet.append([ten, stage])
        book.save(path)

    def _write_failed(self, path: Path, rows: list[tuple[str, str, str]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        book = Workbook()
        sheet = book.active
        sheet.append(["ten", "giai_doan", "loi"])
        for ten, stage, reason in rows:
            sheet.append([ten, stage, reason])
        book.save(path)

    def _export_exe(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._busy(True)
        self._status.set("Đang xuất exe")
        self._worker = threading.Thread(target=self._build_exe, daemon=True)
        self._worker.start()

    def _run_command(self, args: list[str]) -> None:
        process = subprocess.Popen(
            args,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="")
        code = process.wait()
        if code != 0:
            raise subprocess.CalledProcessError(code, args)

    def _build_exe(self) -> None:
        writer = _LogWriter(self._log_queue)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            print("Đang cài công cụ đóng gói...")
            self._run_command([sys.executable, "-m", "pip", "install", "pyinstaller"])
            print("Đang xuất file exe. Việc này mất vài phút.")
            chosen = Path(getattr(self, "_exe_dist", "") or (ROOT / "dist")).expanduser()
            if not chosen.is_absolute():
                chosen = (ROOT / chosen).resolve()
            chosen.mkdir(parents=True, exist_ok=True)
            self._run_command(
                [
                    sys.executable,
                    "-m",
                    "PyInstaller",
                    "--noconfirm",
                    "--clean",
                    "--windowed",
                    "--name",
                    "GiaiDoanInbox",
                    "--distpath",
                    str(chosen),
                    "--workpath",
                    str(ROOT / "build"),
                    "--specpath",
                    str(ROOT / "build"),
                    "--collect-all",
                    "playwright",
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
                    "--collect-all",
                    "PySide6",
                    "--add-data",
                    f"{ROOT / 'v9tool_theme'}{os.pathsep}v9tool_theme",
                    "v9_app.py",
                ]
            )
            exe = chosen / "GiaiDoanInbox" / "GiaiDoanInbox.exe"
            note = ROOT / "Cach-dung.txt"
            if note.is_file() and exe.parent.is_dir():
                import shutil

                shutil.copyfile(note, exe.parent / "Cach-dung.txt")
            print(f"\nĐã xuất: {exe}")
            print("Gửi cả thư mục GiaiDoanInbox. Trong đó không có mã nguồn .py, browser_data, nhật ký hay API key.")
            self._status.set("Đã xuất exe")
        except subprocess.CalledProcessError as exc:
            print(f"Xuất exe thất bại (mã {exc.returncode}).")
            self._status.set("Xuất exe lỗi")
        except Exception as exc:  # noqa: BLE001
            print(f"Xuất exe thất bại: {exc}")
            self._status.set("Xuất exe lỗi")
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
            self.after(0, lambda: self._busy(False))

    def _on_close(self) -> None:
        if self._worker and self._worker.is_alive():
            if self._inbox_run:
                if not messagebox.askokcancel(
                    "Đang chạy",
                    "Dừng sau tên đang chạy, rồi lưu file tên chưa chạy?",
                ):
                    return
                self._stop.set()
                self._status.set("Sẽ dừng sau tên này")
                self._quit_when_idle = True
                return
            if not messagebox.askokcancel("Đang chạy", "Tool đang bận. Đóng cửa sổ sẽ dừng giữa chừng."):
                return
        self.destroy()


def main() -> None:
    InboxApp().mainloop()


if __name__ == "__main__":
    main()
