# Quản lý SSID tự động (Python + Netmiko + Web)

## Cài đặt (trong venv đã bật; có thêm openpyxl nên chạy lại lệnh này)
    pip install -r requirements.txt

## Chạy
| Việc | Lệnh |
|---|---|
| Web với AP thật (config.yaml) | `python webapp.py` rồi mở http://127.0.0.1:5000 |
| Web với AP giả lập (demo dự phòng, không cần máy ảo) | `python webapp.py --mock` |
| Dòng lệnh | `python ssid_manager.py apply --dry-run` / `apply --backup` / `list` / `history` / `snapshots` / `restore --only AP1 --snapshot <file>` |
| Kiểm thử không cần máy ảo | `python -m unittest test_offline -v` |

Web chỉ nhận kết nối từ máy này (127.0.0.1). Mật khẩu SSH nhập ở ô góc trên (chỉ giữ trong bộ nhớ) hoặc đặt `$env:SSH_PASSWORD`. `config.yaml` là cấu hình mẫu; thay passphrase trước khi dùng với thiết bị thật.

## Chức năng
- Ma trận SSID x AP, phát hiện AP thiếu / lệch / tạo dở, nút Đồng bộ.
- Thêm, sửa, xóa SSID và thêm, bỏ AP ngay trên web (ghi vào config.yaml, bản cũ ở config.yaml.bak).
- Dry-run, backup .rsc, kiểm tra sau cấu hình, nhật ký trực tiếp.
- Rollback tự động khi một lệnh lỗi giữa chừng.
- Lịch sử thay đổi (history.jsonl), snapshot tự chụp trước mỗi lần đổi và khôi phục.

- **Lịch bật/tắt SSID** (ví dụ SSID khách chỉ phát 07:30-17:30, thứ 2 đến thứ 6): lưu ở schedules.json, chạy khi web đang mở. Lịch chỉ tác động khi tới mốc giờ, không bật/tắt ngay lúc tạo. Nút Bật/Tắt trong ma trận dùng để bật/tắt ngay.
- **Xuất báo cáo Excel** (nút trên ma trận): tổng quan, ma trận SSID, thiết bị, lịch sử thay đổi, lịch bật/tắt. Không chứa mật khẩu.

## Lưu ý
- Passphrase Wi-Fi không được chứa các ký tự `" \ $ [ ] ?` và dấu backtick.
- Khôi phục snapshot ở chế độ real không hỗ trợ SSID WPA2 (snapshot không lưu mật khẩu).
- Ghi lại config.yaml sẽ làm mất các dòng chú thích (bản gốc nằm ở config.yaml.bak).
