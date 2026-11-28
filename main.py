"""CLI: đọc Excel và cập nhật giai đoạn lead trên Meta Business Suite Inbox."""

from __future__ import annotations

import argparse
import csv
import random
import sys
import time
from datetime import datetime
from pathlib import Path

from config import (
    DEFAULT_DELAY_MAX,
    DEFAULT_DELAY_MIN,
    DEFAULT_EXCEL,
    LOGS_DIR,
)
from excel_reader import ExcelReadError, read_customers
from meta_inbox import MetaInboxAutomation


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Tự động set giai đoạn khách hàng tiềm năng trên Meta Business Suite Inbox.",
    )
    parser.add_argument(
        "--excel",
        type=Path,
        default=DEFAULT_EXCEL,
        help=f"Đường dẫn file Excel (mặc định: {DEFAULT_EXCEL})",
    )
    parser.add_argument(
        "--delay-min",
        type=float,
        default=DEFAULT_DELAY_MIN,
        help=f"Delay tối thiểu giữa các khách (giây, mặc định {DEFAULT_DELAY_MIN})",
    )
    parser.add_argument(
        "--delay-max",
        type=float,
        default=DEFAULT_DELAY_MAX,
        help=f"Delay tối đa giữa các khách (giây, mặc định {DEFAULT_DELAY_MAX})",
    )
    parser.add_argument(
        "--login-timeout",
        type=float,
        default=300,
        help="Số giây đợi login/Inbox khi không dùng được Enter (mặc định 300)",
    )
    parser.add_argument(
        "--wait-ui",
        action="store_true",
        help="Chỉ đợi ô search Inbox xuất hiện (không dùng Enter) — hữu ích khi chạy từ agent/CI",
    )
    return parser.parse_args()


def create_log_writer(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_obj = log_path.open("w", newline="", encoding="utf-8-sig")
    writer = csv.DictWriter(
        file_obj,
        fieldnames=["timestamp", "ten", "giai_doan", "status", "message"],
    )
    writer.writeheader()
    return file_obj, writer


def log_result(writer, ten: str, giai_doan: str, status: str, message: str) -> None:
    row = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "ten": ten,
        "giai_doan": giai_doan,
        "status": status,
        "message": message,
    }
    writer.writerow(row)
    print(f"[{row['timestamp']}] {status.upper():10} | {ten} -> {giai_doan} | {message}")


def main() -> int:
    args = parse_args()

    if args.delay_min < 0 or args.delay_max < args.delay_min:
        print("Lỗi: --delay-min/--delay-max không hợp lệ.", file=sys.stderr)
        return 2

    try:
        customers = read_customers(args.excel)
    except ExcelReadError as exc:
        print(f"Lỗi Excel: {exc}", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOGS_DIR / f"results_{stamp}.csv"
    file_obj, writer = create_log_writer(log_path)

    print(f"Đọc {len(customers)} khách từ: {args.excel}")
    print(f"Log kết quả: {log_path}")
    print(f"Delay giữa các khách: {args.delay_min}-{args.delay_max} giây\n")

    bot = MetaInboxAutomation(
        login_timeout_sec=args.login_timeout,
        wait_ui=args.wait_ui,
    )
    counts = {"success": 0, "not_found": 0, "error": 0}

    try:
        bot.start()

        for index, customer in enumerate(customers):
            print(f"\n--- ({index + 1}/{len(customers)}) {customer.ten} ---")
            result = bot.update_lead_stage(customer.ten, customer.giai_doan)
            counts[result.status] = counts.get(result.status, 0) + 1
            log_result(
                writer,
                customer.ten,
                customer.giai_doan,
                result.status,
                result.message,
            )
            file_obj.flush()

            if index < len(customers) - 1:
                delay = random.uniform(args.delay_min, args.delay_max)
                print(f"Đợi {delay:.1f}s trước khách tiếp theo...")
                time.sleep(delay)
    except KeyboardInterrupt:
        print("\nĐã dừng bởi người dùng (Ctrl+C).")
    except TimeoutError as exc:
        print(f"\nLỗi: {exc}", file=sys.stderr)
        return 1
    finally:
        bot.close()
        file_obj.close()

    print("\n=== Tổng kết ===")
    print(f"Thành công : {counts.get('success', 0)}")
    print(f"Không thấy : {counts.get('not_found', 0)}")
    print(f"Lỗi        : {counts.get('error', 0)}")
    print(f"Chi tiết   : {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
