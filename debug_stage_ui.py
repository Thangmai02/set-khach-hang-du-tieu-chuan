"""Debug: mở hội thoại + dropdown giai đoạn, in cấu trúc option."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from meta_inbox import MetaInboxAutomation


def main() -> int:
    ten = sys.argv[1] if len(sys.argv) > 1 else "สุพิศ ทองมณี"
    bot = MetaInboxAutomation(login_timeout_sec=60, wait_ui=True)
    try:
        page = bot.start()
        bot._search_customer(ten)
        conv = bot._find_conversation(ten)
        print("conv found:", bool(conv))
        if not conv:
            return 1
        box = conv.bounding_box()
        print("conv box:", box)
        print("conv text:", (conv.inner_text() or "")[:200])
        conv.click()
        page.wait_for_timeout(2500)
        page.screenshot(path="logs/screenshots/debug_after_click.png", full_page=True)

        body = page.inner_text("body")
        print("has Giai đoạn:", "Giai đoạn khách hàng tiềm năng" in body)
        print("has Tiếp nhận:", "Tiếp nhận" in body)
        print("has Đánh dấu:", "Đánh dấu là khách hàng tiềm năng" in body)
        print("has Chia sẻ:", "Chia sẻ dữ liệu" in body)

        # Thử đánh dấu lead nếu cần
        mark = page.get_by_role("button", name="Đánh dấu là khách hàng tiềm năng")
        print("mark button count", mark.count())
        if mark.count() and mark.first.is_visible():
            mark.first.click()
            page.wait_for_timeout(2000)

        print("dropdown:", bot._read_dropdown_stage())
        bot._open_stage_dropdown()
        page.wait_for_timeout(1000)
        page.screenshot(path="logs/screenshots/debug_popup.png", full_page=True)

        info = page.evaluate(
            """() => {
              const out = {radios: [], texts: [], dialogs: []};
              for (const el of document.querySelectorAll('[role="radio"], [role="menuitemradio"], input[type="radio"]')) {
                const r = el.getBoundingClientRect();
                if (r.width < 1 || r.height < 1) continue;
                out.radios.push({
                  role: el.getAttribute('role'),
                  ariaChecked: el.getAttribute('aria-checked'),
                  name: (el.getAttribute('aria-label') || el.innerText || '').slice(0, 220),
                  tag: el.tagName,
                  x: Math.round(r.x), y: Math.round(r.y),
                  w: Math.round(r.width), h: Math.round(r.height),
                });
              }
              for (const el of document.querySelectorAll('div, span, label, li, p')) {
                const t = (el.innerText || '').trim();
                if (t === 'Đủ tiêu chuẩn' || t === 'Tiếp nhận' || t === 'Qualified' || t === 'Chia sẻ dữ liệu') {
                  const r = el.getBoundingClientRect();
                  if (r.width < 1 || r.height < 1) continue;
                  out.texts.push({
                    tag: el.tagName,
                    role: el.getAttribute('role'),
                    text: t,
                    x: Math.round(r.x), y: Math.round(r.y),
                    w: Math.round(r.width), h: Math.round(r.height),
                  });
                }
              }
              for (const el of document.querySelectorAll('[role="dialog"], [role="listbox"], [role="menu"], [role="presentation"]')) {
                const r = el.getBoundingClientRect();
                if (r.width < 1 || r.height < 1) continue;
                const txt = (el.innerText || '');
                if (!txt.includes('Đủ tiêu chuẩn') && !txt.includes('Chia sẻ') && !txt.includes('Tiếp nhận')) continue;
                out.dialogs.push({
                  role: el.getAttribute('role'),
                  text: txt.slice(0, 400),
                  x: Math.round(r.x), y: Math.round(r.y),
                  w: Math.round(r.width), h: Math.round(r.height),
                });
              }
              return out;
            }"""
        )
        Path("logs/screenshots/debug_popup.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(info, ensure_ascii=False, indent=2)[:5000])
        page.wait_for_timeout(1000)
    finally:
        bot.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
