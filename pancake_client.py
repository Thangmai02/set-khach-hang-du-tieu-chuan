"""Lấy đơn Pancake theo trạng thái, page và khoảng ngày."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from config import PANCAKE_API
from connections import parse_shops

TZ_VN = timezone(timedelta(hours=7))

ORDER_STATUSES: dict[int, str] = {
    0: "Mới",
    17: "Chờ xác nhận",
    11: "Chờ hàng",
    12: "Chờ in",
    13: "Đã in",
    20: "Đã đặt hàng",
    1: "Đã xác nhận",
    8: "Đang đóng hàng",
    9: "Chờ chuyển hàng",
    2: "Đã gửi hàng",
    3: "Đã nhận",
    16: "Đã thu tiền",
    4: "Đang hoàn",
    15: "Hoàn một phần",
    5: "Đã hoàn",
    6: "Đã hủy",
    7: "Đã xóa",
}


class PancakeError(Exception):
    """Pancake từ chối yêu cầu hoặc dữ liệu không dùng được."""

    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


def _sanitize(text: str) -> str:
    return re.sub(r"(api_key=)[^&\s]+", r"\1***", text)


def _unix_range(start_date: str, end_date: str) -> tuple[int, int] | None:
    if not start_date and not end_date:
        return None
    if not start_date or not end_date:
        raise PancakeError("Cần cả ngày bắt đầu và ngày kết thúc, hoặc bỏ trống cả hai.")
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=TZ_VN)
        end = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=TZ_VN)
    except ValueError as exc:
        raise PancakeError("Ngày phải theo dạng YYYY-MM-DD.") from exc
    if end < start:
        raise PancakeError("Ngày kết thúc đang trước ngày bắt đầu.")
    end_inclusive = end + timedelta(days=1) - timedelta(seconds=1)
    return int(start.timestamp()), int(end_inclusive.timestamp())


def _request(shop_id: str, api_key: str, query: str) -> dict:
    url = f"{PANCAKE_API}/shops/{shop_id}/orders?{query}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = _sanitize(exc.read().decode("utf-8", errors="replace")[:180])
        code = "invalid_key" if exc.code in {401, 403} else "error"
        raise PancakeError(f"Pancake HTTP {exc.code}: {detail}", code) from exc
    except urllib.error.URLError as exc:
        raise PancakeError(f"Không gọi được Pancake: {_sanitize(str(exc.reason))}", "network") from exc
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise PancakeError("Pancake không trả JSON.") from exc
    if isinstance(payload, dict) and payload.get("success") is False:
        message = payload.get("message") or payload.get("error") or "API từ chối."
        raise PancakeError(str(message))
    return payload


def list_shops(api_key: str) -> list[dict]:
    """Shop và page Facebook mà API key truy cập được."""
    api_key = api_key.strip()
    if not api_key:
        raise PancakeError("Cần API key của Pancake.", "invalid_key")
    url = f"{PANCAKE_API}/shops?{urllib.parse.urlencode({'api_key': api_key})}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = _sanitize(exc.read().decode("utf-8", errors="replace")[:180])
        code = "invalid_key" if exc.code in {401, 403} else "no_access" if exc.code == 404 else "error"
        raise PancakeError(f"Pancake từ chối kết nối (HTTP {exc.code}). {detail}", code) from exc
    except urllib.error.URLError as exc:
        raise PancakeError(f"Không gọi được Pancake: {_sanitize(str(exc.reason))}", "network") from exc
    except json.JSONDecodeError as exc:
        raise PancakeError("Pancake không trả JSON.", "bad_response") from exc
    try:
        return parse_shops(payload)
    except PermissionError as exc:
        raise PancakeError(str(exc), "no_access") from exc
    except ValueError as exc:
        raise PancakeError(str(exc), "bad_response") from exc


def _order_name(order: dict) -> str:
    customer = order.get("customer") if isinstance(order.get("customer"), dict) else {}
    return str((customer or {}).get("name") or "").strip() or str(order.get("bill_full_name") or "").strip()


def fetch_orders(
    shop_id: str,
    api_key: str,
    statuses: list[int],
    start_date: str = "",
    end_date: str = "",
    page_id: str = "",
    on_progress: Callable[..., None] | None = None,
) -> list[dict]:
    """Lấy đơn, lọc page trên máy, gộp trùng tên (giữ đơn mới nhất).

    on_progress(trang hiện tại, tổng trang, số đơn đã tải, số khách của page).
    """
    shop_id = shop_id.strip()
    api_key = api_key.strip()
    page_id = page_id.strip()
    if not shop_id or not api_key:
        raise PancakeError("Cần Shop ID và API key của Pancake.")
    if not statuses:
        raise PancakeError("Chọn ít nhất một trạng thái đơn.")

    time_range = _unix_range(start_date, end_date)
    collected: list[dict] = []
    names: set[str] = set()
    page_number = 1
    total_pages = 1

    def _note_customers(orders: list) -> None:
        for order in orders:
            if not isinstance(order, dict):
                continue
            if page_id and str(order.get("page_id") or "") != page_id:
                continue
            ten = _order_name(order)
            if ten:
                names.add(" ".join(ten.casefold().split()))

    while page_number <= total_pages and page_number <= 30:
        params: dict[str, str] = {
            "api_key": api_key,
            "page_size": "100",
            "page_number": str(page_number),
            "option_sort": "inserted_at_desc",
        }
        if time_range is not None:
            params["updateStatus"] = "inserted_at"
            params["startDateTime"] = str(time_range[0])
            params["endDateTime"] = str(time_range[1])
        if on_progress and page_number == 1 and not collected:
            on_progress(0, max(total_pages, 1), 0, 0)
        query = urllib.parse.urlencode(params)
        for status in statuses:
            query += f"&filter_status[]={int(status)}"
        payload = _request(shop_id, api_key, query)
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise PancakeError("Pancake không trả danh sách đơn.")
        collected.extend(rows)
        _note_customers(rows)
        total_pages = int(payload.get("total_pages") or 1)
        if on_progress:
            on_progress(page_number, max(total_pages, 1), len(collected), len(names))
        page_number += 1

    grouped: dict[str, dict] = {}
    for order in collected:
        if page_id and str(order.get("page_id") or "") != page_id:
            continue
        ten = _order_name(order)
        ten_don = str(order.get("bill_full_name") or "").strip()
        status_code = order.get("status")
        try:
            status_label = ORDER_STATUSES.get(int(status_code), str(order.get("status_name") or status_code))
        except (TypeError, ValueError):
            status_label = str(order.get("status_name") or "")
        row = {
            "ten": ten,
            "ten_don": ten_don,
            "phone": str(order.get("bill_phone_number") or ""),
            "order_id": str(order.get("id") or ""),
            "page_id": str(order.get("page_id") or ""),
            "order_status": status_label,
            "inserted_at": str(order.get("inserted_at") or ""),
            "note": "",
        }
        if not ten:
            row["note"] = "Đơn không có tên — bỏ qua khi chạy."
            grouped[f"__empty__{row['order_id']}"] = row
            continue
        key = " ".join(ten.casefold().split())
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = row
        else:
            previous["note"] = (previous["note"] + " " if previous["note"] else "") + f"Trùng tên, giữ đơn {previous['order_id']}."
    return list(grouped.values())
