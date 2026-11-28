"""Lưu page, cấu hình Pancake và trạng thái từng tên."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from config import DATA_DIR, META_PAGE_FILE, PAGES_FILE, PANCAKE_SETTINGS, QUEUE_DB
import secrets_store

_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(QUEUE_DB, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page_name TEXT,
            page_id TEXT,
            giai_doan TEXT,
            created_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER,
            ten TEXT,
            ten_don TEXT,
            phone TEXT,
            order_id TEXT,
            page_id TEXT,
            order_status TEXT,
            inserted_at TEXT,
            giai_doan TEXT,
            note TEXT,
            status TEXT,
            message TEXT,
            checked_stage TEXT,
            updated_at TEXT
        )
        """
    )
    conn.commit()
    return conn


def _blank_settings() -> dict:
    return {"shop_id": "", "shop_name": "", "page_id": "", "page_name": ""}


def _read_settings_file() -> dict:
    if not PANCAKE_SETTINGS.exists():
        return {}
    try:
        data = json.loads(PANCAKE_SETTINGS.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_settings_file(payload: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    public = {
        "shop_id": str(payload.get("shop_id") or ""),
        "shop_name": str(payload.get("shop_name") or ""),
        "page_id": str(payload.get("page_id") or ""),
        "page_name": str(payload.get("page_name") or ""),
    }
    PANCAKE_SETTINGS.write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding="utf-8")


def load_settings() -> dict:
    """Chỉ dữ liệu không nhạy cảm. API key không nằm trong file."""
    data = _read_settings_file()
    legacy = str(data.get("api_key") or "").strip()
    if legacy:
        try:
            secrets_store.save_pancake_key(legacy)
            data = {key: value for key, value in data.items() if key != "api_key"}
            _write_settings_file(data)
        except secrets_store.SecretStoreError:
            pass
    return {
        "shop_id": str(data.get("shop_id") or ""),
        "shop_name": str(data.get("shop_name") or ""),
        "page_id": str(data.get("page_id") or ""),
        "page_name": str(data.get("page_name") or ""),
    }


def load_api_key() -> str:
    data = _read_settings_file()
    legacy = str(data.get("api_key") or "").strip()
    if legacy:
        load_settings()
    try:
        return secrets_store.load_pancake_key()
    except OSError:
        return ""


def save_settings(shop_id: str, api_key: str) -> None:
    if api_key.strip():
        secrets_store.save_pancake_key(api_key.strip())
    current = load_settings()
    _write_settings_file({
        "shop_id": shop_id.strip() or current["shop_id"],
        "shop_name": current["shop_name"],
        "page_id": current["page_id"],
        "page_name": current["page_name"],
    })


def save_selection(shop_id: str, shop_name: str, page_id: str, page_name: str) -> dict:
    payload = {
        "shop_id": shop_id.strip(),
        "shop_name": shop_name.strip(),
        "page_id": page_id.strip(),
        "page_name": page_name.strip(),
    }
    _write_settings_file(payload)
    save_meta_page(payload["page_name"], payload["page_id"])
    return payload


def load_meta_page() -> dict:
    if not META_PAGE_FILE.exists():
        return {"name": "", "page_id": ""}
    try:
        data = json.loads(META_PAGE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"name": "", "page_id": ""}
    if not isinstance(data, dict):
        return {"name": "", "page_id": ""}
    return {
        "name": str(data.get("name") or ""),
        "page_id": str(data.get("page_id") or ""),
    }


def save_meta_page(name: str, page_id: str) -> dict:
    payload = {"name": name.strip(), "page_id": page_id.strip()}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    META_PAGE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def load_pages() -> list[dict]:
    if not PAGES_FILE.exists():
        return []
    try:
        data = json.loads(PAGES_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    pages = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        page_id = str(item.get("page_id") or "").strip()
        if name and page_id:
            pages.append({"name": name, "page_id": page_id})
    return pages


def save_pages(pages: list[dict]) -> list[dict]:
    clean = []
    seen = set()
    for item in pages:
        name = str(item.get("name") or "").strip()
        page_id = str(item.get("page_id") or "").strip()
        if not name or not page_id or page_id in seen:
            continue
        seen.add(page_id)
        clean.append({"name": name, "page_id": page_id})
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PAGES_FILE.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean


def replace_batch(page_name: str, page_id: str, giai_doan: str, rows: list[dict]) -> int:
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO batches (page_name, page_id, giai_doan, created_at) VALUES (?, ?, ?, ?)",
                (page_name, page_id, giai_doan, _now()),
            )
            batch_id = int(cur.lastrowid)
            for row in rows:
                ten = str(row.get("ten") or "").strip()
                status = "bo_qua" if not ten else "xem_truoc"
                conn.execute(
                    """
                    INSERT INTO items (
                        batch_id, ten, ten_don, phone, order_id, page_id, order_status,
                        inserted_at, giai_doan, note, status, message, checked_stage, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?)
                    """,
                    (
                        batch_id,
                        ten,
                        str(row.get("ten_don") or ""),
                        str(row.get("phone") or ""),
                        str(row.get("order_id") or ""),
                        str(row.get("page_id") or page_id),
                        str(row.get("order_status") or ""),
                        str(row.get("inserted_at") or ""),
                        giai_doan,
                        str(row.get("note") or ""),
                        status,
                        _now(),
                    ),
                )
            conn.commit()
            return batch_id
        finally:
            conn.close()


def latest_batch() -> dict | None:
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM batches ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            return dict(row)
        finally:
            conn.close()


def items_of(batch_id: int) -> list[dict]:
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM items WHERE batch_id = ? ORDER BY id",
                (batch_id,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def set_status(item_id: int, status: str, message: str = "", checked_stage: str = "") -> None:
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                """
                UPDATE items
                SET status = ?, message = ?, checked_stage = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, message, checked_stage, _now(), item_id),
            )
            conn.commit()
        finally:
            conn.close()


def mark_queued(batch_id: int, item_ids: list[int], giai_doan: str) -> int:
    with _LOCK:
        conn = _connect()
        try:
            count = 0
            for item_id in item_ids:
                cur = conn.execute(
                    """
                    UPDATE items
                    SET status = 'queued', giai_doan = ?, message = '', updated_at = ?
                    WHERE id = ? AND batch_id = ? AND ten != ''
                    """,
                    (giai_doan, _now(), item_id, batch_id),
                )
                count += cur.rowcount
            conn.commit()
            return count
        finally:
            conn.close()


def requeue(batch_id: int, statuses: list[str]) -> int:
    if not statuses:
        return 0
    marks = ",".join("?" for _ in statuses)
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute(
                f"""
                UPDATE items
                SET status = 'queued', message = '', updated_at = ?
                WHERE batch_id = ? AND status IN ({marks}) AND ten != ''
                """,
                (_now(), batch_id, *statuses),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


def queued_items(batch_id: int) -> list[dict]:
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM items WHERE batch_id = ? AND status = 'queued' ORDER BY id",
                (batch_id,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def set_queued_stage(batch_id: int, giai_doan: str) -> None:
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE items SET giai_doan = ? WHERE batch_id = ? AND status = 'queued'",
                (giai_doan, batch_id),
            )
            conn.commit()
        finally:
            conn.close()


def counts(batch_id: int) -> dict[str, int]:
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM items WHERE batch_id = ? GROUP BY status",
                (batch_id,),
            ).fetchall()
            return {row["status"]: row["n"] for row in rows}
        finally:
            conn.close()
