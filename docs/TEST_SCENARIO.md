# Kịch bản test — tạo dự án, mô tả dự án, chia ticket, chạy từng ticket

Cập nhật: **2026-12-29**. Một kịch bản đi hết luồng của nền tảng như người dùng thật: tạo dự án → mô tả dự án cho PO
trong Project thread → PO chia ticket trên Jira → chạy orchestrator cho từng ticket (BA → DEV → CI → REVIEWER → người
merge → dev → TESTER) → bấm thử app. Dự án bật đủ tool thiết kế: BA vẽ wireframe trên **Penpot**, kiểm sơ đồ Mermaid
bằng **Mermaid MCP** (Diagram check), vẽ sơ đồ sửa được bằng **draw.io MCP** (Editable diagrams). Dự án mẫu: **sổ chi
tiêu cá nhân**, 3 ticket. Mất khoảng 2–3 giờ (mỗi ticket ~25–50 phút, phần lớn là chờ).

## Chuẩn bị

- Hệ thống đã bật theo `docs/HANDOVER.md` mục 3: Postgres, backend :8000, Jira MCP :8011, frontend :3000, GitLab,
  cluster `kata-poc`. Backend, Jira MCP và frontend là process thường: sau khi khởi động lại máy phải chạy lại.
  `curl -s localhost:8000/api/health` phải có `"llm_configured":true`.
- Playwright MCP chạy ở :8931 (container `infra/playwright`, `docker ps | grep playwright-mcp`): TESTER dùng nó để
  bấm thử giao diện. Nó phải chạy **trước khi tạo dự án**.
- Tool thiết kế, cũng phải chạy **trước khi tạo dự án** (bước tạo dự án đọc danh sách tool của từng MCP):
  - Mermaid MCP :1122 (`infra/mermaid`, container `mermaid-mcp`).
  - draw.io MCP :3001 và draw.io web :8095 (`infra/drawio`, container `drawio-mcp`, `drawio-web`). Web :8095 là
    trình xem `.drawio` của tab Specification.
  - Penpot :9001 + Penpot MCP :4401 (`infra/penpot`, `docker compose -p penpot up -d`) **và bridge**:
    `cd infra/penpot/bridge && set -a && . ../.env && set +a && node bridge.mjs` (để chạy trong một terminal riêng;
    khởi động lại máy là phải chạy lại). Thiếu bridge thì mọi lệnh Penpot của BA lỗi "no connected plugin"
    (vì sao cần bridge và tài khoản bot: `infra/penpot/README.md`).
  - Kiểm nhanh: `docker ps | grep -E 'mermaid-mcp|drawio|penpot-penpot-mcp'` và `pgrep -af bridge.mjs`.
- Tài khoản model (OpenRouter) còn credit: hết credit thì agent dừng giữa chừng với lỗi 402.
- Một **setup token GitLab** (Owner/Maintainer trên group cha, hoặc root; scope `api`). Thu hồi sau bước 1.
- Làm trên dự án **mới**. Kịch bản dùng key `QD` và dải cổng `30200-30219` (2026-12-28 đã dùng: key `TODO`, `TDL`,
  `QA`, `QB`, `QC`; cổng `30120`–`30199`). Lần sau chọn key và dải cổng còn trống:
  `curl -s localhost:8000/api/projects | grep -o '"key":"[^"]*"'` (key đã có),
  `docker ps --format '{{.Names}} {{.Ports}}' | grep jarvis-` (cổng đang dùng).

## Bước 1 — Tạo dự án

`http://localhost:3000` → **New project** → **Development project**:

| Bước form | Điền |
|---|---|
| Project | Tên `QD Chi tiêu`, key `QD` |
| Tools | Tickets **Mock Jira**. Version control **GitLab: create new repositories**, URL `http://localhost:8929`, setup token. CI **Platform build (no CI server)**. CD **Docker on this machine**, Environment URL `http://192.168.67.1:{node_port}`, dải cổng `30200-30219`. Browser for the Tester: **Playwright MCP** (chọn sẵn). Design: **Penpot**, URL giữ mặc định, MCP key là giá trị `PENPOT_BOT_MCP_KEY` trong `infra/penpot/.env`. Diagram check: **Mermaid MCP**. Editable diagrams: **draw.io MCP** (URL giữ mặc định) |
| Pipeline | Giữ mặc định, bấm **Check connections**: GitLab và Docker xanh |
| Agents | Bật **PO, BA, DEV, REVIEWER, TESTER**. Tắt PM và DEVOPS (không dùng trong kịch bản; node chỉ có 4 GB) |

