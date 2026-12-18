# nippo-agent · Project Review

App web chạy trên máy bạn (127.0.0.1), giúp trưởng nhóm review dự án Backlog **thật**:

- tìm ticket trễ hạn hoặc thiếu thông tin;
- hỏi agent về tình hình một ticket, kèm trích dẫn Google Chat;
- quét thủ công các phòng Chat đã chọn để tìm tín hiệu bàn giao cần xác minh
- đổi phạm vi review, có bước xác nhận;
- soạn lời nhắc để người duyệt quyết định có gửi hay không.

Dữ liệu đọc qua **M-HUB** (Backlog + Google Chat). Model là **Claude Code đã đăng nhập trên máy bạn**, nên không cần khóa API. Không có chế độ demo.

## Bắt đầu: mở Claude Code và gõ một câu

```bash
cd nippo-review   # thư mục vừa giải nén
claude
```

Gõ vào Claude Code:

> Hãy cài đặt môi trường và hướng dẫn tôi chạy được dự án này.

Claude đọc [CLAUDE.md](CLAUDE.md) rồi làm lần lượt:

1. kiểm tra máy và cài thư viện;
2. kiểm tra Claude Code đăng nhập bằng gói nào;
3. chỉ bạn tạo khóa M-HUB;
4. chờ bạn **tự** điền khóa vào `.env` (không dán vào chat);
5. thử kết nối và liệt kê các dự án Backlog bạn thấy;
6. bật server và đưa bạn đường link để mở.

Đọc từng lệnh trước khi bấm đồng ý. Muốn tự làm bằng tay thì theo [SETUP.md](SETUP.md).

## Cần chuẩn bị

