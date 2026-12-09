# CTSV HUST Bot — Thông Báo Hoạt Động Mới Qua Discord

Bot Python tự động theo dõi **toàn bộ** hoạt động, học bổng, tuyển dụng và sự kiện đặt vé mới trên [ctsv.hust.edu.vn](https://ctsv.hust.edu.vn/), gửi thông báo chi tiết tức thì vào server **Discord** của bạn qua Webhook.

## Tính năng chính

- **Hoạt động & Sự kiện ĐRL (`/danh-sach-su-kien/`)**: Quét toàn bộ các trang của `Activity/GetPublishActivity`, tự gọi `Activity/GetActivityById` để lấy đủ **Tiêu chí cộng Điểm rèn luyện (`CriteriaLst`)**, người tạo, thời gian, địa điểm, hạn đăng ký, ảnh đại diện và tự trích xuất mọi link biểu mẫu (MSForm, Google Form, Facebook...).
- **Học bổng (`/hoc-bong/`)**: Quét `HWScholarship/GetApprovedScholarship` + chi tiết `GetScholarshipById` (giá trị, số lượng, hạn nộp, thông tin liên hệ, nội dung).
- **Tuyển dụng & Việc làm (`/danh-sach-tuyen-dung/`)**: Quét `HWRecruitment/GetPublishRecruitment` + chi tiết `GetRecruitmentById` (doanh nghiệp, vị trí, mức lương, ngành, kỹ năng, hạn ứng tuyển).
- **Sự kiện đặt vé (`/dat-ve`)** *(cần đăng nhập)*: Quét `bknexus/Event/GetEvents`, ping ngay khi có sự kiện đặt vé mới hoặc khi sự kiện chuyển trạng thái sang **Đang mở đặt vé (`OPEN`)** (kèm địa điểm, hạn đặt vé, số chỗ còn lại).
- **Hoạt động nội bộ Khoa / CLB / Lớp (`Publish = 0`)** *(tùy chọn, cần đăng nhập)*: Quét thêm `/Activity/GetActivityByUser`, `Activitie/GetActivityBySemester` và **dò tuần tự `AId` tăng dần** (kèm cửa sổ dò lại ID khuyết) để không bỏ sót bất kỳ hoạt động nào.
- **Phát hiện cập nhật**: Tự báo khi hoạt động thay đổi hạn đăng ký, thời gian, địa điểm hoặc trạng thái.
- **An toàn dữ liệu**: Lưu trạng thái bằng SQLite (`state.db`), chỉ đánh dấu đã gửi **sau khi** Discord trả về thành công; tự xử lý rate-limit (`429`) và retry khi lỗi mạng.

---

## Cách 1 (Khuyên dùng): Chạy 24/7 miễn phí trên GitHub Actions + `cron-job.org`

> **Không cần cài Python hay mở máy tính!** Toàn bộ bot chạy miễn phí trên server GitHub (khi repo ở chế độ **Public**), mọi Webhook và Token đều được mã hóa trong **GitHub Secrets**.

### Bước 1: Fork repository về GitHub của bạn
1. Nhấn nút **Fork** ở góc trên bên phải repository này để sao chép về tài khoản GitHub của bạn (giữ chế độ **Public** để GitHub Actions miễn phí không giới hạn phút).
   - *(Nếu bạn muốn dùng repo **Private**: GitHub chỉ miễn phí 2.000 phút/tháng — hãy sửa `.github/workflows/ctsv_bot.yml` đổi `--run-minutes 14` thành `--once` và đặt lịch 30 phút/lần.)*

### Bước 2: Tạo Discord Webhook
1. Mở server Discord của bạn → chọn kênh muốn nhận thông báo → bấm biểu tượng **⚙️ (Chỉnh sửa kênh / Edit Channel)**.
2. Vào **Tích hợp (Integrations)** → **Webhook (Webhooks)** → **Tạo Webhook (New Webhook)**.
3. Đặt tên (VD `CTSV HUST Bot`) → bấm **Sao chép URL Webhook (Copy Webhook URL)**.
   - Link có dạng: `https://discord.com/api/webhooks/.../...`

### Bước 3: Thêm Secrets trên GitHub
Vào repo vừa fork của bạn → **Settings → Secrets and variables → Actions → New repository secret**:

| Tên Secret | Bắt buộc? | Giá trị |
| :--- | :---: | :--- |
| `DISCORD_WEBHOOK_URL` | **Có** | URL Discord Webhook vừa copy ở Bước 2 |
| `DISCORD_MENTION` | Tùy chọn | Tag khi có bài mới: `@everyone`, `<@USER_ID>` hoặc `<@&ROLE_ID>` |
| `DISCORD_ACTIVITY_WEBHOOK_URL` | Tùy chọn | Webhook kênh riêng cho Hoạt động ĐRL (để trống sẽ dùng chung) |
| `DISCORD_SCHOLARSHIP_WEBHOOK_URL` | Tùy chọn | Webhook kênh riêng cho Học bổng |
| `DISCORD_RECRUITMENT_WEBHOOK_URL` | Tùy chọn | Webhook kênh riêng cho Tuyển dụng |
| `DISCORD_TICKET_EVENT_WEBHOOK_URL` | Tùy chọn | Webhook kênh riêng cho Đặt vé `/dat-ve` |
| `CTSV_USER_NAME` | Cho `/dat-ve` / nội bộ | Tên đăng nhập lấy từ cookie `UserName` (xem mục [Lấy Token CTSV](#hướng-dẫn-lấy-token-ctsv-cho-dat-ve-và-hoạt-động-nội-bộ)) |
| `CTSV_BKNEXUS_TOKEN` | Cho `/dat-ve` | Cookie `TokenBKNexus` để quét trang `/dat-ve` |
| `CTSV_SSO_BEARER_TOKEN` | Khuyên thêm | `adal.idtoken` giúp bot tự gia hạn `TokenBKNexus` khi hết hạn |
| `CTSV_AUTH_ENABLED` | Cho hoạt động nội bộ | Điền `true` để bật quét hoạt động nội bộ + dò `AId` liên tục |
| `CTSV_TOKEN_CODE` | Cho hoạt động nội bộ | Cookie `TokenCode` trên `ctsv.hust.edu.vn` |
| `CTSV_SEMESTER` | Tùy chọn | Học kỳ muốn quét thêm (VD `2026-1`) |

### Bước 4: Bật quyền ghi cho GitHub Actions
Để bot tự lưu file `state.db` vào nhánh riêng `bot-state`:
- Vào **Settings → Actions → General** → kéo xuống mục **Workflow permissions** → chọn **Read and write permissions** → bấm **Save**.

### Bước 5: Khởi tạo dữ liệu lần đầu & kiểm tra
1. Vào tab **Actions** trên repo của bạn (nếu GitHub hỏi xác nhận bật Actions cho repo fork, bấm **I understand my workflows, go ahead and enable them**).
2. Chọn workflow **CTSV HUST Bot** ở cột trái → bấm **Run workflow** → chọn `action: init` → bấm **Run workflow**.
   - Bước này lưu toàn bộ bài hiện có vào `state.db` để không spam hàng trăm bài cũ.
3. Sau khi có dấu tích xanh, bạn có thể bấm **Run workflow** chọn `test-webhook` hoặc `send-latest` để kiểm tra tin nhắn hiện trên Discord.

### Bước 6: Bật lịch chạy chuẩn 24/7 bằng `cron-job.org` (miễn phí)
Bộ hẹn giờ `schedule:` mặc định của GitHub Actions thường bị trễ hoặc bỏ lượt nhiều giờ trên repo mới. Để bot chạy **đều đặn 96 phiên/ngày**, mỗi phiên **14 phút** (quét CTSV **mỗi 60 giây**):

1. **Tạo GitHub Fine-grained Token**:
   - Mở [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new).
   - **Token name**: `cron-ctsv-bot` | **Expiration**: `90 days` hoặc `Custom`.
   - **Repository access**: chọn **Only select repositories** → chọn repo bot của bạn.
   - **Permissions → Repository permissions → Actions**: chọn **Read and write**.
   - Bấm **Generate token** và copy chuỗi `github_pat_...`.
2. **Tạo lịch trên [console.cron-job.org](https://console.cron-job.org/)** (tạo tài khoản miễn phí) → bấm **CREATE CRONJOB**:
   - Tab **COMMON**:
     - **Title**: `CTSV HUST Bot`
     - **URL** *(thay `<TEN_GITHUB>` và `<TEN_REPO>` bằng thông tin của bạn)*:
       ```text
       https://api.github.com/repos/<TEN_GITHUB>/<TEN_REPO>/actions/workflows/ctsv_bot.yml/dispatches
       ```
     - **Execution schedule**: chọn **Every 15 minutes**
   - Tab **ADVANCED**:
     - **Request method**: **`POST`**
     - **Headers** (thêm 3 dòng):
       - `Accept` → `application/vnd.github+json`
       - `Authorization` → `Bearer <DÁN_TOKEN_github_pat_CỦA_BẠN>` *(chú ý có **1 dấu cách** sau `Bearer`; nếu form báo quá dài có thể dùng `token <TOKEN>`)*
       - `Content-Type` → `application/json`
     - **Request body**:
       ```json
       {"ref":"main","inputs":{"action":"watch"}}
       ```
3. Bấm **TEST RUN** — thấy trả về **`204 No Content`** và tab Actions trên GitHub lập tức chạy là thành công → bấm **CREATE** để lưu.

---

## Cách 2: Chạy trực tiếp trên máy cá nhân (Windows / macOS / Linux)

Yêu cầu: **Python 3.10+** đã cài đặt trên máy.

### 1. Tải mã nguồn & cài thư viện

```bash
git clone https://github.com/<TEN_GITHUB>/<TEN_REPO>.git
cd <TEN_REPO>
python -m venv .venv
```

Kích hoạt môi trường ảo và cài thư viện:
- **Windows (PowerShell)**:
  ```powershell
  .\.venv\Scripts\pip.exe install -r requirements.txt
  ```
- **macOS / Linux**:
  ```bash
  .venv/bin/pip install -r requirements.txt
  ```

### 2. Tạo file cấu hình `config.json`

- **Windows (PowerShell)**:
  ```powershell
  Copy-Item config.example.json config.json
  ```
- **macOS / Linux**:
  ```bash
  cp config.example.json config.json
  ```

Mở `config.json` và điền `"webhook_url"` của Discord (tùy chọn điền thêm `"mention"`, webhook kênh riêng hoặc mục `"ctsv_auth"`).

### 3. Các lệnh chạy

*(Trên Windows thay `python` bằng `.\.venv\Scripts\python.exe`; trên macOS/Linux dùng `.venv/bin/python`.)*

```bash
# 1. Kiểm tra kết nối API CTSV HUST, trạng thái token và state.db
python bot.py --check

# 2. Gửi tin nhắn kiểm tra tới Discord Webhook
python bot.py --test-webhook

# 3. Xem trước định dạng bằng 1 bài mới nhất thật từ CTSV
python bot.py --send-latest 1

# 4. Lưu toàn bộ bài cũ vào state.db (chạy 1 lần đầu để không spam)
python bot.py --init

# 5. Chạy thử không gửi thật và không ghi DB
python bot.py --dry-run

# 6. Chạy liên tục trên máy (quét mỗi 60 giây, tự giữ Windows không Sleep)
python bot.py

# 7. Quét đúng 1 vòng rồi thoát (phù hợp Task Scheduler / cron)
python bot.py --once

# 8. Quét liên tục trong M phút rồi thoát gọn
python bot.py --run-minutes 14 --interval-seconds 60
```

---

## Hướng dẫn lấy Token CTSV (cho `/dat-ve` và hoạt động nội bộ)

Các mục công khai (Sự kiện công khai, Học bổng, Tuyển dụng) chạy **không cần đăng nhập**. Riêng trang **Đặt vé (`/dat-ve`)** và các **hoạt động nội bộ Khoa/CLB/Lớp (`Publish = 0`)** bắt buộc đăng nhập tài khoản sinh viên Office 365:

1. Mở trình duyệt, đăng nhập vào [https://ctsv.hust.edu.vn/](https://ctsv.hust.edu.vn/) và **mở qua trang [https://ctsv.hust.edu.vn/dat-ve](https://ctsv.hust.edu.vn/dat-ve) 1 lần** để trình duyệt tự cấp cookie `TokenBKNexus`.
2. Nhấn **F12** → chọn tab **Console**.
   - *Lưu ý*: Lần đầu dán code vào Console, Chrome/Edge sẽ chặn và yêu cầu xác nhận — chỉ cần gõ **`cho phép dán`** (hoặc **`allow pasting`** nếu dùng tiếng Anh) rồi nhấn **Enter**.
3. Dán đoạn lệnh sau vào Console và nhấn **Enter**:
   ```javascript
   (() => {
     const getCookie = (n) => (document.cookie.match(new RegExp('(?:^|; )' + n + '=([^;]*)')) || [])[1] || '';
     console.log(JSON.stringify({
       CTSV_USER_NAME: decodeURIComponent(getCookie('UserName')),
       CTSV_TOKEN_CODE: decodeURIComponent(getCookie('TokenCode')),
       CTSV_BKNEXUS_TOKEN: decodeURIComponent(getCookie('TokenBKNexus')),
       CTSV_SSO_BEARER_TOKEN: localStorage.getItem('adal.idtoken') || ''
     }, null, 2));
   })();
   ```
4. Copy các giá trị in ra để dán vào **GitHub Secrets** (Cách 1) hoặc mục `"ctsv_auth"` trong `config.json` (Cách 2).

> **Khi token hết hạn**: Bot sẽ gửi **1 cảnh báo im lặng (không `@everyone`)** lên Discord và **vẫn tiếp tục quét đầy đủ các mục công khai**. Khi bạn cập nhật token mới vào `config.json` (hoặc GitHub Secrets), bot sẽ tự động quét lại bình thường.

### (Tùy chọn) Tự động gia hạn `TokenBKNexus` mỗi 8 giờ trên Windows

Vì `TokenBKNexus` của trang `/dat-ve` hết hạn sau ~12 giờ, bạn có thể bật script tự gia hạn chạy ngầm trên Windows (dùng profile Chrome đã tích **"Duy trì đăng nhập"** Office 365) để tự đẩy token mới lên **GitHub Secrets**:

1. Cài thêm thư viện local (`playwright` và `PyNaCl`):
   ```powershell
   pip install -r requirements-local.txt
   ```
2. Tạo Fine-grained PAT trên GitHub có quyền **`Repository permissions → Secrets: Read and write`** cho repo bot của bạn.
3. Copy `refresh_config.example.json` thành `refresh_config.json`, điền `github_repo`, `github_pat` (và điền `hust_email` + `hust_password` cục bộ nếu muốn chạy ngầm hoàn toàn không cần mở cửa sổ đăng nhập, vì ADFS `asso.hust.edu.vn` tắt nút *Keep me signed in*; file `refresh_config.json` đã được `.gitignore` chặn nên không bao giờ đẩy lên GitHub).
4. Chạy đăng nhập Office 365 lần đầu (nhớ tick **Yes / Duy trì đăng nhập**):
   ```powershell
   python refresh_token.py --login
   ```
5. Cài lịch chạy tự động trên Windows Task Scheduler (tự chạy mỗi 8 giờ & ngay khi mở máy):
   ```powershell
   .\setup_refresh_task.ps1
   ```
   *(Muốn gỡ lịch tự động sau này: `.\setup_refresh_task.ps1 -Remove`.)*

---

## Cấu trúc dự án & Kiểm thử

```text
.
├── .github/workflows/ctsv_bot.yml  # Workflow chạy tự động trên GitHub Actions
├── bot.py                          # Orchestrator chính & CLI
├── ctsv_client.py                  # Client gọi API /api-t/ và /bknexus/ của CTSV HUST
├── discord_notifier.py             # Tạo Discord Embed chi tiết & gửi Webhook (tự xử lý 429)
├── parsers.py                      # Parse HTML, trích xuất link, tạo URL slug, so sánh thay đổi
├── storage.py                      # Lưu trạng thái SQLite (state.db)
├── config.example.json             # File cấu hình mẫu
├── requirements.txt                # Thư viện Python cần thiết
└── tests/test_bot.py               # Bộ unit test
```

Chạy bộ unit test:

```bash
python -m unittest discover -s tests -v
```

### Lưu ý bảo mật
- **Tuyệt đối không commit** `config.json`, Discord Webhook URL, GitHub PAT hay Token CTSV lên repository công khai (file `.gitignore` đã chặn sẵn `config.json`, `state.db` và `ctsv_bot.log`).
