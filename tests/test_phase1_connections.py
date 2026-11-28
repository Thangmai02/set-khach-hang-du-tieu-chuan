"""Phase 1: Pancake shops/pages và trạng thái kết nối. Không gọi API thật."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import connections
import pancake_client
import store


def _sample() -> dict:
    return {
        "success": True,
        "shops": [
            {
                "id": 10,
                "name": "Shop A",
                "pages": [
                    {"id": 111, "name": "Trùng tên", "platform": "facebook"},
                    {"id": "222", "name": "Trùng tên", "platform": "facebook"},
                    {"id": "333", "name": "Instagram", "platform": "instagram"},
                ],
            },
            {
                "id": "20",
                "name": "Shop B",
                "pages": [
                    {"id": "111", "name": "Trùng tên", "platform": "facebook"},
                ],
            },
        ],
    }


class ParseShopsTest(unittest.TestCase):
    def test_invalid_payload(self) -> None:
        with self.assertRaises(PermissionError):
            connections.parse_shops({"success": False, "message": "unauthorized"})

    def test_empty_shops(self) -> None:
        self.assertEqual(connections.parse_shops({"shops": []}), [])
        status = connections.pancake_status(True, [])
        self.assertEqual(status["status"], "empty")

    def test_many_pages_keep_distinct_ids(self) -> None:
        shops = connections.parse_shops(_sample())
        pages = shops[0]["pages"]
        self.assertEqual([page["id"] for page in pages], ["111", "222"])
        self.assertEqual(pages[0]["name"], pages[1]["name"])
        self.assertNotEqual(pages[0]["id"], pages[1]["id"])

    def test_same_page_id_can_exist_in_another_shop(self) -> None:
        shops = connections.parse_shops(_sample())
        self.assertEqual(shops[1]["pages"][0]["id"], "111")
        shop, page = connections.find_page(shops, "20", "111")
        self.assertEqual(shop["name"], "Shop B")
        self.assertEqual(page["id"], "111")

    def test_page_from_other_shop_is_rejected(self) -> None:
        shops = connections.parse_shops(_sample())
        with self.assertRaises(LookupError):
            connections.find_page(shops, "20", "222")

    def test_no_facebook_pages(self) -> None:
        shops = connections.parse_shops({
            "shops": [{"id": "1", "name": "Rỗng", "pages": [{"id": "9", "platform": "tiktok"}]}],
        })
        self.assertEqual(shops[0]["pages"], [])
        self.assertEqual(connections.pancake_status(True, shops)["status"], "no_pages")

    def test_missing_name_is_not_dropped(self) -> None:
        shops = connections.parse_shops({
            "shops": [{"id": "5", "name": "Shop", "pages": [{"id": "555", "platform": "facebook"}]}],
        })
        self.assertEqual(shops[0]["pages"][0]["name"], "555")


class ConnectionStatusTest(unittest.TestCase):
    def test_chrome_open_is_not_page_confirmed(self) -> None:
        status = connections.chrome_status_after_open(True)
        self.assertNotEqual(status["status"], "page_confirmed")
        self.assertFalse(status["confirmed"])

    def test_pancake_and_chrome_are_separate(self) -> None:
        pancake = connections.pancake_status(True, connections.parse_shops(_sample()))
        chrome = connections.chrome_status_after_open(False)
        self.assertEqual(pancake["status"], "connected")
        self.assertNotEqual(pancake["status"], chrome["status"])
        self.assertEqual(connections.meta_api_status()["status"], "not_granted")

    def test_saved_key_is_not_connected_until_shops_load(self) -> None:
        status = connections.pancake_status(True, None)
        self.assertEqual(status["status"], "saved")

    def test_page_url_rejects_non_numeric_id(self) -> None:
        with self.assertRaises(ValueError):
            connections.inbox_url_for("https://evil.example")
        self.assertIn("asset_id=123456", connections.inbox_url_for("123456"))


class SettingsFileTest(unittest.TestCase):
    def test_api_key_is_not_written_to_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pancake_settings.json"
            original = store.PANCAKE_SETTINGS
            original_meta = store.META_PAGE_FILE
            memory = {"value": ""}

            def save(key: str, target: str = "") -> None:
                memory["value"] = key

            def load(target: str = "") -> str:
                return memory["value"]

            store.PANCAKE_SETTINGS = path
            store.META_PAGE_FILE = Path(tmp) / "meta_page.json"
            saved_save = store.secrets_store.save_pancake_key
            saved_load = store.secrets_store.load_pancake_key
            store.secrets_store.save_pancake_key = save
            store.secrets_store.load_pancake_key = load
            try:
                store.save_settings("10", "secret-key")
                body = json.loads(path.read_text(encoding="utf-8"))
                self.assertNotIn("api_key", body)
                self.assertNotIn("secret-key", path.read_text(encoding="utf-8"))
                self.assertEqual(store.load_api_key(), "secret-key")
                store.save_selection("10", "Shop A", "111", "Trùng tên")
                again = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(again["page_id"], "111")
                self.assertNotIn("api_key", again)
            finally:
                store.PANCAKE_SETTINGS = original
                store.META_PAGE_FILE = original_meta
                store.secrets_store.save_pancake_key = saved_save
                store.secrets_store.load_pancake_key = saved_load

    def test_error_text_hides_api_key(self) -> None:
        self.assertNotIn("super-secret", pancake_client._sanitize("fail api_key=super-secret&x=1"))


if __name__ == "__main__":
    unittest.main()
