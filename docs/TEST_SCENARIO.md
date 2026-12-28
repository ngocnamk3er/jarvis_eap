# Kịch bản test — tạo dự án mới từ đầu rồi chạy

Cập nhật: **2026-12-28**. Một kịch bản, đi hết luồng của nền tảng: tạo dự án → app mẫu lên dev → agent làm một ticket
→ người merge → bản mới lên dev → TESTER kiểm. Mất khoảng 30–60 phút.

**Trước khi bắt đầu:**

- Hệ thống đã bật theo `docs/HANDOVER.md` mục 3 (Postgres, backend :8000, Jira MCP :8011, frontend :3000, GitLab,
  cluster `kata-poc`). `curl -s localhost:8000/api/health` phải có `"llm_configured":true`.
- Playwright MCP chạy ở :8931 (container `infra/playwright`, `docker ps | grep playwright-mcp`): TESTER dùng nó để
  bấm thử giao diện.
- Một **setup token GitLab** (Owner/Maintainer trên group cha, hoặc root; scope `api`). Thu hồi sau bước 1.
- Làm trên dự án **mới**, không làm trên dự án đã có. Kịch bản dùng key `QD` và dải cổng `30200-30219` (2026-12-28 đã
  dùng: key `TODO`, `TDL`, `QA`, `QB`, `QC`; cổng `30120`–`30199`). Lần sau chọn key và dải cổng còn trống:
  `curl -s localhost:8000/api/projects | grep -o '"key":"[^"]*"'` (key đã có),
  `docker ps --format '{{.Names}} {{.Ports}}' | grep jarvis-` (cổng đang dùng).

## Các bước

| # | Làm gì | Phải thấy |
|---|---|---|
| 1 | `http://localhost:3000` → **New project** → **Development project**. Project: tên `QD Todo`, key `QD`. Tools: Tickets **Mock Jira**; Version control **GitLab: create new repositories** (`http://localhost:8929` + setup token); CI **Platform build (no CI server)**; CD **Docker on this machine**, Environment URL `http://192.168.67.1:{node_port}`, dải cổng `30200-30219`. Browser for the Tester: **Playwright MCP** (chọn sẵn). Pipeline: giữ mặc định, bấm **Check connections**. Agents: BA, DEV, REVIEWER, TESTER. **Create** | GitLab và Docker xanh. Màn tiến độ chạy hết các bước (Jenkins / MR pipeline / ArgoCD ghi "not used"; MCP tools liệt kê tool của Playwright) trong ~10–30 s → **Open project** |
| 2 | **Deployments** | Build #1 success; thẻ `dev` up, dòng "Docker: …". `curl -s http://192.168.67.1:<cổng>/health` trả `"status":"ok"` |
| 3 | **Jira Board** → tạo ticket, vd "Trang todo: thêm, đánh dấu xong, xoá, lọc theo trạng thái" → mở thread (**Workspace**) → thanh tím → **Run orchestrator** | Bar hiện "Orchestrator is working" / "Orchestrator waits for …" |
| 4 | Chờ (mỗi bước vài phút, không cần làm gì) | BA viết spec (tab **Specification**) → DEV code + test trên cùng nhánh, **một MR** (tab **Code & Reviews**) → MR có status `jarvis-ci` success (fail thì orchestrator tự giao lại DEV) → REVIEWER approve → bar dừng ở "waits for … merge" |
| 5 | Trong GitLab, đọc MR (spec + code) rồi **tự tay merge** | **Deployments** có build mới success, `dev` chạy version mới (~1 phút) |
| 6 | Chờ | Orchestrator tự tỉnh, giao TESTER kiểm trên dev (có ảnh chụp trình duyệt trong thread), rồi kết thúc **done** (hoặc **blocked** kèm lý do trong thread) |
| 7 | Mở `http://192.168.67.1:<cổng dev>` bằng trình duyệt, tự bấm thử tính năng của ticket | Tính năng chạy đúng như ticket |

**Sai thì xem:**

- Bước 1 lỗi: bước đó có **Retry**; lỗi GitLab thường do token thiếu quyền trên group cha.
- Bước 2 container không lên: dòng Docker trên thẻ môi trường ghi lỗi ("port is already allocated" = dải cổng trùng
  dự án khác); log build: bấm vào build.
- Bước 4 đứng lâu: đọc thread của ticket; nhắn **không tag** để chỉ đạo orchestrator khi nó đang chờ (nhắn lúc nó đang
  chạy lượt sẽ bị từ chối 409).
- Bước 6 TESTER không mở được app: Environment URL đang là `localhost` thay vì `192.168.67.1`.

## Sau khi test

Dự án `QD` để lại: GitLab group `qd` (2 repo), container `jarvis-qd-dev`, image `qd-app:<sha>`, một sandbox cho mỗi
agent trong `kata-poc` / `jarvis-ws`, dự án và ticket trong Postgres. Giữ hay gỡ là việc của người test; gỡ thì làm
tay và chỉ xoá những gì mang tên `qd` / `QD`. Ổ máy đang ~95%.
