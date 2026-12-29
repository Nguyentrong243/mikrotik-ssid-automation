# Tự động quản lý và cấu hình SSID trên nhiều Access Point

Hệ thống tự động hóa cấu hình Multi-SSID, VLAN (IEEE 802.1Q) và bảo mật Wi-Fi (`open` / `wpa2-psk`) đồng nhất trên nhiều Access Point MikroTik RouterOS, với `config.yaml` làm nguồn cấu hình chính. Dự án đi kèm Web Dashboard cục bộ, lịch bật/tắt SSID, rollback tự động và báo cáo Excel 5 sheet.

## Yêu cầu

- Python 3.10 trở lên.

## Cài đặt

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Chạy chương trình

| Mục đích | Lệnh |
|---|---|
| Web Dashboard (đọc `config.yaml`) | `python webapp.py`, sau đó mở <http://127.0.0.1:5000> |
| Web Dashboard giả lập, không cần máy ảo | `python webapp.py --mock` |
| Chạy thử CLI (dry-run) | `python ssid_manager.py apply --dry-run` |
| Áp dụng CLI kèm sao lưu `.rsc` | `python ssid_manager.py apply --backup` |
| Xem SSID, lịch sử, snapshot hoặc khôi phục | `python ssid_manager.py list` / `history` / `snapshots` / `restore --only AP1 --snapshot <file>` |
| Chạy 20 kiểm thử offline | `python -m unittest test_offline -v` |

Web chỉ lắng nghe trên `127.0.0.1` và bảo vệ các thao tác ghi bằng `X-Token`. Mật khẩu SSH có thể nhập ở góc trên bên phải (chỉ lưu trong RAM) hoặc đặt biến môi trường `$env:SSH_PASSWORD`.

`config.yaml` đi kèm là cấu hình mẫu ở chế độ `simulate`. Hãy cập nhật thiết bị, đặt `mode: real` và thay passphrase trước khi áp dụng lên thiết bị thật.

## Chức năng chính

- **Ma trận SSID × AP:** theo dõi trạng thái online/offline, phát hiện AP thiếu cấu hình, cấu hình lệch hoặc tạo dở (`partial`), và đồng bộ bằng một lần bấm.
- **Quản lý SSID và AP trên Web:** thêm, sửa, xóa SSID; thêm hoặc bỏ AP. Cấu hình được ghi nguyên tử vào `config.yaml`, bản trước đó lưu ở `config.yaml.bak`. Kiểm tra VLAN trùng ở form Web, API và CLI.
- **Vận hành an toàn:** dry-run che passphrase, xuất bản sao lưu `.rsc`, hậu kiểm cấu hình và xem nhật ký trực tiếp.
- **Rollback và snapshot:** tự dọn cấu hình tạo dở khi lệnh lỗi; chụp snapshot JSON trước mỗi lần thay đổi và hỗ trợ khôi phục.
- **Lịch bật/tắt SSID:** quy tắc lưu trong `schedules.json`, chạy khi Web đang mở và chỉ tác động tại thời điểm chuyển trạng thái. Có thể bật/tắt SSID ngay từ ma trận.
- **Báo cáo Excel 5 sheet:** tổng quan, ma trận SSID tô màu trạng thái, thiết bị, lịch sử thay đổi và lịch bật/tắt. Báo cáo không chứa mật khẩu.

## Cấu trúc dự án

```text
ssid-automation/
├── ssid_manager.py      # Lõi Netmiko, lệnh RouterOS, rollback và CLI
├── webapp.py            # Flask cục bộ (127.0.0.1:5000) và REST API
├── scheduler.py         # Lập lịch bật/tắt SSID theo giờ và thứ
├── report.py            # Xuất báo cáo Excel 5 sheet
├── fake_router.py       # RouterOS giả lập cho --mock và kiểm thử
├── test_offline.py      # 20 kiểm thử offline
├── config.yaml          # Cấu hình chính (Single Source of Truth)
├── schedules.json       # Quy tắc lập lịch
├── requirements.txt     # Các thư viện Python cần thiết
├── templates/
│   └── index.html       # Giao diện Web Dashboard
└── static/
    ├── app.js
    └── style.css
```

## Môi trường lab (tùy chọn)

- Oracle VirtualBox với máy ảo MikroTik CHR, card mạng `Bridged Adapter`, chế độ `simulate`, cổng trunk `ether1` và dịch vụ SSH bật trên cổng 22.
- IP mẫu: `AP1` (`192.168.1.201`), `AP2` (`192.168.1.202`), `AP3` (`192.168.1.203`).
- Không cần máy ảo để dùng giao diện giả lập và mô phỏng lỗi: `python webapp.py --mock`.

## Lưu ý

- Passphrase Wi-Fi (`wpa2-psk`) dài 8–63 ký tự và không được chứa `"`, `\`, `$`, `[`, `]`, `?` hoặc dấu backtick.
- Khôi phục snapshot ở chế độ `real` không hỗ trợ SSID WPA2 vì snapshot không lưu passphrase.
- Ghi `config.yaml` từ Web sẽ không giữ các dòng chú thích thủ công; bản sao trước đó được lưu ở `config.yaml.bak`.