Review → **Create**.

**Phải thấy:** màn tiến độ xong trong ~10–30 s (Jenkins / MR pipeline / ArgoCD ghi "not used"; MCP tools liệt kê tool
của Playwright, Penpot, Mermaid, draw.io; 5 sandbox) → **Open project**. Thu hồi setup token.

## Bước 2 — App mẫu lên dev

Vào **Deployments**.

**Phải thấy:** build #1 success; thẻ `dev` up, dòng "Docker: …".
`curl -s http://192.168.67.1:30200/health` trả `"status":"ok"` kèm version.

## Bước 3 — Mô tả dự án, PO chia ticket

**Workspace** → **# Project thread** (trên danh sách ticket). Tin nhắn không tag gửi cho PM; ở đây phải tag `@po`.
Gửi nguyên văn:

```text
@po Dự án: Sổ chi tiêu cá nhân. Web app cho một người dùng, không cần đăng nhập, dữ liệu lưu trong bộ nhớ là đủ.
Người dùng ghi các khoản chi (số tiền VND là số nguyên dương, danh mục, ghi chú, ngày), xem danh sách, lọc theo
danh mục và xem tổng chi theo tháng. Có cả trang web và REST API.

Hãy tạo đúng 3 story trên Jira, theo thứ tự làm. Mỗi story giao được riêng và chạy được ngay sau khi merge:
1. Ghi và xem khoản chi: thêm một khoản chi, danh sách mới nhất ở trên, xoá một khoản chi.
2. Danh mục: chọn danh mục khi thêm (Ăn uống, Đi lại, Nhà cửa, Giải trí, Khác) và lọc danh sách theo danh mục.
3. Tổng theo tháng: chọn tháng, xem tổng chi của tháng đó theo từng danh mục và tổng cộng.

Mỗi story có mô tả ngắn và acceptance criteria đánh số, kiểm được cả trên giao diện web lẫn qua API.
Mỗi story ghi thêm phần "Thiết kế" cho BA:
- vẽ wireframe các màn hình của story trên Penpot (mỗi màn hình một board);
- trong spec có sơ đồ Mermaid cho luồng chính của story (sequenceDiagram: trình duyệt → API → dữ liệu);
- story 1 thêm sơ đồ kiến trúc dạng .drawio (trình duyệt, app, bộ nhớ, CI, container trên Docker);
  story 3 thêm sơ đồ .drawio cho cách tính tổng theo tháng.
Không tạo ticket nào khác. Trả lời bằng danh sách key ticket vừa tạo.
```

**Trong lúc PO làm (xem trực tiếp):** ngay dưới tin nhắn của bạn hiện một thẻ viền đứt `PO … working`:
- mỗi tool call một dòng: đang chạy thì có vòng quay + lệnh/tham số chính (vd. `jira__createJiraIssue` + tên story), xong
  thì hiện tóm tắt và **OK** / **ERR**, bấm vào xem output;
- chữ của PO chảy ra từng đoạn, có con trỏ nhấp nháy ở cuối;
- góc thẻ đếm số tool call và thời gian.

Khi PO trả lời, thẻ biến mất và tin nhắn thật của PO hiện ra. Nếu lượt bị lỗi, thẻ cũng biến mất và trình duyệt hiện
hộp thoại "Agent call failed". Mở cùng thread ở tab thứ hai (hoặc F5 giữa chừng) thì phải thấy cùng thẻ đó tiếp tục
chạy. Không thấy thẻ mà chỉ thấy "Agent working…" tới cuối thì là streaming hỏng: ghi vào bảng kết quả.

**Phải thấy (1–3 phút):** PO trả lời 3 key (`QD-1`, `QD-2`, `QD-3`); **Jira Board** có 3 ticket ở Backlog, mỗi ticket
có acceptance criteria đánh số và phần "Thiết kế".

PO hỏi lại thay vì tạo ticket thì gửi:

```text
@po Không cần hỏi thêm: dùng giả định hợp lý, ghi giả định vào mô tả ticket, rồi tạo đủ 3 story.
```

## Bước 4 — Chạy từng ticket

