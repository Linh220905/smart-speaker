# SmartSpeaker API (FastAPI + PayOS/VietQR + Xiaozhi ESP32-C3 WebSocket)

Backend Python/FastAPI cho loa thông báo chuyển khoản (kiểu Tingbox / MoMo) với độ trễ cực thấp (**Zero-Delay Chunk Concatenation < 35ms**):
- **Giọng đọc thuần Việt**: 21 chunk dựng sẵn bằng Google Cloud **`vi-VN-Neural2-A`** (`LINEAR16 24kHz`), tự động nối mọi mệnh giá tiền (Token-Aware Stitching + peak-safe limiter chống bể tiếng + tiếng chuông *ting-ting*).
- **Stream realtime xuống ESP32-C3**: WebSocket chuẩn **Xiaozhi** (`hello` → `tts start` → `tts sentence_start` → binary Opus 24kHz mono 60ms/frame có pacing → `tts stop`), kèm heartbeat keepalive 30s và hàng đợi FIFO.
- **Thanh toán**: Hỗ trợ cả **1 mã QR tĩnh in dán lên loa** (khách quét nhập số tiền tuỳ ý) và **PayOS payment link** (đơn hàng động).

---

## 1. Chạy server

```bash
source .venv/bin/activate
python run.py
```

Swagger UI: `http://localhost:8000/docs`

---

## 2. Tạo 1 mã QR tĩnh để in dán lên loa

### Bước A: Điền thông tin tài khoản nhận tiền vào `.env`
Mở [.env](file:///home/linh/Documents/SmartSpeaker/.env) và điền số tài khoản ngân hàng đã liên kết PayOS / nhận biến động số dư:
```env
VIETQR_BANK_ID=MB
VIETQR_ACCOUNT_NO=SO_TAI_KHOAN_CUA_BAN
VIETQR_ACCOUNT_NAME=TEN CHU TAI KHOAN
```

### Bước B: Mở trang in tem QR dán loa
Truy cập trình duyệt (có thể truyền trực tiếp qua URL nếu chưa điền `.env`):
```
http://localhost:8000/api/v1/payments/static-qr/print?bank_id=MB&account_no=SO_TAI_KHOAN&account_name=TEN_CHU_TK&shop_name=TEN_QUAN
```
Nhấn **In tem QR dán lên loa (`Ctrl+P`)** → in ra dán thẳng lên thân loa. Mã QR này **không cố định số tiền**, khách chỉ việc quét và nhập số tiền bất kỳ.

*(Nếu có nhiều loa, truyền thêm `&content=LOA01&device_id=<MAC_ESP32>` tại `/api/v1/payments/static-qr` để tự động định tuyến đúng loa theo nội dung chuyển khoản; nếu chỉ có 1 loa thì bỏ trống, server tự phát ra loa đang kết nối).*

---

## 3. Hướng dẫn Setup Webhook trên PayOS

1. **Public server ra HTTPS** (PayOS bắt buộc webhook là HTTPS):
   - Dùng **Cloudflare Tunnel** (miễn phí, ổn định):
     ```bash
     cloudflared tunnel --url http://localhost:8000
     ```
   - Hoặc **ngrok**:
     ```bash
     ngrok http 8000
     ```
   - Giả sử URL public nhận được là: `https://loa.domain-cua-ban.com`

2. **Đăng ký Webhook URL với PayOS** (chọn 1 trong 2 cách):
   - **Cách 1 (trên Dashboard PayOS)**:
     1. Vào [my.payos.vn](https://my.payos.vn) → chọn **Kênh thanh toán** đang dùng (`PAYOS_CLIENT_ID` trong `.env`).
     2. Vào mục **Cài đặt Webhook** → dán URL:
        ```
        https://loa.domain-cua-ban.com/api/v1/webhooks/payos
        ```
     3. Bấm **Lưu / Kiểm tra kết nối** (API đã xử lý sẵn test ping `orderCode=123` nên sẽ báo thành công ngay).
   - **Cách 2 (gọi API 1 phát từ Swagger / curl)**:
     ```bash
     curl -X POST http://localhost:8000/api/v1/payments/payos/confirm-webhook \
       -H "Content-Type: application/json" \
       -d '{"webhook_url": "https://loa.domain-cua-ban.com/api/v1/webhooks/payos"}'
     ```

3. **Lưu ý quan trọng về QR tĩnh (khách tự nhập số tiền) với PayOS vs SePay/Casso**:
   - **PayOS Webhook mặc định** bắn về khi khách thanh toán qua **link/QR tạo từ PayOS** (`POST /api/v1/payments/payos/create`) hoặc **QR tĩnh do PayOS cấp trong kênh thanh toán**.
   - Nếu bạn in **VietQR tĩnh trực tiếp số tài khoản ngân hàng** (khách quét chuyển khoản thẳng vào STK không qua đơn PayOS), ngân hàng không báo qua PayOS — lúc đó bạn chỉ cần bật **SePay** (miễn phí cho cá nhân/cửa hàng nhỏ) hoặc **Casso** trỏ Webhook URL về:
     ```
     https://loa.domain-cua-ban.com/api/v1/webhooks/vietqr
     ```
     với header `Authorization: Apikey <WEBHOOK_SECRET>` (hoặc `X-Webhook-Secret: <WEBHOOK_SECRET>`). Server đã hỗ trợ sẵn cả 2 endpoint `/webhooks/payos` và `/webhooks/vietqr`!

---

## 4. Kết nối ESP32-C3 (Xiaozhi firmware)
- Trỏ WebSocket URL của ESP32-C3 tới: `ws://<SERVER_IP>:8000/` (hoặc `wss://loa.domain-cua-ban.com/ws`).
- Kiểm tra loa đã online chưa: `GET /api/v1/speaker/devices`.
- Bắn thử thông báo giao dịch mẫu ra loa ngay không cần chuyển tiền thật:
  ```bash
  curl -X POST http://localhost:8000/api/v1/speaker/announce \
    -H "Content-Type: application/json" \
    -d '{"amount": 30000}'
  ```
