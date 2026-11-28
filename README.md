# Meta Lead Stage Updater

Tool Python + Playwright tự động set **giai đoạn khách hàng tiềm năng** trên Meta Business Suite Inbox theo danh sách Excel.

## Yêu cầu

- Python 3.10+
- Tài khoản Meta Business Suite đã có quyền Inbox
- Lần đầu cần **đăng nhập thủ công** trên cửa sổ trình duyệt (session được lưu lại)

## Cài đặt

```bash
cd meta-lead-stage
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium
```

## Chuẩn bị file Excel

File cần 2 cột (header dòng 1):

| ten | giai_doan |
|-----|-----------|
| Wit Maboro | Đủ tiêu chuẩn |
| Nguyen Van A | Tiếp nhận |

- `ten`: tên khách hiển thị trên Inbox (khớp với danh sách hội thoại)
- `giai_doan`: đúng chữ trên UI Meta (ví dụ: `Tiếp nhận`, `Đủ tiêu chuẩn`, `Đã chuyển đổi`)

File mẫu: [`data/mau_khach_hang.xlsx`](data/mau_khach_hang.xlsx)

## Cách chạy

Trên Windows, double-click [`Chay.bat`](Chay.bat). File này chạy danh sách `data/mau_khach_hang.xlsx`.

Hoặc trong terminal:

```bash
python main.py --excel data/mau_khach_hang.xlsx
```

Delay ngẫu nhiên giữa các khách mặc định 2–5 giây. Có thể đổi khi chạy:

```bash
python main.py --excel data/danh_sach.xlsx --delay-min 2 --delay-max 5
```

Chỉnh thêm thời gian chờ UI trong [`config.py`](config.py) (`WAIT_AFTER_SEARCH_MS`, `WAIT_AFTER_CONV_CLICK_MS`, `WAIT_AFTER_STAGE_CLICK_MS`, …).

### Lần đầu đăng nhập

1. Tool mở một cửa sổ Chrome (hoặc Chromium) với persistent context, profile lưu tại `browser_data/session/`
2. Đăng nhập Meta / Business Suite trên cửa sổ đó
3. Vào được **Hộp thư (Inbox)** — khi ô search hiện, tool tự tiếp tục; nếu terminal đang chờ thì nhấn **Enter** một lần
4. Tool lần lượt từng dòng Excel: search tên, mở hội thoại, chọn giai đoạn, ghi log, rồi đợi ngẫu nhiên 2–5 giây
5. Các lần sau thường không cần login lại (session giữ trong `browser_data/session/`)

## Kết quả & log

- Console in từng khách: `success` / `not_found` / `error`
- File CSV: `logs/results_YYYYMMDD_HHMMSS.csv`
- Khi lỗi UI: ảnh chụp tại `logs/screenshots/`

| status | Ý nghĩa |
|--------|---------|
| success | Đã chọn giai đoạn |
| not_found | Không tìm thấy hội thoại trùng tên |
| error | Timeout, selector đổi, hoặc lỗi khác |

## Cấu trúc project

```
meta-lead-stage/
  Chay.bat
  main.py
  meta_inbox.py
  excel_reader.py
  config.py
  requirements.txt
  data/mau_khach_hang.xlsx
  browser_data/session/  # session đăng nhập của tool
  logs/                  # kết quả chạy
```

## Lưu ý

- Meta có thể đổi giao diện bất kỳ lúc nào → nếu selector hỏng, chỉnh trong `config.py` / `meta_inbox.py`, xem screenshot trong `logs/screenshots/`
- Nếu nhiều hội thoại trùng tên, tool chọn **kết quả đầu tiên**
- Dùng delay 2–5 giây và chạy tuần tự để giảm rủi ro bị hạn chế
- Chỉ dùng trên tài khoản / Page bạn có quyền quản lý; tuân thủ điều khoản Meta
- Không chạy headless lần đầu: cần nhìn thấy trình duyệt để login

## Xử lý sự cố nhanh

| Hiện tượng | Việc cần làm |
|------------|--------------|
| Không tìm thấy ô search | Mở Inbox đúng URL, đảm bảo ngôn ngữ UI (tool ưu tiên tiếng Việt) |
| `not_found` dù có tên | Kiểm tra chính tả cột `ten`, thử search tay trên Inbox |
| Không mở được dropdown giai đoạn | Mở hội thoại tay, xem label stage hiện tại, cập nhật `KNOWN_STAGES` trong `config.py` |
| Session hết hạn | Xóa thư mục `browser_data/session/` rồi chạy lại và login mới |