| Thứ | Ghi chú |
|---|---|
| Linux, macOS hoặc Windows qua WSL | Windows chạy trực tiếp (không WSL) chưa được hỗ trợ |
| [Claude Code](https://code.claude.com/docs/en/setup) đăng nhập bằng gói Claude của công ty | Kiểm tra: `claude auth status --text` |
| Tài khoản M-HUB đã liên kết Backlog (và Google Chat) | Để tạo khóa `hub_…` phạm vi Google Chat + Backlog |
| Quyền xử lý dữ liệu dự án bằng M-HUB và Claude | Chỉ review dự án bạn được phép |

## Chi phí

App gọi `claude -p` cho mỗi lượt model, và tự gỡ `ANTHROPIC_API_KEY` khỏi môi trường của lệnh đó.

- Claude Code đăng nhập bằng gói Claude: các lượt này trừ vào hạn mức của gói, không tính phí API.
- Hai trường hợp có thể phát sinh phí: đăng nhập bằng Claude Console, hoặc bạn đã bật phần dùng thêm có trả phí.
- `.venv/bin/python -m scripts.setup_check` cho biết bạn đang đăng nhập kiểu nào.

Một lượt review dự án lớn có thể cần nhiều lượt model.

## Ai quyết định gì

| Phần | Việc |
|---|---|
| **Python** | Lấy dữ liệu, tính trễ hạn và thiếu ngày, lọc phạm vi, kiểm tra mã trích dẫn, kiểm hạn mức gửi, dựng nội dung nhắc từ mẫu. |
| **Model (LangChain)** | Viết tóm tắt `Brief`, hiểu câu hỏi thành `Intent`, đọc thread Chat thành `Digest`. Đầu ra có schema, được Python kiểm lại. |
| **LangGraph** | Giữ state, rẽ nhánh, dừng chờ người (`interrupt`), lưu checkpoint SQLite, chạy tiếp (`Command(resume)`), quay lại điểm cũ. |
| **Người dùng** | Xác nhận đổi phạm vi; duyệt và bấm gửi từng lời nhắc. |

Đồ thị: `scope → fetch → compare → scan → brief → review ⏸ → understand → answer | confirm ⏸ → apply_change → scan`; nhánh gửi `review → validate → record`. Xem trực tiếp trong app ở mục **Toàn đồ thị**.

## Tùy chọn: dùng M-HUB trực tiếp trong Claude Code

Không cần chạy Project Review. Thêm hai MCP server của M-HUB, rồi đăng nhập trong Claude Code:

```bash
claude mcp add --transport http backlog https://hub.migurei.ai/mcp/backlog
claude mcp add --transport http m-hub-google-chat https://hub.migurei.ai/mcp/google-chat
claude mcp list
```

Mở `claude`, gõ `/mcp`, chọn từng server và đăng nhập trên trình duyệt nếu được hỏi. Thử một câu chỉ đọc, ví dụ: "Tóm tắt các trao đổi Chat về <mã ticket>. Dẫn nguồn."

Claude Code đọc theo quyền tài khoản của bạn. Cài đặt quyền của phiên quyết định khi nào nó hỏi trước khi chạy công cụ ghi, nên hãy yêu cầu nó soạn nháp trước.

Cách này khác Project Review: trong Project Review, Python gọi M-HUB bằng `MHUB_API_KEY` và có quy trình duyệt riêng.

## Thư mục

| Đường dẫn | Nội dung |
|---|---|
| `CLAUDE.md` | Kịch bản cài đặt dành cho Claude Code |
| `SETUP.md` | Cài đặt bằng tay, gửi thật, gỡ lỗi |
| `scripts/setup_check.py` | Kiểm tra cài đặt và kết nối; nhập khóa M-HUB ẩn (`--set-key`) |
| `nippo/review/` | Project Review: `graph.py`, `brain.py`, `rules.py`, `source.py`, `send.py`, `web.py`, … |
| `nippo/claude_cli.py` | Gọi `claude -p` thay cho API |
| `nippo/` | 日報 Agent (báo cáo ngày) và server web dùng chung |
| `nippo/static/` | CSS/JS, font và mermaid đi kèm (xem `VENDOR.md`); trang không tải gì từ Internet |
| `DESIGN.md` | Quy ước giao diện |

## Tín hiệu bàn giao từ Chat

Tính năng mặc định bật. Bấm **💬 Quét Chat** để quét các space có nhắc mã dự án trong 30 ngày qua.
Công cụ chọn tối đa 3 space có nhiều tin khớp nhất rồi đọc phản hồi gần đây trong từng space.
Phản hồi có thể nằm trong luồng cũ và không cần lặp lại mã ticket ở tin gốc. Bảng hiển thị số space đã quét.
Xem mục 7 trong SETUP.md để giới hạn ở 1–3 space hoặc tắt quét cho từng dự án.
Chat chỉ cho biết có người đã nói; chưa chứng minh việc đã làm hay đã bàn giao.
Bấm 💬 trong **Việc cần làm** để xem bằng chứng. Kiểm tra tin gốc trước khi quyết định. Nếu thấy **Chưa quét đủ**,
có thể còn tin chưa đọc. Quét thủ công không gọi model, không thay đổi ticket hay quyền nhắc.

## An toàn dữ liệu

- Server chỉ nghe ở 127.0.0.1. URL có token, token đổi mỗi lần khởi động.
- **Model có thể nhận dữ liệu, kể cả khi app chỉ đọc:**
  - mã và tiêu đề ticket, cùng câu hỏi của bạn;
  - khi tra Chat: tên phòng, tên người gửi, thời gian và nội dung tin.

  Chỉ dùng dữ liệu và tài khoản được phép.
- Tìm Chat có thể lấy cả những phòng có tên mà bạn tham gia, kể cả ngoài dự án Backlog. Luôn đối chiếu nguồn trước khi hành động.
- Không đưa khóa M-HUB cho AI. Không chụp màn hình có khóa, không dán khóa vào issue. Nếu lộ khóa, thu hồi trên M-HUB rồi tạo khóa mới.
- Máy bạn lưu bản dữ liệu đã tải, checkpoint và sổ gửi. Không chia sẻ lại thư mục đã dùng: `.env`, `data/`, `.checkpoints/`, `review.json`.
- Gửi thật mặc định bật (`NIPPO_SEND=1`), nhưng app chỉ gửi khi bạn bấm 📤 trên bản nháp đã duyệt. Mọi dự án gửi được, không cần khai báo; `review.json` cho phép đổi ngôn ngữ, giới hạn và danh sách chờ bàn giao (`handoff_statuses`) (SETUP.md mục 7). Muốn chỉ đọc: đặt `NIPPO_SEND=0`. Quay lại checkpoint không thu hồi được bình luận đã gửi.
