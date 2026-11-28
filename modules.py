"""Danh sách tool trong app.

Via và page là phiên dùng chung. Mọi tool chạy sau khi đã đăng nhập và đã chọn page.
Thêm tool mới bằng một mục trong MODULES, một màn data-module trong panel/index.html,
và API riêng trong panel.py nếu tool cần.
"""

MODULES = [
    {
        "id": "lead-stage",
        "name": "Giai đoạn Inbox",
        "blurb": "Lấy đơn Pancake và đặt giai đoạn trên Meta Inbox.",
    },
]
