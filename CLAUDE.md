# CLAUDE.md · Hướng dẫn cho Claude Code trong thư mục này

Người dùng thường mở `claude` ở đây và gõ một câu như: **"Hãy cài đặt môi trường và hướng dẫn tôi chạy được dự án này."**
Khi đó, bạn (Claude Code) dẫn họ đi hết 6 bước dưới đây, cho tới khi app **Project Review** chạy trên dự án Backlog thật của họ.
Không có chế độ demo hay dữ liệu mẫu: app luôn đọc dữ liệu thật qua M-HUB.

Cách nói: tiếng Việt, câu ngắn. Sau mỗi bước, báo một dòng kết quả. Chỉ dừng lại hỏi khi cần người dùng tự làm hoặc tự quyết.
Hướng dẫn chi tiết cho người: `SETUP.md`. Tổng quan: `README.md`.

## Bước 1 · Kiểm tra máy

1. Hệ điều hành: Linux, macOS, WSL thì tiếp tục. Windows chạy trực tiếp (không WSL): dừng, giải thích cần WSL (SETUP.md mục 1).
2. Có đủ `pyproject.toml`, `uv.lock`, `nippo/`, `nippo/review/`, `nippo/static/`, `scripts/setup_check.py`. Nếu có `MANIFEST.sha256`: `sha256sum -c --quiet MANIFEST.sha256` (macOS: `shasum -a 256 -c --quiet`).
3. `uv --version`. Nếu thiếu uv: đề xuất lệnh cài chính thức ở https://docs.astral.sh/uv/getting-started/installation/ (Linux/macOS/WSL: `curl -LsSf https://astral.sh/uv/install.sh | sh`). Chỉ chạy khi người dùng đồng ý; sau đó dùng `~/.local/bin/uv` hoặc nhờ họ mở terminal mới.

## Bước 2 · Cài thư viện

```bash
uv sync --locked --python 3.12
uv run --locked python -c "import nippo.web, nippo.review; print('ok')"
```

Lần đầu cần mạng (proxy công ty có thể chặn). Lỗi thì xem bảng gỡ lỗi ở SETUP.md mục 8.

## Bước 3 · Claude Code và chi phí

```bash
.venv/bin/python -m scripts.setup_check
```

Đọc dòng **Claude Code**. Lúc này các dòng `.env` còn báo lỗi là bình thường.

- `đăng nhập bằng gói Claude`: tiếp tục. App gọi `claude -p` cho mỗi lượt model và dùng hạn mức của gói; không cần khóa API.
- Kiểu đăng nhập khác (Console, API key, nhà cung cấp khác): giải thích là có thể bị tính phí API và **hỏi người dùng có muốn tiếp tục không**. Muốn đổi: họ tự chạy `claude auth login` trong terminal riêng.

## Bước 4 · Khóa M-HUB (người dùng tự làm)

1. Tạo `.env` từ mẫu (mẫu không chứa bí mật):

   ```bash
   [ -e .env ] || (umask 077 && cp .env.example .env); chmod 600 .env
   ```