Làm **lần lượt** `QD-1`, rồi `QD-2`, rồi `QD-3`. Ticket sau chỉ bắt đầu khi ticket trước đã **done** (đã merge và lên
dev): các ticket sửa chung một app, chạy song song sẽ ra các MR đụng nhau.

Với mỗi ticket:

| # | Làm gì | Phải thấy |
|---|---|---|
| 4.1 | **Jira Board** → bấm ticket (hoặc Workspace → chọn ticket) → thanh tím → **Run orchestrator**. Không cần gõ gì | Bar hiện "Orchestrator is working", thread có dòng "Orchestrator delegated this ticket to BA" |
| 4.2 | Chờ (~5–15 phút) | BA vẽ wireframe trên Penpot (thread có ảnh board, tên `QD-n <màn hình>`), viết spec trong `docs/spec/` có khối Mermaid (thread có ảnh sơ đồ đã render) và, với QD-1 / QD-3, file `docs/spec/diagrams/*.drawio` → DEV code + test trên cùng nhánh, **một MR** (tab **Code & Reviews**) → status `jarvis-ci` success (fail thì orchestrator tự giao DEV sửa) → REVIEWER approve (MR có "approved by") → bar "Orchestrator waits for a person to merge MR !n" |
| 4.2a | Trong lúc chờ, mở thread của ticket | Mỗi agent orchestrator giao việc có một thẻ viền đứt riêng (BA, rồi DEV, REVIEWER…) chạy trực tiếp như ở bước 3: Penpot `execute_code` lỗi phải hiện **ERR**, không phải OK |
| 4.2b | Kiểm thiết kế trong lúc chờ merge (xem dưới bảng) | Đủ wireframe, sơ đồ Mermaid và file .drawio mà ticket yêu cầu |
| 4.3 | GitLab (`http://localhost:8929/qd/qd/-/merge_requests`) → đọc MR (spec + code) → **Merge** | **Deployments** có build mới success, `dev` chạy version mới (~1–2 phút) |
| 4.4 | Chờ (~3–10 phút) | Orchestrator tự tỉnh, giao TESTER kiểm trên `http://192.168.67.1:30200` (thread có ảnh chụp trình duyệt), rồi kết thúc **done**; báo cáo cuối ghi tiêu chí nào chưa kiểm được (nếu có) |
| 4.5 | Mở `http://192.168.67.1:30200` bằng trình duyệt, tự làm theo acceptance criteria của ticket | Tính năng của ticket chạy đúng; tính năng của các ticket trước vẫn chạy |

Kiểm thiết kế ở 4.2b:

- **Penpot:** mở `http://localhost:9001`, đăng nhập bằng tài khoản bot (`PENPOT_BOT_EMAIL` / `PENPOT_BOT_PASSWORD` trong
  `infra/penpot/.env`) hoặc tài khoản của bạn đã được mời vào team của bot. Mở file thiết kế **"Jarvis — BA designs"**
  (file bridge đang mở, `infra/penpot/bridge/target.json`) → có board `QD-n …` cho từng màn hình của ticket, dựng bằng shape và text; board
  của ticket trước vẫn còn. Chỉ xem, không xoá board.
- **Mermaid:** tab **Specification** → ô **Version** chọn MR đang mở (spec như sau khi merge) → khối Mermaid hiện thành
  hình. Hộp đỏ "Mermaid diagram does not parse" nghĩa là BA đã không kiểm sơ đồ đó.
- **draw.io** (QD-1, QD-3): cũng trong tab đó, file `.drawio` trong cây file bên trái và trong Markdown hiện thành hình;
  **Open a copy in draw.io** mở bản sao sửa được ở `:8095` (sửa ở đó không lưu vào repo).
- Thiếu thứ gì thì gửi trong thread trước khi merge (xem bảng "Khi có trục trặc").

Gợi ý tự kiểm ở 4.5:

- **QD-1:** thêm 2 khoản chi (vd 45000 "Phở", 120000 "Đổ xăng") → cả hai hiện, khoản mới nhất ở trên; xoá một khoản →
  mất khỏi danh sách; số tiền `0`, âm hoặc chữ bị từ chối.
- **QD-2:** thêm khoản chi với các danh mục khác nhau → lọc từng danh mục chỉ còn đúng các khoản đó; bỏ lọc → đủ cả.
- **QD-3:** chọn tháng hiện tại → tổng theo từng danh mục và tổng cộng khớp với các khoản đã thêm; tháng khác → 0.

