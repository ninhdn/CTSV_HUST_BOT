# Bot Ping Hoạt Động CTSV HUST (Discord Webhook)

Bot Python theo dõi **toàn bộ** hoạt động mới trên [ctsv.hust.edu.vn](https://ctsv.hust.edu.vn/) và gửi thông báo chi tiết (kèm tiêu chí Điểm rèn luyện, địa điểm, hạn đăng ký, link biểu mẫu trích xuất từ mô tả, ảnh đại diện) ngay lập tức qua **Discord Webhook**.

## Tính năng chính

- **Không bỏ sót 1 mục nào**:
  - **Hoạt động & Sự kiện ĐRL**: Quét toàn bộ các trang của `Activity/GetPublishActivity` (không chỉ trang 1), tự động gọi `Activity/GetActivityById` để lấy đầy đủ **Tiêu chí cộng Điểm rèn luyện (`CriteriaLst`)**, người tạo, mô tả HTML sạch và toàn bộ link biểu mẫu (MSForm, Google Form, Facebook...).
  - **Học bổng** (`/hoc-bong/`): Quét `HWScholarship/GetApprovedScholarship` + chi tiết `GetScholarshipById` (giá trị, số lượng, hạn nộp, liên hệ, nội dung).
  - **Tuyển dụng & Việc làm** (`/danh-sach-tuyen-dung/`): Quét `HWRecruitment/GetPublishRecruitment` + chi tiết `GetRecruitmentById` (công ty, vị trí, mức lương, ngành, kỹ năng, hạn nộp).
  - **Sự kiện đặt vé** (`/dat-ve`): Quét `bknexus/Event/GetEvents` (bắt buộc có `token_bknexus` + `user_name` hoặc `sso_bearer_token`), ping ngay khi có sự kiện đặt vé mới hoặc khi sự kiện chuyển sang trạng thái **MỞ ĐẶT VÉ (`OPEN`)**.
  - **Chế độ đăng nhập nội bộ (tùy chọn)**: Khi bật `ctsv_auth`, bot quét thêm `/Activity/GetActivityByUser`, `Activitie/GetActivityBySemester` và **dò tuần tự `AId` tăng dần** (kèm cửa sổ dò lại ID bị khuyết) để bắt **100% cả các hoạt động nội bộ cấp Khoa/Trường/CLB/Lớp (`Publish = 0`)**.
  - **Phát hiện cập nhật hoạt động**: Tự động báo khi một hoạt động thay đổi hạn đăng ký, thời gian, địa điểm hoặc trạng thái.
  - **An toàn dữ liệu**: Chỉ đánh dấu đã gửi vào `state.db` (SQLite) **sau khi** Discord trả về thành công; tự động xử lý rate-limit (`429`) và retry nếu mạng chập chờn.

---

## 1. Cài đặt thư viện

Mở PowerShell tại `d:\Project 005`:

```powershell
.\.venv\Scripts\pip.exe install -r ctsv_bot\requirements.txt
```

*(Nếu chưa có `.venv`, tạo mới bằng `python -m venv .venv` rồi chạy lệnh trên.)*

---

## 2. Tạo Discord Webhook & cấu hình `config.json`

1. Trong Discord, vào **Server Settings → Integrations → Webhooks → New Webhook** (hoặc cài đặt của kênh muốn nhận tin → **Tích hợp → Webhook**).
2. Chọn kênh nhận thông báo, nhấn **Copy Webhook URL**.
3. Copy file mẫu thành file cấu hình thật:
   ```powershell
   Copy-Item ctsv_bot\config.example.json ctsv_bot\config.json
   ```
4. Mở `ctsv_bot\config.json` và dán `webhook_url` vừa copy vào mục `"discord"`.
   - Muốn tag người/role khi có hoạt động mới: điền `"mention": "@everyone"` hoặc `"<@USER_ID>"` hoặc `"<@&ROLE_ID>"`.
   - Muốn tách kênh riêng cho từng loại: điền thêm `activity_webhook_url`, `scholarship_webhook_url`, `recruitment_webhook_url` (để trống `""` sẽ dùng chung `webhook_url`).

---

## 3. (Tùy chọn) Bật chế độ quét hoạt động nội bộ (không sót 1 `AId` nào)

API công khai chỉ trả về các hoạt động được đánh dấu **Publish**. Để quét **cả các hoạt động nội bộ Khoa/CLB/Lớp**, bạn làm theo 3 bước sau:

1. Mở trình duyệt và đăng nhập vào [https://ctsv.hust.edu.vn/](https://ctsv.hust.edu.vn/).
2. Nhấn **F12** → chọn tab **Console**, dán dòng lệnh sau và nhấn **Enter**:
   ```javascript
   (() => {
     const getCookie = (n) => (document.cookie.match(new RegExp('(?:^|; )' + n + '=([^;]*)')) || [])[1] || '';
     console.log(JSON.stringify({
       enabled: true,
       user_name: decodeURIComponent(getCookie('UserName')),
       token_code: decodeURIComponent(getCookie('TokenCode')),
       token_bknexus: decodeURIComponent(getCookie('TokenBKNexus')),
       sso_bearer_token: localStorage.getItem('adal.idtoken') || ''
     }, null, 2));
   })();
   ```
3. Copy 4 trường `user_name`, `token_code`, `token_bknexus`, `sso_bearer_token` dán vào mục `"ctsv_auth"` trong `ctsv_bot\config.json` (hoặc đưa vào GitHub Secrets: `CTSV_USER_NAME`, `CTSV_TOKEN_CODE`, `CTSV_BKNEXUS_TOKEN`, `CTSV_SSO_BEARER_TOKEN`).
   - **Lưu ý riêng cho `/dat-ve`**: Trước khi chạy dòng lệnh trên, hãy mở qua trang `https://ctsv.hust.edu.vn/dat-ve` 1 lần để trình duyệt tự cấp cookie `TokenBKNexus`. Nếu chỉ dùng `/dat-ve` trên GitHub Actions, chỉ cần thêm 2 secret `CTSV_USER_NAME` và `CTSV_BKNEXUS_TOKEN` (thêm `CTSV_SSO_BEARER_TOKEN` để tự gia hạn khi hết hạn).

> **Lưu ý khi token hết hạn**: Khi phiên đăng nhập hết hạn (`RespCode=104`), bot sẽ gửi **1 thông báo cảnh báo duy nhất** lên Discord và **vẫn tiếp tục quét đầy đủ chế độ công khai**. Bạn chỉ cần dán `token_code` mới vào `config.json` — bot sẽ tự động nạp lại ở chu kỳ tiếp theo mà không cần tắt đi bật lại.

---

## 4. Các lệnh sử dụng

Chạy từ thư mục `d:\Project 005`:

1. **Kiểm tra kết nối API CTSV HUST & trạng thái token**:
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --check
   ```
2. **Gửi tin nhắn kiểm tra tới Discord Webhook**:
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --test-webhook
   ```
3. **Xem trước định dạng bằng 1 bài mới nhất thật từ CTSV**:
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --send-latest 1
   ```
4. **Khởi tạo cơ sở dữ liệu ban đầu** (lưu toàn bộ bài cũ vào `state.db` để không spam Discord):
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --init
   ```
5. **Chạy thử không gửi thật (Dry-run)**:
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --dry-run
   ```
6. **Chạy liên tục 24/7 trên máy** (mặc định quét mỗi 60 giây, tự giữ máy không Sleep nếu `prevent_sleep: true`):
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py
   ```
7. **Quét đúng 1 lần rồi thoát** (phù hợp đặt lịch trong **Windows Task Scheduler** mỗi 1–5 phút):
   ```powershell
   .\.venv\Scripts\python.exe ctsv_bot\bot.py --once
   ```

---

## 5. Chạy 24/7 miễn phí trên GitHub Actions (tắt máy tính vẫn quét)

Thư mục `ctsv_bot` đã tích hợp sẵn workflow `.github/workflows/ctsv_bot.yml` để chạy tự động trên server của GitHub mà không cần bật máy tính:

1. **Tạo repository mới trên GitHub** (VD đặt tên `ctsv-hust-bot`):
   - **Khuyến nghị chọn Public**: GitHub Actions miễn phí **không giới hạn phút**. Mỗi lượt chạy tự động theo lịch (`3,18,33,48 * * * *`) sẽ chạy liên tục **14 phút** (quét CTSV **mỗi 60 giây**), giúp ping gần như tức thì 24/7. Mọi Webhook URL và Token đều lưu trong **GitHub Secrets** (mã hóa, không bao giờ lộ ra ngoài).
   - **Nếu chọn Private**: GitHub giới hạn 2.000 phút miễn phí/tháng — hãy đổi lịch sang `3,33 * * * *` và đổi `--run-minutes 14` thành `--once` trong `.github/workflows/ctsv_bot.yml`.
2. **Đẩy riêng thư mục `ctsv_bot` lên GitHub** *(file `config.json` chứa webhook thật đã bị `.gitignore` chặn nên không bị đẩy lên)*:
   ```powershell
   cd "D:\Project 005\ctsv_bot"
   git init
   git add .
   git commit -m "Initial CTSV HUST bot"
   git branch -M main
   git remote add origin https://github.com/<TEN_GITHUB_CUA_BAN>/ctsv-hust-bot.git
   git push -u origin main
   ```
3. **Thêm Webhook vào GitHub Secrets**:
   - Trên GitHub, vào repo → **Settings → Secrets and variables → Actions → New repository secret**.
   - Tạo secret bắt buộc:
     - Name: `DISCORD_WEBHOOK_URL`
     - Secret: dán URL Discord Webhook của bạn.
   - *(Tùy chọn)* Thêm các secret khác nếu cần: `DISCORD_MENTION` (VD `@everyone` hoặc `<@USER_ID>`), `DISCORD_ACTIVITY_WEBHOOK_URL`, `DISCORD_SCHOLARSHIP_WEBHOOK_URL`, `DISCORD_RECRUITMENT_WEBHOOK_URL`, `DISCORD_TICKET_EVENT_WEBHOOK_URL`, `CTSV_BKNEXUS_TOKEN`, `CTSV_AUTH_ENABLED` (`true`), `CTSV_USER_NAME`, `CTSV_TOKEN_CODE`, `CTSV_SSO_BEARER_TOKEN`, `CTSV_SEMESTER`.
4. **Bật quyền ghi cho Workflow** (để bot tự lưu `state.db` vào nhánh riêng `bot-state`):
   - Vào **Settings → Actions → General → Workflow permissions** → chọn **Read and write permissions** → nhấn **Save**.
5. **Chạy khởi tạo lần đầu**:
   - Vào tab **Actions → CTSV HUST Bot → Run workflow** → chọn `action: init` → bấm **Run workflow**.
   - Sau đó có thể chạy thêm `action: test-webhook` để xác nhận. Từ đó trở đi GitHub sẽ tự quét 24/7 ngay cả khi bạn tắt máy!