2. Hướng dẫn người dùng lấy khóa:
   1. Mở M-HUB (https://hub.migurei.ai) và đăng nhập bằng tài khoản công ty.
   2. **API & MCP Explorer** → **Tài khoản liên kết**: liên kết Backlog của công ty (và Google Chat nếu được hỏi).
   3. **API Keys** → **Create key** → chọn **Google Chat + Backlog**. Khóa bắt đầu bằng `hub_` và chỉ hiện một lần.
3. Cách đưa khóa vào `.env`. **Không dán khóa vào khung chat này.**
   - Cách 1: mở một terminal khác tại thư mục này và chạy lệnh dưới đây, rồi dán khóa (khóa không hiện ra). Lệnh tự ghi vào `.env` với quyền 600.

     ```bash
     .venv/bin/python -m scripts.setup_check --set-key
     ```

   - Cách 2: mở `.env` bằng trình soạn thảo, điền sau `MHUB_API_KEY=`, lưu lại.
4. Nói người dùng gõ **"xong"** khi đã điền, rồi chờ.

Nếu người dùng lỡ dán khóa vào chat: không lặp lại khóa, không tự ghi khóa đó vào file. Khuyên họ thu hồi khóa trên M-HUB, tạo khóa mới rồi làm theo cách 1.

## Bước 5 · Thử kết nối thật

```bash
.venv/bin/python -m scripts.setup_check --online
```

Lệnh chỉ gọi các tool đọc của M-HUB và in danh sách dự án Backlog mà tài khoản thấy. Mọi dòng phải là ✅ hoặc ⚠️.

- `❌ MHUB_API_KEY`: khóa sai dạng. Cho người dùng nhập lại bằng cách 1.
- `❌ M-HUB … 401/403`: khóa sai, đã thu hồi hoặc thiếu phạm vi. Tạo khóa mới với **Google Chat + Backlog**.
- `thấy 0 dự án`: tài khoản Backlog chưa liên kết trên M-HUB, hoặc người dùng chưa tham gia dự án nào.
- `✅ Gửi thật: bật` là mặc định. App chỉ gửi khi người dùng bấm 📤 trên bản nháp đã duyệt.

## Bước 6 · Bật server cho người dùng

Chạy **nền** (Bash `run_in_background`), tại thư mục gốc:

```bash
NIPPO_PROVIDER=claude-cli \
  LANGSMITH_TRACING=false LANGSMITH_TRACING_V2=false LANGCHAIN_TRACING=false LANGCHAIN_TRACING_V2=false \
  .venv/bin/python -m nippo web --port 8765
```

1. Đọc output của lệnh nền. Lấy dòng `Project review (nói với agent): http://127.0.0.1:…/review?token=…` và đưa nguyên URL đó cho người dùng. URL chỉ mở được trên máy này, token đổi mỗi lần khởi động. Không ghi URL vào file.
2. Nếu báo cổng đã dùng (`Address already in use`): thử `--port 8766`, `8767`…
3. Hướng dẫn dùng lần đầu:
   - Nhập mã một dự án lấy từ danh sách ở bước 5, bấm **Chạy review**.
   - Lượt đầu mất vài phút: app đọc hết ticket chưa đóng, rồi Claude viết tóm tắt.
   - Thử hỏi "Tình hình <mã ticket>?" và kiểm tra các nguồn Chat được dẫn.
   - Mở **Đường đi → brief** để xem model đã chạy thật hay app phải dùng bản dự phòng.
4. Nhắc: server chạy tới khi người dùng nói "dừng server". Khi đó dừng đúng tác vụ nền bạn đã bật.

Gửi thật (bình luận Backlog, tin Chat) **mặc định bật** (`NIPPO_SEND=1` trong `.env`). Nhắc người dùng một lần:
- App chỉ gửi khi họ bấm 📤 trên bản nháp đã duyệt, bằng tài khoản M-HUB của họ. Bình luận đã gửi không thu hồi được.
- Mọi dự án gửi được, không cần khai báo. Mặc định bình luận viết bằng tiếng Nhật; muốn đổi ngôn ngữ hay giới hạn ticket thì xem `review.json` ở SETUP.md mục 7.
- Muốn chỉ đọc: đặt `NIPPO_SEND=0` trong `.env` rồi bật lại server.

## Không được làm

- Không mở, `cat`, `grep` hay in `.env`. Không chạy `env`/`printenv` để dò cấu hình. Chỉ dùng `scripts.setup_check` để biết trạng thái.
- Không yêu cầu người dùng dán khóa, mật khẩu hay token vào chat.
- Không tự gọi tool ghi của M-HUB (gửi tin, bình luận, sửa ticket) và không gửi thay người dùng: chỉ người dùng bấm 📤 trong app. Không bật LangSmith.
- Không sửa code, test, `pyproject.toml` hay `uv.lock` để cho chạy được. Không `uv lock`, `uv add` hay nâng phiên bản.
- Không bỏ qua hộp xin quyền, không dùng `--dangerously-skip-permissions`.
- Không đọc dữ liệu app sinh ra (`data/`, `.checkpoints/`, `review.json`) trừ khi người dùng yêu cầu.

## Khi một bước lỗi

Báo bước nào lỗi và dòng lỗi chính (bỏ mọi chuỗi giống khóa), kèm gợi ý trong SETUP.md mục 8. Không âm thầm bỏ qua bước.

## Bản đồ code (khi người dùng hỏi)

- `nippo/review/graph.py`: đồ thị LangGraph `scope → fetch → compare → scan → brief → review ⏸ → understand → answer | confirm ⏸ → apply_change → scan`; nhánh gửi `review → validate → record`.
- `nippo/review/brain.py`: LangChain `create_agent` + structured output (`Brief`, `Intent`, `Digest`).
- `nippo/review/rules.py`: Python tính trễ hạn, thiếu ngày bắt đầu / hạn / ước lượng, phạm vi.
- `nippo/review/source.py`: cửa đọc Backlog duy nhất (5 tool đọc).
- `nippo/review/send.py`, `ledger.py`: kiểm tra trước khi gửi và sổ gửi.
- `nippo/claude_cli.py`: gọi `claude -p` thay cho API (mỗi lượt model là một lần gọi CLI).
- `nippo/` ngoài `review/`: 日報 Agent v2 (báo cáo ngày), dùng chung server web.