## Khi có trục trặc (prompt trong thread của ticket)

Khi orchestrator đang **chờ** (bar "waits for …"), tin nhắn **không tag** đánh thức nó; khi nó đang chạy lượt, chat bị
từ chối (409). Khi bar báo **blocked** hoặc **stopped**, bấm **Run again**: nó đọc lại MR, CI, môi trường rồi làm tiếp.

| Tình huống | Gửi |
|---|---|
| CI của MR fail nhiều lần, orchestrator đang chờ | `CI của MR đang fail. Giao DEV đọc log CI, sửa trên cùng nhánh, rồi chạy tiếp.` |
| REVIEWER yêu cầu sửa mà DEV không sửa | `Giao DEV sửa đúng các điểm REVIEWER yêu cầu, push lên cùng nhánh, rồi cho REVIEWER review lại.` |
| TESTER báo FAIL, bạn đồng ý là lỗi | `Đúng là lỗi. Giao DEV sửa trên nhánh mới từ main và mở MR mới, rồi chạy lại từ CI.` |
| Thiếu wireframe / sơ đồ mà ticket yêu cầu | `Trước khi merge: ticket yêu cầu <wireframe Penpot / sơ đồ Mermaid / file .drawio> mà spec chưa có. Giao BA bổ sung trên cùng nhánh, rồi cho REVIEWER review lại.` |
| Bạn muốn sửa thêm trước khi merge | `Trước khi merge: <yêu cầu>. Giao DEV sửa trên cùng nhánh, rồi cho REVIEWER review lại.` |
| Orchestrator hỏi bạn một câu | Trả lời thẳng, không tag ai |
| Muốn nói thẳng với một agent | Tag nó: `@dev …`, `@reviewer …`, `@tester …` (orchestrator vẫn ngủ) |

Lỗi khác:

- Bước 1 lỗi: bước đó có **Retry**; lỗi GitLab thường do token thiếu quyền trên group cha; lỗi "MCP tools" thường do
  Playwright MCP chưa chạy.
- BA báo Penpot "no connected plugin": bridge chưa chạy (`pgrep -af bridge.mjs`); chạy lại theo phần Chuẩn bị rồi gửi
  `Bridge Penpot đã chạy lại. Giao BA vẽ lại wireframe còn thiếu, rồi chạy tiếp.`
- Tab Specification báo "The draw.io viewer did not load": container `drawio-web` (:8095) không chạy.
- Container không lên: dòng Docker trên thẻ môi trường ghi lỗi ("port is already allocated" = dải cổng trùng dự án
  khác); log build: bấm vào build.
- TESTER không mở được app: Environment URL đang là `localhost` thay vì `192.168.67.1`.
- Thread báo lỗi 402 của model: hết credit OpenRouter; nạp rồi **Run again**.
- Agent báo "Stopped at the tool-call limit": orchestrator tự giao lại "continue"; tự nhắn thì dùng `@dev tiếp tục
  phần còn dở`.

## Ghi kết quả

| Bước | Kết quả | Thời gian | Ghi chú |
|---|---|---|---|
| 1 Tạo dự án | | | |
| 2 App mẫu lên dev | | | |
| 3 PO chia 3 ticket | | | |
| Xem trực tiếp (thẻ tool call + chữ chảy, F5 giữa chừng) | | | |
| QD-1: tới chờ merge / thiết kế (Penpot, Mermaid, .drawio) / sau merge tới done / tự bấm thử | | | |
| QD-2: tới chờ merge / thiết kế (Penpot, Mermaid) / sau merge tới done / tự bấm thử | | | |
| QD-3: tới chờ merge / thiết kế (Penpot, Mermaid, .drawio) / sau merge tới done / tự bấm thử | | | |

## Sau khi test

Dự án `QD` để lại: GitLab group `qd` (2 repo), container `jarvis-qd-dev`, image `qd-app:<sha>` (một cái mỗi build),
một sandbox cho mỗi agent trong `kata-poc` / `jarvis-ws`, dự án và ticket trong Postgres, các board `QD-…` trong file
Penpot của bot. Giữ hay gỡ là việc của người
test; gỡ thì làm tay và chỉ xoá những gì mang tên `qd` / `QD`. Ổ máy đang ~95%.
