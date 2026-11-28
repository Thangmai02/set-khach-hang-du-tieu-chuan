"""Đọc và validate file Excel danh sách khách hàng."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

from config import COL_NAME, COL_STAGE


@dataclass
class CustomerRow:
    ten: str
    giai_doan: str
    row_number: int


class ExcelReadError(Exception):
    """Lỗi định dạng hoặc nội dung file Excel."""


def _normalize_header(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def read_customers(
    excel_path: str | Path,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[CustomerRow]:
    """Đọc sheet đầu tiên; bắt buộc có cột ten và giai_doan.

    on_progress(đã đọc, tổng dòng dữ liệu). Tổng bằng 0 khi file không khai báo số dòng.
    """
    path = Path(excel_path)
    if not path.exists():
        raise ExcelReadError(f"Không tìm thấy file Excel: {path}")

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        try:
            header_row = next(rows)
        except StopIteration as exc:
            raise ExcelReadError("File Excel trống.") from exc

        headers = [_normalize_header(cell) for cell in header_row]
        try:
            name_idx = headers.index(COL_NAME)
            stage_idx = headers.index(COL_STAGE)
        except ValueError as exc:
            raise ExcelReadError(
                f"File Excel phải có cột '{COL_NAME}' và '{COL_STAGE}'. "
                f"Headers hiện tại: {headers}"
            ) from exc

        customers: list[CustomerRow] = []
        total_rows = max(int(ws.max_row or 0) - 1, 0)
        seen = 0
        for excel_row_num, row in enumerate(rows, start=2):
            if row is None:
                continue
            cells = list(row)
            name_val = cells[name_idx] if name_idx < len(cells) else None
            stage_val = cells[stage_idx] if stage_idx < len(cells) else None

            ten = "" if name_val is None else str(name_val).strip()
            giai_doan = "" if stage_val is None else str(stage_val).strip()

            seen += 1
            if on_progress and (seen == 1 or seen % 25 == 0):
                on_progress(seen, total_rows)
            if not ten and not giai_doan:
                continue
            if not ten or not giai_doan:
                raise ExcelReadError(
                    f"Dòng {excel_row_num}: thiếu 'ten' hoặc 'giai_doan'."
                )

            customers.append(
                CustomerRow(ten=ten, giai_doan=giai_doan, row_number=excel_row_num)
            )

        if not customers:
            raise ExcelReadError("Không có dòng khách hàng hợp lệ trong Excel.")

        if on_progress:
            on_progress(seen or len(customers), total_rows or seen or len(customers))
        return customers
    finally:
        wb.close()
