# Cài đặt và chạy · Project Review (nippo-agent)

**Cách nhanh nhất:** mở terminal tại thư mục này, chạy `claude`, rồi gõ *"Hãy cài đặt môi trường và hướng dẫn tôi chạy được dự án này."* Claude Code sẽ làm theo [CLAUDE.md](CLAUDE.md), tức là các bước dưới đây.

Tài liệu này dành cho người muốn tự làm bằng tay, hoặc muốn biết Claude đang làm gì.

App luôn đọc dữ liệu thật qua M-HUB; không có chế độ demo. Hệ điều hành hỗ trợ: Linux, macOS, hoặc Windows qua **WSL**.

---

## 1. Chuẩn bị

1. Giải nén vào một thư mục bạn có quyền ghi.
   - Không chạy ngay trong trình xem zip.
   - Không đặt trong thư mục đồng bộ như OneDrive hay Google Drive.
2. Cài **uv** nếu chưa có: https://docs.astral.sh/uv/getting-started/installation/ . Cài xong thì mở terminal mới.
3. Cài [Claude Code](https://code.claude.com/docs/en/setup) nếu chưa có.

## 2. Cài thư viện

Tại thư mục gốc (nơi có `pyproject.toml`):

```bash
uv sync --locked --python 3.12
uv run --locked python -c "import nippo.web, nippo.review; print('ok')"
```

## 3. Claude Code và chi phí

```bash
claude auth status --text
.venv/bin/python -m scripts.setup_check
```

Nếu chưa đăng nhập, chạy `claude auth login` và chọn gói Claude mà công ty cho phép. Dòng **Claude Code** của `setup_check` cho biết bạn đang đăng nhập kiểu nào:

- **gói Claude:** `claude -p` dùng hạn mức của gói, không tính phí API.
- **Console hoặc API:** có thể tính phí API, kể cả khi bạn không nhập khóa nào vào app.
- Phần dùng thêm ngoài gói, nếu bạn đã bật, cũng có thể mất phí.

Nếu chưa rõ mình bị tính phí thế nào, dừng ở đây và hỏi quản trị viên.

## 4. Khóa M-HUB

1. Tạo `.env` từ mẫu. Lệnh này giữ nguyên `.env` nếu đã có:

   ```bash
   [ -e .env ] || (umask 077 && cp .env.example .env); chmod 600 .env
   ```

2. Mở M-HUB (https://hub.migurei.ai) và vào **API & MCP Explorer** → **Tài khoản liên kết**. Liên kết Backlog của công ty, và cấp quyền Google Chat nếu được hỏi.
3. Vào **API Keys** → **Create key** và chọn **Google Chat + Backlog**. Khóa bắt đầu bằng `hub_` và chỉ hiện một lần.
4. Đưa khóa vào `.env` bằng một trong hai cách:
   - Chạy `.venv/bin/python -m scripts.setup_check --set-key` rồi dán khóa. Khóa không hiện ra màn hình.
   - Hoặc mở `.env` bằng trình soạn thảo, điền khóa sau `MHUB_API_KEY=`.

Không dán khóa vào Claude Code hay bất kỳ chat nào. M-HUB dùng quyền của tài khoản bạn đã liên kết. Nếu lộ khóa, thu hồi trên M-HUB rồi tạo khóa mới.

## 5. Thử kết nối

```bash
.venv/bin/python -m scripts.setup_check --online
```

Lệnh chỉ gọi các tool đọc của M-HUB. Kết quả mong đợi:

- dòng cuối là `KẾT QUẢ: SẴN SÀNG`;
- có danh sách các dự án Backlog mà tài khoản của bạn thấy.

Lệnh không in khóa hay nội dung `.env`.

## 6. Chạy Project Review

Biến môi trường trong shell được ưu tiên hơn `.env`. Vì vậy hãy dùng nguyên lệnh sau: nó chọn Claude CLI và tắt ghi vết LangSmith. Gửi thật theo `NIPPO_SEND` trong `.env` (mặc định bật, xem mục 7).

```bash
NIPPO_PROVIDER=claude-cli \
  LANGSMITH_TRACING=false LANGSMITH_TRACING_V2=false LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false \
  .venv/bin/python -m nippo web --port 8765
```

1. Mở URL **Project review** do terminal in ra. Không chia sẻ URL này vì nó có token. Trang `/` là ứng dụng báo cáo ngày, chạy trên cùng server.
2. Nhập mã một dự án có trong danh sách ở mục 5, rồi bấm **Chạy review**.
   - Lượt đầu mất vài phút.
   - Kiểm tra số ticket đã đọc và độ phủ.
3. Mở **Đường đi → brief** và xem model, số lượt, cảnh báo.
   - Nếu app dùng bản tóm tắt dự phòng vì model lỗi, xem lại mục 3.
   - Có số liệu chưa có nghĩa là Claude đã chạy.
4. Hỏi thử, ví dụ "Tình hình <mã ticket>?", rồi kiểm tra các nguồn Chat được dẫn.
5. Dừng server bằng Ctrl+C. Nếu Claude Code bật server cho bạn, hãy nói với nó "dừng server".

## 7. Gửi thật

`NIPPO_SEND=1` là mặc định trong `.env`: nút 📤 bật khi đã có khóa M-HUB. Muốn chỉ đọc, đặt `NIPPO_SEND=0` rồi bật lại server.

Gửi thật trong Project Review cần:

- khóa M-HUB và `NIPPO_SEND=1` (mặc định);
- người dùng duyệt và bấm 📤 từng bình luận.

Mọi dự án đều gửi được, không cần khai báo. Dự án chưa khai báo dùng mặc định: viết bình luận bằng tiếng Nhật, coi như khách hàng có đọc, giới hạn 7 ngày/ticket, 2 lượt/người/24h, 5 lượt/dự án/24h.

Tùy chọn `review.json` (copy từ `review.example.json`), chỉ khi muốn đổi mặc định:

- `lang`: `ja` hoặc `vi`; `customer_visible`: `false` nếu khách không đọc bình luận;
- `send_only`: danh sách mã ticket được phép gửi (ví dụ ticket thử), để giới hạn phạm vi;
- `limits` đổi số lượt nhắc.
- `active_statuses` chọn trạng thái cần xét, mặc định là `Open` và `In Progress`.
- `chat_signals` mặc định bật. Bỏ mục này hoặc dùng `"chat_signals": {}` để quét các space có nhắc mã dự án trong 30 ngày qua.
  Bỏ `spaces` tương đương `"spaces": "all"`. Công cụ tìm tối đa 2 trang, mỗi trang 100 tin trong các space có tên.
  Công cụ chọn tối đa 3 space có nhiều tin khớp nhất, ưu tiên tin khớp mới hơn nếu số lượng bằng nhau.
  Trong từng space, công cụ đọc phản hồi gần đây rồi tìm mã ticket ở tin gốc. Không quét tin nhắn riêng hay nhóm chat.
  Để chọn cố định 1–3 space có tên, đặt `"spaces": ["spaces/EXAMPLE"]` trong `chat_signals`.
  Danh sách rỗng hoặc giá trị không hợp lệ sẽ tắt quét. Để chủ động tắt, đặt `"enabled": false`.
  Mặc định `"lookback_hours": 72` (24–168 giờ). Quét chỉ chạy khi bấm **💬 Quét Chat**.
  Trong 10 giây, chế độ tự tìm space dùng tối đa 10 lượt gọi cho cả hai bước, danh sách cố định dùng tối đa 6 lượt.
  Chỉ lưu lần quét mới nhất mỗi dự án ở `data/chat_signals/`, gồm tên hiển thị, cụm khớp và bằng chứng đối chiếu.
  Người xem trang có thể thấy dữ liệu này. Không lưu nội dung tin.
- `handoff_statuses` trong từng mục của `projects` chọn trạng thái và ghi chú cho **Chờ bàn giao / nghiệm thu**.
  Thay `DEMO` trong mẫu bằng mã dự án và dùng đúng tên trạng thái trên Backlog. Bỏ trường này để xem mọi
  trạng thái chưa đóng ngoài phạm vi trạng thái đang xét. Đặt `{}` để không liệt kê ticket nào.
  Cấu hình này chỉ dùng để xem, không đổi phạm vi nhắc. Bắt đầu lượt mới để áp dụng thay đổi.

Lưu ý:

- Quay lại checkpoint không thu hồi được bình luận đã gửi.

## 8. Gỡ lỗi nhanh

| Triệu chứng | Kiểm tra |
|---|---|
| `uv: command not found` | Cài uv, mở terminal mới |
| Sai phiên bản Python | Chạy lại `uv sync --locked --python 3.12` |
| Không tải được thư viện | Proxy công ty / mạng |
| `❌ Claude Code … chưa đăng nhập` | `claude auth login`, chọn gói Claude |
| `❌ MHUB_API_KEY` | Điền lại bằng `--set-key` (mục 4) |
| `❌ M-HUB … 401` hoặc `403` | Khóa sai, đã thu hồi hoặc thiếu phạm vi Google Chat + Backlog |
| `thấy 0 dự án` | Tài khoản Backlog chưa liên kết trên M-HUB, hoặc bạn chưa tham gia dự án |
| `Address already in use` | Đổi `--port 8766` |
| Trang báo Forbidden | Mở URL mới nhất trong terminal (token đổi mỗi lần khởi động) |
| Không tìm thấy `claude` | `command -v claude` trong cùng terminal, hoặc đặt `NIPPO_CLAUDE_BIN` trong `.env` |
| Model lỗi hoặc dùng bản dự phòng | Xác thực, hạn mức, phiên bản CLI; xem **Đường đi → brief** |
| Thấy lượt review cũ | Chọn **＋ Lượt mới**. Giữ nguyên `.checkpoints/` vì trong đó có sổ gửi |

**Không chia sẻ lại** các thư mục sinh ra khi dùng: `.env`, `data/`, `plans/`, `reports/`, `outbox/`, `.checkpoints/`, `review.json`.
