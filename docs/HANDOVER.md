# Bàn giao — Jarvis Platform MVP

Cập nhật: **2026-12-30**. Đọc mục 1–3 là đủ để làm tiếp; các mục sau dùng khi cần tra cứu. Kịch bản test (tạo dự án mới, mô tả dự án cho `@po`, chạy từng ticket; có sẵn prompt): `docs/TEST_SCENARIO.md`.

## 1. Tóm tắt

- **Là gì:** prototype nền tảng agent theo vai trò (PO, PM, BA, DEV, REVIEWER, TESTER, DEVOPS + Tech Lead là người).
  Backend FastAPI (:8000) + Postgres (`jarvis-postgres`, 127.0.0.1:5433), frontend Next.js (:3000). Agent chỉ có một
  tool `bash`; MCP chỉ dùng cho dịch vụ bên ngoài (Jira mock — process riêng :8011, Playwright, Penpot, Mermaid,
  draw.io, Jenkins). Merge luôn do người làm.
- **Dự án trên máy này:** chỉ có **Todo List** (`TODO`), dự án chạy thử 2026-12-25 (mục 4): group `todo` trên
  GitLab local (`todo/todo`, `todo/todo-deploy`), job `todo-*`, ApplicationSet `todo`, dev chạy app todo ở
  `http://192.168.77.2:30100`. SHOP và Pay-Core đã gỡ hẳn. Dự án mới tạo bằng "+ New project": platform có thể tự
  tạo repo GitLab (kèm app mẫu), job Jenkins, MR pipeline, ApplicationSet ArgoCD trên cluster minikube `pay-mvp` (tên
  cluster cũ, dùng chung). Môi trường là dữ liệu, thêm/bớt trên UI. Từ 2026-12-28 CD có lựa chọn thứ hai:
  **Docker trên máy này** (không cần cluster/ArgoCD/registry, platform tự chạy container; mục 4).
- **Workspace của từng agent** là **pod sandbox** (runc, đã siết quyền; bỏ Kata 2026-12-28) trên cluster minikube
  `kata-poc` (agent-sandbox), tạo ngay khi
  tạo dự án (mỗi agent một VM), clone code từ GitLab, xem web app trong VM bằng **Preview**.
- **Code:** `~/workspace/jarvis-all/jarvis-platform-mvp`, git, remote `origin` =
  `git@github.com:ngocnamk3er/jarvis_eap.git` (private). Không có trong git: mọi `.env`, `backend/data/`, video demo.
- Mở **http://localhost:3000** → chọn vai trò ở thanh trên cùng (không có đăng nhập).

### Luồng hiện tại

Từ 2026-12-28 CI mặc định là **Platform build**: platform tự test MR (status `jarvis-ci`), sau merge tự test → build
image → sửa overlay, release tự sửa overlay; không Jenkins, không job, không Jenkinsfile, không MR pipeline, build đầu
tiên chạy ngay khi tạo dự án. Mô tả dưới đây là luồng **Jenkins** (vẫn chọn được, dự án TODO dùng nó).

1. **Tạo dự án** (form "+ New project"): Template → Project → Tools → **Pipeline** → Agents → Review → Create. Form
   chuyển sang màn tiến độ: (nếu chọn "GitLab: create new repositories") group + 2 repo + app mẫu + token Developer,
   project + thành viên + agent (+ GitOps `base/`, `overlays/<env>`), ArgoCD (đăng ký repo
   GitOps + tạo ApplicationSet `<key>` qua API, nếu form có ArgoCD API token), liệt kê tool MCP,
   Jenkins (credential `<key>-gitlab`, job `<key>-mr-ci` / `-ci` / `-promote` đọc Jenkinsfile từ `main`), MR "Add CI
   pipeline" (3 Jenkinsfile), sandbox. Bước lỗi có Retry. **Người merge MR "Add CI pipeline"** thì CI mới chạy.
2. **Làm ticket**: chat `@role` trong thread của ticket (Jira mock) → agent chạy `bash` trong sandbox của nó, push
   nhánh, mở MR → platform (watcher 30 s, không cần webhook) chạy `<key>-mr-ci` → status `jenkins-ci` trên MR →
   REVIEWER duyệt hoặc trả về DEV → **người merge** trong GitLab.
3. **Sau merge**: platform chạy `<key>-ci` (test → build → push registry → sửa version trong overlay các env
   "deployed by CI") → ArgoCD rollout lên `pay-mvp`. Dự án chọn CD **Docker**: build xong để image ngay trên máy (không
   push), sửa overlay như trên, rồi platform (`docker_cd.py`) thay container `jarvis-<key>-<env>`.
4. **Release**: DEVOPS gọi `release(<env>)` → platform kiểm luật (thứ tự promote; env được bảo vệ cần TECH_LEAD/PO
   bấm Approve) → `<key>-promote` FROM/TO/TAG → ArgoCD (hoặc Docker) rollout.

Dữ liệu chỉ có ở platform (Postgres): cấu hình dự án + token (dạng chữ thường), thành viên/agent/MCP, ticket Jira
mock, chat + checkpoint agent, luật môi trường, các lần duyệt. Tiến độ setup chỉ nằm trong RAM (mất khi restart).

## 2. Việc đang chờ quyết định

| # | Việc | Ai | Ghi chú |
|---|---|---|---|
| 1 | Dự án TODO (chạy thử 2026-12-25) đang để lại: giữ làm mẫu hay gỡ | anh | Đã chạy trọn form → repo mới → CI → ArgoCD → agent DEV viết app → review → merge → dev (mục 4). Chưa thử: release test/staging/production qua `todo-promote`, TESTER, dự án PV. |
| 2 | Agent làm quá phần được hỏi ("@ba hi" chạy cả chuỗi BA→PO→PM, sửa ticket) | anh | Đề xuất: chỉ làm đúng việc được hỏi; tự handoff chỉ DEV↔REVIEWER, TESTER→DEV. Chưa trả lời. |
| 3 | Đăng nhập Keycloak thay cho nút chuyển vai trò | anh | Chưa trả lời. |
| 4 | Deploy Jarvis lên server/cluster chung để người khác dùng | anh | Hiện chỉ chạy trên máy này; preview cần tên miền wildcard (`preview_domain`). |
| 5 | Cho TESTER mở Preview (kiểm thử nhánh trước khi merge) | anh | Cần cấp vé cho agent + thêm origin vào Playwright MCP. |
| 6 | Chạy `infra/backup/backup-data.sh` lần đầu sau khi chuyển Postgres | anh | Nhánh `backup-data` còn là bản SQLite trước 2026-12-25 (bản cuối có SHOP + Pay-Core); chạy lại sẽ thay bằng DB hiện tại (chỉ có TODO). Script đẩy lên GitHub. |
| 7 | Penpot cho dự án mới | anh | 2026-12-29: đã tạo file "Jarvis — BA designs" (Drafts của bot) và `target.json` trỏ sang nó; file cũ "Pay-Core — BA designs" giữ nguyên. Mọi dự án chọn Penpot vẫn dùng chung một file (board phân biệt bằng key); file riêng cho từng dự án thì platform phải tạo file và bridge phải mở nhiều tab — chưa làm. Bridge là process thường: khởi động lại máy phải chạy lại. |

Đã quyết: môi trường app chỉ qua Jenkins + ArgoCD (không còn server môi trường giả). Các hướng đã bàn nếu làm sau: ops console dạng sandbox + RBAC theo namespace; pod app chạy
Kata bằng `runtimeClassName` trong Deployment. **Không** dùng `Sandbox` cho môi trường app: đã thử, controller không
thay pod khi đổi image nên ArgoCD báo Synced mà vẫn chạy bản cũ.

## 3. Khởi động lại sau khi tắt máy, tạo dự án mới

Theo thứ tự. Các container docker (Postgres `jarvis-postgres`, Jenkins, GitLab, Penpot, `mermaid-mcp`,
`drawio-mcp`, `drawio-web`, `pay-registry`) tự chạy lại.

```bash
cd ~/workspace/jarvis-all/jarvis-platform-mvp

# 1. hai cluster
minikube start -p pay-mvp --keep-context
docker network disconnect pay-mvp kata-poc 2>/dev/null || true       # BẮT BUỘC trước khi start, xem dưới
minikube start -p kata-poc --keep-context
docker inspect kata-poc --format '{{json .NetworkSettings.Networks}}' | grep -q pay-mvp \
  || docker network connect --ip 192.168.77.3 pay-mvp kata-poc       # để sandbox gọi được dev/staging/prod (ArgoCD)

# 2. các process (mỗi lệnh một terminal, hoặc chạy nền)
(cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app)
(cd backend && .venv/bin/uvicorn app.jira_mcp_server:app --host 127.0.0.1 --port 8011)   # Jira MCP giả lập cho agent
(cd frontend && npm run dev)
(cd backend && .venv/bin/uvicorn app.preview:app --host 127.0.0.1 --port 8102)
(cd infra/penpot/bridge && set -a && . ../.env && set +a && node bridge.mjs)
# Playwright MCP cho TESTER: container infra/playwright (tự chạy lại sau khi khởi động máy)
```

Kiểm tra nhanh:

```bash
docker exec jarvis-postgres pg_isready -U jarvis               # accepting connections
curl -s localhost:8000/api/health
curl -s localhost:8011/health                                   # Jira MCP giả lập (agent mất Jira nếu nó tắt)
kubectl --context kata-poc -n jarvis-ws get sandbox            # sandbox tạo khi agent dùng lần đầu
kubectl --context pay-mvp -n argocd get applications           # <key>-<env> Synced (khi đã có dự án)
curl -s -X POST localhost:8000/api/servers/<server id>/exec -H 'content-type: application/json' \
  -d '{"command":"id; git log -1 --oneline"}'                  # uid=1000(jarvis)
```

Start `kata-poc` khi node còn gắn mạng `pay-mvp` thì minikube thấy 2 IP, báo "container addresses should have 2
values" và ghi đè cấu hình control-plane sang `192.168.77.3` (chứng chỉ chỉ hợp lệ cho `192.168.67.2`): etcd,
controller-manager, scheduler lỗi, sandbox mới Pending mãi. Sửa (đã gặp 2026-12-25): trong node, sao lưu rồi
`sed -i 's/192\.168\.77\.3/192.168.67.2/g'` trên `/etc/kubernetes/manifests/{etcd,kube-apiserver}.yaml` và
`/etc/kubernetes/{controller-manager,scheduler}.conf`, rồi `crictl stop` container kube-scheduler để nó đọc lại.

Nếu sandbox không READY (thường do quên remount `/dev/shm` trước khi pod chạy): remount, rồi tạm dừng và chạy lại
nó. Ổ dữ liệu được giữ.

```bash
kubectl --context kata-poc -n jarvis-ws get sandbox                 # tên dạng ws-srv-<id>, vd ws-srv-836b8e520b (DEV của TODO)
kubectl --context kata-poc -n jarvis-ws patch sandbox <tên> --type merge -p '{"spec":{"operatingMode":"Suspended"}}'
kubectl --context kata-poc -n jarvis-ws patch sandbox <tên> --type merge -p '{"spec":{"operatingMode":"Running"}}'
```

**Chỉ làm một lần** (máy này đã có; dựng máy khác xem mục 7): `backend/.env` (khoá LLM, `DATABASE_URL`,
`SANDBOX_ROUTER_TOKEN`), user Jenkins `jarvis-agent` + API token, account ArgoCD `jarvis` với token trong
`infra/deploy/.env` (cách tạo: `infra/deploy/README.md`, "Once: an ArgoCD account for the platform").

### Tạo dự án mới

**Chuẩn bị:** một **setup token GitLab** (Owner/Maintainer trên group cha, hoặc root; scope `api`). Token chỉ dùng
lúc tạo, platform không lưu; tạo xong thì thu hồi được. Không cần dựng tay repo, job Jenkins hay ApplicationSet.

Form "+ New project", template **Development project**:

| Bước | Điền |
|---|---|
| Project | Tên, key (vd `TODO`) |
| Version control | **GitLab: create new repositories** — URL `http://localhost:8929`, group cha (trống = group gốc tên `<key>` viết thường), setup token |
| CI | **Platform build** (mặc định, không điền gì; cần Docker trên máy chạy backend). Hoặc Jenkins `http://localhost:8080`, user `jarvis-agent`, API token |
| CD | **ArgoCD**: `https://192.168.77.2:30443`, token trong `infra/deploy/.env`, GitLab seen from ArgoCD `http://192.168.77.1:8929`, Environment URL `http://192.168.77.2:{node_port}`. **Hoặc Docker on this machine**: Environment URL `http://192.168.67.1:{node_port}` (sandbox vào được), port range riêng cho từng dự án, publish `0.0.0.0`; không cần cluster `pay-mvp` |
| Pipeline | Test image/command, Dockerfile, cổng app, health path. Jenkins thì thêm GitLab seen from Jenkins `http://gitlab:8929`. Bấm **Check connections** (GitLab, Docker/ArgoCD/Jenkins phải xanh) |
| Agents | Chỉ bật agent cần dùng: node `kata-poc` 4 GB, mỗi sandbox giới hạn 1,5 GB (không còn ~0,3 GB phí VM) |

Bấm **Create** → màn tiến độ 8 bước (repo + app mẫu → project → GitOps → ArgoCD → MCP → Jenkins → MR pipeline →
sandbox); bước lỗi có Retry. Không có token ArgoCD thì bước ArgoCD bị bỏ qua, tạo Secret + ApplicationSet tay theo
`infra/deploy/README.md`. Chọn Docker thì bước ArgoCD ghi "not used"; container của mỗi môi trường lên sau build CI
đầu tiên (Deployments → dòng "Docker: …" trên thẻ môi trường). Platform build: bước Jenkins và MR pipeline ghi "not
used", có thêm bước **First build** (build ngay `main`, app mẫu lên dev mà không cần ai merge gì).

**Sau khi tạo:**

1. **Người merge MR "Add CI pipeline"** trong GitLab → `<key>-ci` build app mẫu, lên dev.
2. **Jira Board** → tạo ticket → mở thread → **Run orchestrator** (hoặc tự nhắn `@ba` / `@dev ...`).
3. DEV làm, mở MR → Jenkins test MR (`<key>-mr-ci`) → `@reviewer` review.
4. **Người merge** (spec và code chung một MR, người merge đọc cả hai) → CI deploy dev, xem ở **Deployments**.
5. Lên test/staging/production: `@devops` release; production cần TECH_LEAD/PO Approve.

**Đừng sửa code backend khi agent đang chạy:** `--reload` khởi động lại backend, UI mất kết nối tới khi lượt agent
xong (Jira MCP đã tách ra :8011 nên agent vẫn dùng được Jira).

## 4. Đã làm

### 2026-12-30: Vẽ Penpot bằng SVG (`penpot_draw_svg`) + gợi ý sửa lỗi Penpot (commit 5aa5665)

- Vấn đề: Qwen 3.6 35B viết code `execute_code` hay sai API (thuộc tính read-only, `textAlign`, biến không có giữa các
  lần gọi…).
- Gợi ý sửa lỗi: `PENPOT_ERROR_HINTS` + `penpot_hint()` trong `agent_runner.py`. Lượt gọi Penpot MCP fail được thêm
  dòng "Hint: …" (vd. size → `shape.resize(w, h)`); lỗi "Value not valid … Code: :X" lạ có gợi ý chung.
- Tool mới `penpot_draw_svg(board, svg)` (`services/penpot_svg.py`), chỉ có khi project bật Penpot MCP có
  `execute_code`. Model viết 1 SVG cho mỗi màn hình; platform đọc SVG (viewBox, CSS đơn giản, %, em, tspan,
  dominant-baseline, text-anchor) rồi sinh script chạy qua `execute_code`:
  - rect/circle/ellipse/text/ảnh base64 → layer Penpot thật, tên theo id SVG, text sửa được (font mặc định của
    Penpot, màu từng tspan qua `getRange`, `lineHeight`);
  - path/line/polygon/polyline/use/gradient/nhóm xoay → `createShapeFromSvg`, sau khi kiểm ngữ pháp kỹ;
  - không vẽ được thì trả danh sách "Not drawn as written"; SVG đọc không được thì không gửi gì tới Penpot.
  - Prompt BA/design: màn hình mới vẽ bằng `penpot_draw_svg`, `execute_code` chỉ để sửa.
- Kiểm tra: fuzz 6000 SVG (Python, 0 lỗi), 3 lượt 192 SVG trên Penpot local (0 fail, 0 crash), stress 600 phần tử →
  3 phần, 900 layer, 32 s. Vị trí text so với Chromium cùng font: lệch ≤ 1 px.
- Phát hiện khi kiểm:
  - path sai ngữ pháp (`M350 40 l20 -20 l20 20 z34A`) làm `createShapeFromSvg` lặp tới khi tab bridge crash, mất board
    chưa lưu → giờ mọi thứ gửi vào import đều được kiểm trước;
  - MCP từ chối request > ~100 KB (413) → chia phần ≤ 60 KB / 250 layer;
  - `<image>` trong import cho group Penpot không đọc lại được → ảnh upload bằng `uploadMediaData`;
  - thông báo lỗi MCP in cả URL có `userToken` → `mcp_client.redact()` bỏ query string.
- Lưu ý: hằng số căn text đo trên Penpot 2.18, máy công ty cần cùng bản. Chưa thử với Qwen thật (mới test bằng script).
  Key MCP bot đã lộ một lần trong log phiên làm việc (lỗi 413), đổi key nếu lo.

### 2026-12-29: MR không xoá nhánh nguồn khi merge nữa (commit 62c6d7a)

- `create_mr` đặt `remove_source_branch: False`. Trước đây GitLab xoá nhánh khi merge MR, clone trong sandbox vẫn còn
  nhánh đó (và `origin/<nhánh>` khi fetch không prune), prompt lại bảo dùng lại nhánh của ticket → `git pull` fail
  (ca MR !3 ở máy công ty). Giữ nhánh thì việc sửa tiếp trên nhánh của ticket chạy được.
- Prompt DEV: dùng lại nhánh của ticket nếu sau `git fetch --prune origin` nó còn trên origin; prompt chung: nhánh do
  người xoá trên GitLab (tick "Delete source branch" lúc merge) thì tạo nhánh mới từ `origin/main`.
- MR tạo trước đó vẫn mang cờ xoá nhánh (cờ theo từng MR): bỏ tick lúc merge nếu muốn giữ. Nhánh cũ sẽ tích lại trên
  GitLab, dọn tay khi cần.

### 2026-12-29: Không còn MR rỗng đi lọt pipeline; model thấy được lệnh fail (commit 4dff317)

- Gặp ở máy công ty: MR !3 (`QD-1-spec`, head đã nằm trong main) và !4 (`DEV-REPAIR-TIMEOUT`, nhánh 0 commit) được
  tạo, "CI passed" (status `jarvis-ci` cũ trên commit đã test), REVIEWER approve, orchestrator chờ merge; fix thật nằm
  trên nhánh khác không có MR.
- Nguyên nhân: `create_mr` chỉ kiểm nhánh có trên GitLab; `mr_ci.test_head` không test lại commit đã có status; và
  model **không nhận được** cờ `ok` của tool (chỉ UI thấy ERR) — `git checkout X && git pull` fail mà model chỉ thấy
  "Switched to branch 'X'" + một dòng `fatal`. Nhánh `QD-1-spec` đã bị GitLab xoá khi merge MR !1
  (`remove_source_branch`), clone local vẫn còn nên checkout được, pull thì fail.
- Sửa:
  - `RestGitLab.changed_file_count` (compare API, từ merge base): `create_mr` từ chối nhánh không đổi file nào so
    với main, kèm hướng dẫn; `propose_files` coi như main đã có.
  - `mr_get` ghi "NO CHANGES" cho MR mở mà rỗng; `mr_diff` rỗng bảo REVIEWER request changes.
  - Kết quả tool fail gửi cho model bắt đầu bằng `[FAILED]`, bash thêm `(exit N)`; system prompt: sau `&&` các lệnh
    không chạy, không báo cáo/bàn giao bước chưa thấy thành công.
  - Prompt: `git fetch --prune origin`; nhánh của MR đã merge bị xoá, làm tiếp trên nhánh mới từ `origin/main`; DEV
    kiểm `git log origin/main..<branch>` trước `mr_create`.
- Chưa thử compare API trên GitLab thật (chỉ fake trong test). Chưa sửa: orchestrator gọi `wait_for human` thay vì
  tự `mr_list` (cần log lượt đó).

### 2026-12-29: Cheat sheet Penpot nói rõ `storage` sống bao lâu và dùng chung với ai (commit a3d8d86)

- Thử trên Penpot local: `storage` của `execute_code` nằm trong tab Penpot của bridge, mọi BA mọi dự án dùng chung
  (còn khoá từ lần thử hôm trước), khởi động lại bridge thì rỗng; bản thiết kế vẫn còn.
- Cheat sheet: lưu id theo key ticket (`storage["<ISSUE-KEY>"] = {…}`); `storage` là object thường (không có
  get/set, lỗi Qwen gặp), chỉ dùng trong một lượt, lượt sau tìm board theo tên `<ISSUE-KEY> <screen>`.
  `infra/penpot/README.md` ghi lại kết quả thử.

### 2026-12-29: CI không còn kẹt "running" vì job Auto DevOps của GitLab (commit a30fc31)

- Gặp ở máy công ty: MR !1 của QD có `jarvis-ci` success mà orchestrator chờ CI mãi. GitLab công ty bật Auto DevOps
  mặc định; repo không có `.gitlab-ci.yml` nên GitLab sinh 6 job (build, test, code_quality, container_scanning,
  semgrep-sast, secret_detection), không có runner nên pending mãi; `code_host._pipeline` đọc **mọi** status trên
  commit nên kết luận "running". GitLab local không gặp: Auto DevOps của instance tắt, 0 runner.
- `_pipeline` chỉ đọc `CI_STATUS_NAMES = ("jarvis-ci", "jenkins-ci")`; không có thì `none`. Orchestrator, `mr_get`
  (REVIEWER) và danh sách MR đều qua hàm này.
- `repo_setup` tạo repo code và `-deploy` với `auto_devops_enabled: False`; repo có sẵn thì không đụng.
- Dự án đã tạo ở công ty (QD): bỏ tick Settings → CI/CD → Auto DevOps cho `qd` và `qd-deploy`, Cancel pipeline treo
  của MR !1 (tắt Auto DevOps không huỷ pipeline đang có).

### 2026-12-29: Agent tự fetch, và biết sandbox của mình không ai khác thấy (commit a32382d)

- Clone trong sandbox chỉ được kéo **một lần** (`sandbox.provision`, khi sandbox được tạo; file
  `~/.jarvis-provisioned` chặn lần sau) và không ai cập nhật nó. BA/DEV vẫn mới nhờ prompt bắt `git fetch && checkout
  -B … origin/main`; PO/TESTER thì đọc bản cũ (không thấy spec BA đã merge).
- Chọn cách agent tự làm (không để platform fetch hộ): `repo_note` giờ ghi ngày commit đang checkout (`REPO_CHECK`
  thêm `git log -1 --format=%cI`) và dặn `git fetch origin`; trên nhánh mặc định không có thay đổi riêng thì
  `git pull --ff-only`; nhánh khác thì `git log HEAD..origin/<main>`.
- Cùng chỗ: sandbox và clone là của riêng agent; agent khác chỉ thấy cái đã push lên GitLab, ghi vào Jira hoặc viết
  trong thread. Commit + push trước khi handoff, trỏ tới nhánh / commit / MR (link GitLab), không trỏ tới đường dẫn
  hay cổng trong sandbox (cổng chỉ người mở được qua Servers → Preview).
- Áp dụng cho mọi role có shell (REVIEWER và Orchestrator không có shell).

### 2026-12-29: Agent không còn `cat docs/spec/README.md` khi dự án chưa có spec (commit d028df2)

- Triệu chứng: chat `@po` ở dự án mới (QD), thẻ live hiện `cat /workspace/repo/docs/spec/README.md` → ERR. Do
  `spec_flow` dặn mọi agent có repo "docs/spec/README.md is the index… read before you work", mà repo mới không có
  `docs/spec` cho tới khi spec đầu tiên của BA được merge.
- Prompt (`spec_flow`): `ls docs/spec` trước, chỉ đọc file có trong đó; không có `docs/spec` thì chưa có spec, làm
  tiếp. BA ghi mỗi file spec vào `docs/spec/README.md`, tạo nó và `changelog.md` nếu thiếu.
- Starter (`starter.py`) tạo sẵn `docs/spec/README.md` (mục lục trống + quy ước ID `R-<AREA>-<n>`) và
  `docs/spec/changelog.md`. Dự án đã tạo (QD…) không có hai file này; chỉ có phần prompt áp dụng.

### 2026-12-29: Tách phần thinking của model (cách của jarvis-backend) (commit 47c4bc0)

- Hai kiểu model trả thinking, như `ThinkingChatOpenAI` + `ThinkingParser` bên jarvis-backend:
  - **trường riêng** `reasoning` (OpenRouter) / `reasoning_content` (vLLM, DeepSeek): `langchain-openai` 1.6 bỏ
    cả hai; `chat_model` (`agent_graph.py`) dùng lớp con giữ lại vào `additional_kwargs["reasoning"]`;
  - **tag** `<think>…</think>` trong chữ: `backend/app/services/thinking.py` (parser theo token, giữ lại nửa tag).
    Thêm so với jarvis-backend: chỉ có `</think>` (template Qwen mở `<think>` trong prompt) thì phần trước nó là
    thinking (sự kiện live `rethink` đổi phần chữ đã hiện); `<think>` không đóng thì phần còn lại là thinking.
- Middleware `SplitThinking` (trong cùng) bỏ thinking khỏi câu trả lời trước khi vào hội thoại: tin nhắn lưu, ticket và
  lượt gọi model sau chỉ có câu trả lời. Thẻ live hiện thinking riêng (nghiêng, nhạt; thu gọn "Thought · N chars").
- Thinking **lưu kèm tin nhắn cuối** (commit 6628ff7): cột `thread_messages.thinking` (backend tự `ALTER TABLE … ADD COLUMN
  IF NOT EXISTS` khi khởi động), gom thinking mọi lần gọi model trong lượt (`SplitThinking.parts` → `GraphTurn.thinking`
  → `ctx.thinking`), tối đa 20.000 ký tự giữ phần cuối (`THINKING_LIMIT`). Tin nhắn agent và Orchestrator hiện dòng
  "Thought · N chars" thu gọn phía trên nội dung.
- Chưa thử với model thật (OpenRouter 402, Qwen ở máy công ty): khi chạy Qwen, xem thẻ live và tin nhắn có tách đúng
  không.

### 2026-12-29: Xem agent làm việc trực tiếp (stream từng tool call + token), Penpot không bị cắt, cheat sheet cho BA (commit faf515d)

- **Live view.** `backend/app/services/live.py` là hub pub/sub trong process: mỗi lượt agent (`_run_llm_agent`) mở một
  run, đẩy `step_start` / `step` cho từng tool call, `model_start` / `text` cho từng token (callback `TokenStream`,
  chỉ node `model`, không lấy node tóm tắt), `run_end` (kèm lỗi nếu hỏng); `_insert_msg` đẩy `message`. SSE:
  `GET /api/projects/{pid}/threads/{key}/live` gửi snapshot rồi sự kiện, mỗi kết nối tối đa 25 s (uvicorn `--reload`
  chờ response mở) rồi EventSource tự nối lại (`retry: 1000`). `chat_model` truyền `streaming=True` (LangChain chỉ
  stream khi tham số được truyền rõ). Frontend: `useThreadLive` + `LiveRunCard` trong `WorkspaceView` (thẻ viền đứt:
  từng tool đang chạy / xong OK-ERR + output, chữ chảy ra từng token, bỏ markup DSML).
  - Giới hạn: hub nằm trong một process — chạy 2+ pod backend thì phải chuyển sang Redis pub/sub.
  - Đã test backend (thứ tự sự kiện, lỗi, model không stream) và SSE qua proxy Next (không bị buffer); **chưa xem trên
    UI với agent thật** vì cụm sandbox `kata-poc` đang tắt (lượt agent treo ở `repo_note`).
- **Penpot không bị cắt nữa.** Trước đây output tool cắt ở 4000 ký tự, kết quả MCP ở 6000, mô tả tool MCP ở 1000 —
  hướng dẫn `high_level_overview` (29k) mất phần `resize` / `fills`. Giờ: `MCP_OUTPUT_LIMITS` (`agent_runner.py`)
  cho `penpot__high_level_overview` 32k, `penpot__penpot_api_info` 12k và lấy nguyên ở tầng MCP; mô tả tool Penpot
  2000 (`MCP_DESCRIPTION_LIMITS`), discovery giữ 4000. Output bị cắt có dòng `[output cut at N of M characters]`.
  Dự án đã có giữ mô tả 1000 ký tự cũ cho tới khi discovery chạy lại.
- **Lỗi Penpot tính là lỗi.** MCP Penpot trả `Tool execution failed: ...` mà không có `isError`; trước đây UI hiện OK.
- **Cheat sheet Penpot cho BA** (`PENPOT_CHEAT_SHEET`, chỉ thêm khi dự án bật MCP Penpot): từng đoạn đã chạy thử trên
  Penpot 2.18 local. Tham khảo skill MIT ar27111994/penpot-mcp và github/awesome-copilot `penpot-uiux-design`, nhưng
  vài điều trong đó sai với 2.18 (x/y của con ghi được, thứ tự append là thứ tự lớp, flex cột không đảo). Nâng cấp
  Penpot thì chạy lại các đoạn mẫu (`infra/penpot/README.md`).

### 2026-12-29: Gõ "@" trong ô chat gợi ý agent (commit 94769cc)

- `frontend/src/components/MentionInput.tsx` thay ô chat của thread (`WorkspaceView`): gõ `@` hiện các agent dự án đang
  bật (thứ tự PO, PM, BA, DEV, REVIEWER, TESTER, DEVOPS, PENTEST), lọc theo đầu tag / alias (`@qa`, `@review`, `@ops`,
  `@security`) / chữ trong tên agent; ↑↓, Enter hoặc Tab chèn `@role `, Esc đóng; khi danh sách mở Enter không gửi.
  Tag lấy theo `ROLE_MENTION_MAP` (`agent_runner.py`): thêm role mới thì sửa cả hai chỗ.
- Thử trên app thật (dự án QC), không gửi tin nào.

### 2026-12-29: Kịch bản test đi hết luồng người dùng, có sẵn prompt (commit c43fd12, 1153888, 798fcbe, 87c58f5, 6e4e841)

- `docs/TEST_SCENARIO.md` viết lại: dự án mới `QD` (cổng `30200-30219`) bật PO, BA, DEV, REVIEWER, TESTER → mô tả dự án
  cho `@po` trong Project thread (prompt dán sẵn, yêu cầu đúng 3 story) → chạy orchestrator lần lượt `QD-1..3`, người
  merge ở giữa → tự bấm thử app. Kèm bảng prompt khi ticket bị kẹt. **Chưa chạy thử** (OpenRouter hết credit, 402).
- (1153888) Dự án trong kịch bản bật thêm Design (Penpot), Diagram check (Mermaid), Editable diagrams (draw.io); prompt
  cho PO yêu cầu mỗi story có phần "Thiết kế"; bước 4.2b kiểm thiết kế trước merge. Bridge Penpot
  (`infra/penpot/bridge`) phải chạy, không thì Penpot báo "no connected plugin" (2026-12-29 nó đang tắt).
- (798fcbe) `infra/penpot/README.md` giải thích vì sao cần bridge (MCP của Penpot chỉ chuyển lệnh tới plugin trong
  một tab Penpot đang mở của chủ MCP key) và tài khoản bot (chủ key; bridge tự đăng nhập bằng nó); máy khác: chạy lại
  bridge sau khi khởi động lại, đặt `CHROME_PATH` nếu không có Chromium bản 1228.
- (87c58f5) File thiết kế mới "Jarvis — BA designs" (Drafts của bot), `infra/penpot/bridge/target.json` trỏ sang nó; file
  "Pay-Core — BA designs" giữ nguyên. README có mục `target.json` và cách đổi file.
- (6e4e841) Kiểm xem trực tiếp: bước 3 ghi thẻ live của PO phải hiện gì (tool call OK/ERR, chữ chảy, F5 vẫn thấy),
  bước 4.2a kiểm thẻ của từng agent trong thread ticket (Penpot lỗi phải là ERR), thêm dòng trong bảng kết quả.
- `infra/playwright/README.md`: dung lượng image, và cách pull tag `-amd64` / `-arm64` khi Docker cũ báo
  "OCI image index found".

### 2026-12-28: Chạy kịch bản test (QA, QB, QC), sửa REVIEWER / TESTER / DEV, Playwright mặc định (commit 90efdbe)

- **Chạy `docs/TEST_SCENARIO.md`** 3 lần (dự án QA, QB, QC, Platform build + Docker CD). QB chạy trọn 7 bước: setup
  10 s, BA → DEV → CI → REVIEWER ~6,5 phút, merge → dev → TESTER done ~5,5 phút. Lỗi tìm thấy và đã sửa:
  1. **REVIEWER không gửi verdict** (QA): đọc lại cùng file 11 lần, hết 24 vòng, chỉ viết "APPROVED" trong chat; MR
     không có approval mà orchestrator vẫn chờ merge. Sửa: cùng nội dung đọc lần hai trong một lượt chỉ trả lời nhắc
     (`_first_read`); diff/file bị cắt ở 14 000 ký tự thì ghi rõ; prompt "verdict chỉ trong chat không tính";
     `wait_for merge` bị từ chối khi MR chưa có approval (dự án có REVIEWER). Badge "changes requested" theo verdict
     **mới nhất** (`_last_verdict`).
  2. **App giao ra hỏng giao diện mà mọi agent báo PASS** (QB): JS có `{{` (chuỗi format Python không được format) nên
     script không chạy; test của DEV chỉ kiểm HTML, TESTER không có trình duyệt. Sửa: DEV phải `node --check` script
     của trang trước khi push (test gọi node phải tự skip khi CI không có node); TESTER không có trình duyệt thì
     `node --check` và ghi tiêu chí UI là "not verified (no browser)", có trình duyệt thì UI chỉ tính khi tự thao
     tác; orchestrator ghi tiêu chí chưa kiểm vào báo cáo cuối.
  3. **Template Dev có ô "Browser for the Tester"** (Playwright MCP cho TESTER), form chọn sẵn (`default` của slot,
     `public()` giữ lại). Dịch vụ Playwright MCP (:8931) phải chạy khi tạo dự án; `--allowed-origins` thêm
     `http://192.168.67.1:*` và `http://192.168.77.2:*`. Chạy bằng container `infra/playwright` (trước đó là
     `npx` trên máy). Dự án đã tạo không có
     Playwright (tool cố định theo template).
- **Đã thử bỏ rồi gỡ:** platform tự merge (token Maintainer riêng) — anh quyết giữ người merge. Cột
  `projects.git_merge_token` còn trong Postgres (rỗng, không dùng).
- **Chưa kiểm được:** TESTER có Playwright trên dự án thật (chưa tạo được dự án mới), TESTER không trình duyệt dùng
  `node --check` (QC dừng trước bước TESTER vì **OpenRouter hết credit**, lỗi 402: request xin tối đa 131 072 token).
- Để lại (dữ liệu test): dự án QA (MR !1, !2; QA-2 chạy nhầm), QB (QB-1 done, giao diện hỏng), QC (QC-1 blocked),
  container `jarvis-qa-dev` / `jarvis-qb-dev` / `jarvis-qc-dev`.
- Thử: 92 test pass, `tsc` sạch.

### 2026-12-28: Orchestrator cho từng ticket (commit 17c30e0)

- **Là gì:** agent LLM của nền tảng (vai `ORCHESTRATOR`, không cần tạo agent) chạy một ticket từ spec tới QA trên
  env đầu tiên. Người bấm **Run orchestrator** trên thanh tím của thread ticket; **Stop** dừng sau lượt đang chạy.
- **Cách chạy** (`backend/app/services/orchestrator.py`, mode `conductor` trong agent_runner.py): mỗi lượt nó
  `delegate` cho BA/DEV/REVIEWER/TESTER (agent làm trong thread ticket như khi người nhắn) rồi kết thúc bằng
  `wait_for` một sự kiện hoặc `finish` (done/blocked). Giữa các lượt nó ngủ, chạy nền (không giữ request HTTP).
  `watch()` mỗi `ORCHESTRATOR_SECONDS` (15 s) xem sự kiện: CI của MR xong, MR được merge/đóng, env chạy đúng version
  (hoặc build CI của version đó fail); `ci` chờ tối đa 45 phút, `deploy` 30 phút rồi đánh thức để nó tự xem. Người nhắn
  trong thread **không tag agent** thì đánh thức nó (trả lời câu hỏi hoặc chỉ đạo thêm); tag `@dev`… vẫn nói thẳng với
  agent khi nó đang ngủ; khi nó đang chạy lượt thì chat bị từ chối (409).
- **Luật:** merge vẫn là của người; nó không giao DEVOPS (release là việc người). Agent được giao mà gọi `handoff` thì
  không tự nối tiếp, chỉ báo đề xuất về orchestrator. Merge khi orchestrator đang chạy ticket: không tạo bước "Approve
  QA", orchestrator tự giao TESTER trên env CI tự deploy (dev). Tối đa 30 lượt / 25 lần giao mỗi lần chạy, quá thì
  blocked. Restart backend giữa lượt: chuyển sang chờ người. Lỗi model/Jira: blocked, ghi lý do trong thread.
- **Bảng** `orchestrations` (một dòng mỗi ticket). API: `GET/POST /api/projects/<id>/threads/<key>/orchestrator`,
  `POST .../orchestrator/stop`; `GET /threads` có thêm `orchestration`. UI: `frontend/src/components/OrchestratorBar.tsx`.
- **Thử:** 86 test pass (+5: giao việc → chờ người → người trả lời → done; chặn 409 / restart / Stop; kiểm tham số
  `wait_for`; đánh thức khi env chạy version + quá hạn; merge không tạo bước QA). Chạy thật trên TDL-1 qua UI: 1 lượt,
  ~7 s, đọc MR !1 + deploy_status, đang **chờ người merge MR !1**.

### 2026-12-28: Bỏ cổng Tech Lead duyệt spec (commit adb689d)

- Cho luồng MVP gọn: BA viết spec, DEV code trên cùng nhánh, **một MR** cho cả hai; người merge MR (maintainer, thường
  là Tech Lead) đọc cả spec lẫn code, không còn bước "Approve spec" riêng. Trước đây cổng này chỉ hiển thị, không chặn
  được merge trong GitLab (không có CODEOWNERS).
- Bỏ: `services/spec_review.py`, API `POST /code/mrs/<iid>/spec-approve`, các trường `spec_*` của MR, dòng "Spec: …"
  trong `mr_get` của agent, câu về Tech Lead trong prompt spec, `SpecApproval.tsx` (ô duyệt ở Code & Reviews và
  Specification, badge "spec: Tech Lead"), bảng `spec_approvals` khỏi schema. Bảng cũ trong Postgres **còn nguyên**
  (1 dòng của TODO), không xoá.
- TECH_LEAD vẫn còn: maintainer (merge), duyệt production, sửa môi trường.
- Thử: 81 test pass (+1 test cổng đã bỏ), `tsc` sạch, Code & Reviews / Specification của TDL không lỗi.

### 2026-12-28: Chạy thử dự án Todolist (TDL) từ đầu, sửa 4 lỗi tìm thấy (commit 2a8c941)

- **Chạy thử** qua form thật: Mock Jira, GitLab tạo repo mới (token root tạm, đã thu hồi), Platform build, Docker CD
  (`http://localhost:{node_port}`, cổng 30120-30139), 4 agent BA/DEV/REVIEWER/TESTER. Setup xong ~10 s, build #1
  10 s, `jarvis-tdl-dev` chạy ở :30120. Prompt: `@ba` viết spec → tự chuyển DEV → DEV viết app (REST + giao diện, 25
  test) trên `TDL-1-spec`, MR !1; build #3 fail (test dùng `requests`, CI chỉ cài pytest) → `@dev` đọc log CI, sửa,
  build #4 pass → `@reviewer` approve. MR !1 **chờ người merge** (chưa merge). Đã build nhánh
  thành container riêng và bấm thử giao diện: thêm / xong / xoá / lọc đều chạy, dữ liệu trong bộ nhớ.
  URL env đặt `localhost` nên TESTER trong sandbox không mở được app (form có nhắc; dự án sau dùng IP).
- **Sửa** (commit 2a8c941):
  1. Prompt DEV nói CI test ở image nào, bằng lệnh gì, chỉ có cái lệnh cài (`ci_test_note`, agent_runner.py). Lệnh
     test mặc định cài thêm `requirements.txt` khi có (`DEFAULT_TEST_COMMAND`); app mẫu có `requirements.txt`,
     Dockerfile cài nó và `COPY . .` (trước chỉ copy `app.py`). Dự án đã tạo (TDL) giữ lệnh cũ: prompt bảo dùng thư
     viện chuẩn.
  2. Commit mới của MR có status `pending` ngay (mr_ci.test_head, trước khi build có slot); `mr_get` thấy CI "none"
     thì khởi động build luôn, không chờ watcher.
  3. Danh sách MR đọc approval + note review cho từng MR (song song), badge không còn "awaiting review" sai. Note đọc
     30 cái mới nhất (trước là 30 cái cũ nhất).
  4. Spec + code chung một MR là thiết kế, giữ nguyên; BA không tự mở MR khi ticket còn code (DEV mở, đặt tên theo
     việc ticket làm). Tin nhắn cuối của agent là báo cáo ngắn, không suy nghĩ thành tiếng.
- Thử: 80 test pass + test Docker thật; lệnh test mới chạy thật trong `python:3.13-slim` với `requests` trong
  `requirements.txt`.

### 2026-12-28: Platform build thay Jenkins, sandbox bỏ Kata (commit 89bac71)

- **CI "Platform build"** (`backend/app/services/builder.py`), lựa chọn CI đầu tiên (mặc định) trên form; Jenkins vẫn
  là lựa chọn thứ hai. Mỗi build là một dòng bảng `builds` (số thứ tự theo dự án, log tối đa 60k ký tự, che token):
  - **mr**: clone đúng commit, `docker run <test image> sh -c <test command>` (user của backend, mạng mặc định của
    Docker), gắn status `jarvis-ci` lên commit (running → success/failed). Watcher 30 s và `mr_create` khởi động nó.
    `mr_get` của agent lấy cuối log từ bảng này.
  - **ci** (sau merge, và bước "First build" khi tạo dự án): test → `docker build -t <key>-app:<sha7>` (ArgoCD thì
    thêm tag registry + push) → `environments.set_versions` sửa 2 dòng version trong overlay các env "deployed by CI".
  - **release**: deploy.release kiểm luật như cũ rồi sửa overlay env đích sang version của env nguồn.
  - ci/release một cái một lúc mỗi dự án; tối đa `BUILD_PARALLEL` (2) build cùng lúc; restart thì build dở thành
    failed. Deployments: danh sách build, bấm để xem log (`GET /api/projects/<id>/deploy/builds/<n>`); agent DEVOPS
    thấy build + cuối log build lỗi trong `deploy_status`.
- **Sandbox bỏ Kata**: pod chạy runc, siết quyền (uid 1000, `runAsNonRoot`, drop ALL capabilities, không leo quyền,
  seccomp `RuntimeDefault`, không token API). Sandbox cũ trên Kata: lần bật sau platform bỏ `runtimeClassName` khỏi
  template, tạm dừng rồi bật lại (giữ volume). Bỏ setting `sandbox_runtime_class`.
- Thử: 78 test pass (+4 Platform build, sửa test manifest sandbox) + 1 test chạy thật (`JARVIS_REAL_DOCKER=1`): app mẫu
  test trong `python:3.13-slim`, build image, overlay dev đổi, `docker_cd` chạy container, `/health` đúng version; đã
  dọn. Sandbox runc thử thật trên `kata-poc` (sandbox mới + sandbox tạo kiểu Kata được chuyển sang), đã xoá 2 sandbox thử.
  Hai sandbox của TODO đang `Unknown` (pod Kata cũ), sẽ chuyển sang runc khi bật lại. **Chưa** chạy trọn một dự án
  Platform build với GitLab thật (cần setup token).
- Gặp khi start `kata-poc`: node bị gắn mạng `pay-mvp` với IP `192.168.77.2` (trùng node `pay-mvp`), minikube không
  lên. Đã gỡ, start, gắn lại với `--ip 192.168.77.3`.

### 2026-12-28: Docker là lựa chọn CD thứ hai (commit 4a1130f)

- Form, slot CD: **ArgoCD** (như cũ) hoặc **Docker on this machine**. Docker hỏi: repo GitOps (bỏ qua khi platform
  tạo repo), job release, Environment URL, dải cổng trên máy, địa chỉ publish (`0.0.0.0` mặc định). Bước Pipeline
  không hỏi registry nữa; không có replicas (mỗi môi trường một container).
- Repo GitOps vẫn là nơi ghi ai chạy bản nào: `overlays/<env>/kustomization.yaml` y như ArgoCD (newName là
  `<key>-app`, không có registry), Jenkins vẫn chỉ sửa dòng version. Đổi sang ArgoCD sau này chỉ cần thêm
  ApplicationSet.
- Jenkinsfile CI: Docker thì chỉ `docker build -t <key>-app:<sha>` trên Docker của máy (socket mount trong
  `infra/jenkins`), không push. Biến `ROLLOUT` chỉ để in log ai rollout.
- `backend/app/services/docker_cd.py` làm phần của ArgoCD: mỗi 15 s (`DOCKER_CD_SECONDS`, 0 = tắt) và ngay sau khi
  platform tự commit, đọc overlay → container `jarvis-<key>-<env>` (`--restart unless-stopped`, `-p
  <bind>:<port>:<app_port>`, `APP_ENV`/`APP_VERSION`, nhãn `jarvis.*`). Đổi version/cổng thì thay container, bị stop
  tay thì bật lại, overlay mất thì xoá. Image chưa có trên máy thì báo lỗi và **giữ container cũ**. Không đọc được
  repo thì **không đụng gì** (không coi là "hết môi trường").
- Deployments: thẻ môi trường có dòng "Docker: …" (running / waiting / error / restarting), chữ "ArgoCD" đổi theo
  CD của dự án; prompt agent và README repo GitOps cũng vậy.
- Thử: 74 test pass (thêm 7 test Docker); chạy thật với Docker trên máy bằng dự án giả `jvtest` (chờ build → chạy
  `aaa1111` → đổi `bbb2222` → `docker stop` tự bật lại → xoá overlay thì container mất; `/health` đúng version),
  đã dọn image/container thử. **Chưa** chạy trọn một dự án Docker qua GitLab + Jenkins thật.

### 2026-12-25: Jenkins và GitLab vào infra/, README tổng quan infra + Postgres (commit d3a91ec, 994b2f6, 4b4df86)

- `infra/jenkins/` (Dockerfile + compose, thêm plugin `mcp-server` vào image) và `infra/gitlab/` chép từ repo khác
  (`~/workspace/jarvis/{jenkins,gitlab}`). Compose ghim `name: jenkins` / `name: gitlab` nên quản lý luôn container
  và volume đang chạy (dry-run: "Running", không tạo lại). README có cách tạo user `jarvis-agent` + token, mật khẩu
  root GitLab, setup token, 4 địa chỉ GitLab. Volume GitLab/Jenkins **chưa** nằm trong `backup-data.sh`.
- `infra/README.md`: bảng 9 thư mục (chạy gì, cổng, có tự chạy lại không), thứ tự dựng máy mới, các `.env` (chỉ tên
  biến), dữ liệu nào backup có/không.
- `infra/postgres/README.md`: DB giữ gì, pool + checkpoint, DB test `jarvis_test`, xem bên trong, dump/restore tay.

### 2026-12-25: màn đầu mới, Mermaid và draw.io mỗi cái một thư mục (commit 8c3e01a, 2e0f63e, 7d6cc54)

- Chưa có dự án nào thì trang chủ là `frontend/src/components/EmptyPlatform.tsx`: nền chuyển màu + lưới, 2 thẻ
  template (Development project, Product verification), dải luồng ticket → deploy. Bấm thẻ thì form mở ở bước
  **Project** với template đã chọn (prop `initialTemplate` của `NewProjectWizard`). Máy này có dự án TODO nên không
  thấy màn này; ảnh chụp bằng Playwright trả `GET /api/projects` rỗng.
- `infra/mermaid/` (container `mermaid-mcp`, :1122) và `infra/drawio/` (`drawio-mcp` :3001 + `drawio-web` :8095,
  không token) thay cho `infra/spec-mcp/`. Cổng và URL trong form không đổi. Ghi chú Tech Lead
  duyệt spec + CODEOWNERS chuyển sang `README.md`.
- HANDOVER mục 3 có thêm phần "Tạo dự án mới" (commit 70b3410).

### 2026-12-25: platform tự tạo repo GitLab + app mẫu, chạy thử TODO (commit 120f8d6)

- Version control có thêm lựa chọn **"GitLab: create new repositories"**: GitLab URL, group cha (để trống = group
  gốc `<key>`), **setup token** của Owner/Maintainer group cha (scope `api`, dùng một lần, **không lưu**). Khi bấm
  Create, trước khi ghi gì vào DB, platform tạo group `<cha>/<key>`, repo `<key>` (commit đầu là app mẫu) và
  `<key>-deploy` (README), bảo vệ `main` (code: không ai push, Maintainer merge; GitOps: Developer push), tạo group
  access token Developer `jarvis-<key>` (364 ngày) và dự án giữ token này như khi làm tay. Ô "GitOps repository"
  không còn hỏi (tự điền). Chạy lại thì dùng lại cái đã có, `main` có rồi thì để nguyên. Màn tiến độ có bước đầu
  "GitLab: group, repositories and starter app".
- App mẫu (`backend/app/services/starter.py`): Python thuần, `GET /` và health path của form trả env + version
  (`APP_ENV`, `APP_VERSION` do overlay đặt), 2 test pytest, `Dockerfile` — khớp pipeline sinh ra nên merge MR
  "Add CI pipeline" xong là CI build + deploy được dev ngay.
- Code: `backend/app/services/repo_setup.py`; "Check" trên form thử setup token (quyền Maintainer/Owner trên group
  cha, group đã có thì báo "reuses"). Test bằng GitLab giả lập.
- **Đã chạy thử trọn với dự án thật "Todo List" (key `TODO`)**: form (repo mới, Jenkins, ArgoCD) → 8 bước setup xanh
  ngay lần đầu → merge MR !1 "Add CI pipeline" → `todo-ci` #1 deploy app mẫu lên dev → ticket TODO-1, agent DEV
  viết app todo (stdlib, 17 test) và mở MR !2 → `todo-mr-ci` xanh → REVIEWER yêu cầu Tech Lead duyệt spec → duyệt
  trên UI → merge → `todo-ci` #2 → dev chạy `405a630` ở `http://192.168.77.2:30100`. Dự án TODO **vẫn để lại**
  (group `todo` trên GitLab, job `todo-*`, ApplicationSet `todo`, 2 sandbox). Setup token là PAT tạm của root, đã
  thu hồi sau khi chạy.
- Sửa trong lúc chạy thử: (1) GitLab 17.5.2 trả 500 cho `/merge_requests/<iid>/diffs?per_page=…` (NoMethodError):
  `code_host._diff_files` chuyển sang `/changes` khi gặp 500 (trước đó trang Code & Reviews và REVIEWER không đọc
  được diff); (2) Deployments báo "down" với app không có `"status"` trong health: giờ chỉ cần 200 + JSON (có
  `status` thì phải là `ok`), và đọc health path của form thay cho `/health` cứng; app mẫu trả thêm
  `"status": "ok"`; (3) banner setup tự bỏ dòng "Merge MR !1" khi watcher thấy pipeline đã vào `main`.
- Còn thấy: agent DEV chạm giới hạn 24 lượt gọi tool (vẫn xong việc); app agent viết chỉ thêm việc bằng nút Add
  (Enter không được); backend `--reload` khởi động lại khi sửa code lúc agent đang chạy làm Jira MCP (khi đó chạy
  trong backend) lỗi suốt lượt chạy của DEV.
- Vì vậy **Jira MCP giả lập tách ra process riêng** `app/jira_mcp_server.py` (`127.0.0.1:8011`, setting
  `JIRA_MCP_URL`; thay `PLATFORM_BASE_URL`), dùng chung Postgres với bảng Jira của platform. Backend không còn
  `/mcp/jira`; khi khởi động nó tự chuyển URL Jira MCP cũ của agent sang server mới (`db._point_jira_mcps`).
  Phải chạy process này cùng backend (mục 3).

### 2026-12-25: platform tự tạo ApplicationSet (commit 120f8d6)

- Form CD có thêm **ArgoCD API token** (không bắt buộc) và **GitLab URL seen from ArgoCD** (máy này:
  `http://192.168.77.1:8929`). Có token thì bước setup mới **"ArgoCD: repository and ApplicationSet"** (Retry được)
  gọi API ArgoCD: đăng ký repo GitOps bằng token GitLab của dự án, tạo/cập nhật ApplicationSet `<key>` (mỗi
  `overlays/<env>` → app `<prefix><env>`, namespace `<prefix><env>`). Không có token thì bước đó "skipped" và làm
  tay như cũ. "Check GitLab & Jenkins" thử luôn token ArgoCD và quyền của nó. Code: `backend/app/services/argocd.py`.
- ArgoCD trên `pay-mvp`: thêm account `jarvis` (chỉ có apiKey) + role `jarvis-platform` (applicationsets trong
  project `default`, repositories). Token ở `infra/deploy/.env` (`ARGOCD_TOKEN`). Cách làm lại:
  `infra/deploy/README.md`, mục "Once: an ArgoCD account for the platform".
- Đã thử với ArgoCD thật (tạo, cập nhật, xoá một ApplicationSet tạm), rồi chạy trọn với dự án TODO.
  ArgoCD thử kết nối repo khi đăng ký: token hoặc URL sai thì bước báo lỗi ngay ("authentication required").
- Token ArgoCD giữ giống token MCP (`project_tools.headers_json`, che khi liệt kê); đổi được qua API credentials
  của tool rồi Retry bước ArgoCD.

### 2026-12-25: SQLite → Postgres (commit 9c8a587)

- DB của platform và checkpoint LangGraph của agent giờ ở **Postgres** `infra/postgres` (container `jarvis-postgres`,
  `postgres:16-alpine`, chỉ mở `127.0.0.1:5433`, volume `jarvis-pgdata`, `restart: unless-stopped`; mật khẩu trong
  `infra/postgres/.env`). Backend đọc `DATABASE_URL` trong `backend/.env`.
- `app/db.py`: pool psycopg; `conn.execute("... ?", ...)` giữ nguyên cách viết (tự đổi `?` → `%s`), dòng trả về vừa
  là tuple vừa là mapping như `sqlite3.Row`. Schema là bản cuối (bỏ `_migrate`, bảng `ticket_messages`/`git_tokens`,
  cột `ci_command` đã chết). Checkpoint: `AsyncPostgresSaver` + `aprune(keep_latest)`.
- Dữ liệu SHOP đã chép bằng `backend/scripts/sqlite_to_postgres.py` (đủ mọi bảng + checkpoint; bỏ 1 dòng MCP mồ côi
  của SHOPX). File SQLite cũ đã xoá cùng đợt dọn dẹp bên dưới.
- Test chạy trên DB riêng `jarvis_test` cùng server (tạo lại mỗi lần chạy, xoá sạch trước mỗi test; tên DB phải
  kết thúc `_test`, nếu không test dừng). Cần Postgres đang chạy để chạy test.
- Backup (`infra/backup/backup-data.sh`) lấy `pg_dump` (`data/platform.pgdump`) thay cho file SQLite.
  Khôi phục: `createdb` rỗng rồi `pg_restore -d <db> platform.pgdump`.

### 2026-12-25: bỏ phụ thuộc máy/thư mục, gỡ Pay-Core (commit 9c8a587)

- Server cũ kiểu `local`/`ssh`/`docker` có chủ (một thành viên) tự chuyển thành sandbox Kata của người đó khi backend
  khởi động (`db._servers_to_sandboxes`, giữ id). 7 server SHOP đã chuyển; sandbox DEV đã thử: lên, clone shop-demo.
  Sandbox tạo khi dùng lần đầu (node kata-poc chỉ 4 GB: không bật cả 7 cùng lúc).
- Token router: chỉ đọc `SANDBOX_ROUTER_TOKEN` trong `backend/.env` (đã chép sang); backend không còn dò file trong
  `infra/`. `backend/.env` và DB (`DATABASE_PATH` tương đối) tính theo thư mục `backend/`, chạy từ đâu cũng được.
- Overlay GitOps không còn đoán `pay-refunds`/`refunds`/registry: dự án thiếu `image`/`image_registry`/`app_name` báo lỗi.
- Các migration demo Pay-Core (`mem_ba`, `proj_pay_core`, URL MCP `127.0.0.1:...`) chuyển sang `tests/demo_seed.py`;
  Playwright MCP nhận ra theo tên tool, không theo URL.
- Đã gỡ Pay-Core: dự án + mọi dòng DB, checkpoint, 4 sandbox `ws-srv-u-*` (+ ổ), job `pay-core-*`, ApplicationSet
  `refunds` + namespace `pay-*`, container/image `pay-gitops`, image local `pay-refunds:*`, `backend/data/remotes` và
  `workspaces`. Trước đó đã gói vào `backend/data/archive/pay-core-2026-12-25.tgz`: repo bare (mọi nhánh), commit
  `d578fe0` chỉ có ở workspace local cũ (bundle), DB trước khi xoá. File lưu trữ này cũng đã xoá (đợt dọn dẹp bên
  dưới).

### 2026-12-25: form tạo dự án sinh pipeline Jenkins, có màn tiến độ (commit 9c8a587)

- Template Dev có thêm bước **Pipeline** (sau Tools): URL GitLab nhìn từ Jenkins, tên job test MR, image + lệnh test,
  Dockerfile; có CD thì thêm registry đẩy/kéo, cổng app, đường health. Bên dưới là xem trước các file sẽ sinh
  (`Jenkinsfile`, `jenkins/mr.Jenkinsfile`, `jenkins/promote.Jenkinsfile`, có CD thì cả `base/` của repo GitOps),
  có thể sửa tay; danh sách job Jenkins; nút **Check GitLab & Jenkins** thử token trước khi tạo.
- Bấm Create thì form chuyển sang **màn tiến độ** (`setup_run.py`, `SetupSteps.tsx`): project → GitOps → MCP →
  Jenkins (credential `<key>-gitlab` + job "Pipeline from SCM" đọc Jenkinsfile từ `main`) → MR "Add CI pipeline" từ
  nhánh `jarvis/ci-pipeline` → sandbox. Bước lỗi hiện lý do + **Retry**; ô "Left for a person" ghi việc người phải
  làm (merge MR). Trang dự án cũng hiện các bước này. Trạng thái giữ trong bộ nhớ: restart backend là mất (dự án vẫn còn).
- Không cần webhook (token Developer không tạo được): `mr_ci.watch()` mỗi `MR_WATCH_SECONDS` (30 s) tự chạy job test
  cho head MR mới và chạy CI sau khi merge. Chỉ chạy job test khi `main` đã có `jenkins/mr.Jenkinsfile` (tức MR
  "Add CI pipeline" đã merge).
- Dự án đã có từ trước: `POST /api/projects/<id>/pipeline` (`{"values": {...}}`, cùng các trường của bước Pipeline)
  thay job Jenkins và mở MR "Add CI pipeline"; trang dự án hiện 2 bước đó. Base GitOps đang có giữ nguyên.
- **SHOP đã chuyển sang pipeline này** (2026-12-25): job `shop-mr-ci`/`shop-ci`/`shop-promote` giờ là "Pipeline from
  SCM", credential mới `shop-gitlab` (đã xoá `shop-gitlab-token`); **MR !2 "Add CI pipeline" trên shop-demo chờ merge**
  (trước khi merge, CI của SHOP không chạy). Đã chạy thử bằng job tạm: test pass, build + push `shop-app:0e70c31`,
  status `jenkins-ci` xanh trên MR !2; job promote chỉ mới được Jenkins validate, chưa chạy.
- Đã xoá `infra/ci-tools/`, image `jarvis-ci-tools:1`, `infra/shop/jenkins/`; `infra/shop/setup-gitlab.sh` không còn
  tạo credential Jenkins, webhook, build đầu tiên.
- Dự án thử SHOPX (cùng repo shop-demo) đã gỡ hết: MR !1 đóng, job/credential `shopx-*`, sandbox, dòng DB.
- Đã xoá luôn `infra/shop/` (code mẫu, base GitOps, ApplicationSet, `setup-gitlab.sh`): không giữ dữ liệu dựng sẵn.
  Việc làm tay cho mỗi dự án (repo GitLab + token, secret + ApplicationSet ArgoCD) nằm ở `infra/deploy/README.md`.
- **Dọn hết dữ liệu dựng sẵn** (2026-12-25): dự án SHOP (dòng DB + checkpoint, sandbox + ổ, job `shop-*`, credential
  `shop-gitlab`, API token Jenkins `shop-gitlab-webhook`, ApplicationSet `shop` + app + namespace `shop-*`, secret
  `repo-shop-deploy`); image `shop-app` và `pay-refunds` trong registry (registry rỗng); trong `backend/data/`: các bản
  `platform.db.bak-*`, `backup-2026-12-21-before-rename/`, `src-before-code-review.tgz`, `archive/` (Pay-Core + SQLite),
  `playwright-out/`, `screenshots/`; 4 video demo trong `docs/`. Còn lại: `backend/data/preview.key`.
- Giới hạn: repo bật "pipelines must succeed" thì MR "Add CI pipeline" của dự án **mới** không có status (job test chỉ
  chạy khi `main` đã có Jenkinsfile), maintainer phải merge tay bỏ qua điều kiện hoặc tắt nó một lần.

### 2026-12-25: agent chỉ chạy trong sandbox, bỏ agent kịch bản

- Server chỉ còn một loại: sandbox Kata của một thành viên. Đã xoá chế độ `local` (thư mục trên máy platform),
  `ssh`, `docker` và 4 "Project Environments" giả (10.24.10.x); môi trường thật chỉ qua Jenkins + ArgoCD.
  Form tạo dự án không còn chọn workspace; thêm thành viên cũng tạo sandbox. Dòng server cũ vẫn hiện ở mục
  "Retired servers" nhưng không chạy lệnh nào.
- Token GitLab không còn đưa vào biến môi trường lệnh của agent: sandbox đã có credential từ lúc provision.
- Bỏ agent kịch bản (khi thiếu `LLM_API_KEY`): giờ agent chỉ trả lời là chưa cấu hình model.
- Test dùng `fake_sandboxes` (tests/test_api.py): workspace là thư mục tạm, lệnh chạy bằng bash.
- Form tạo dự án, bước **Agents**: dưới mỗi agent hiện các MCP nó sẽ cầm (theo công cụ chọn ở bước Tools; read-only /
  số tool được dùng). Chọn Jira Cloud thì agent chưa có Jira MCP: form cảnh báo, chưa sửa.
- Mermaid/draw.io có `infra/spec-mcp/docker-compose.yml` (trước đây là 3 lệnh `docker run`; trên máy cũ 3 container
  vẫn là bản `docker run`, cùng tên, nên `docker rm -f` chúng trước khi `compose up`).
  Sau đó (cùng ngày) tách thành `infra/mermaid/` (container `mermaid-mcp`) và `infra/drawio/` (`drawio-mcp`,
  `drawio-web`); cổng giữ nguyên :1122, :3001, :8095.

### 2026-12-25: bỏ hẳn git local (Platform git)

- Repo chỉ còn ở GitLab (`git_mode` gitlab) hoặc không có (`none`, dự án PV). Đã xoá: `LocalGit`, `app/git_http.py`
  (:8100), Platform CI (`ci_command`), nút Merge trong platform, repo trên đĩa `data/remotes`, pipeline Pay-Core
  (`infra/deploy/{git-server,gitops,argocd,jenkins}`, `pay-gitops`), `infra/gitlab-jenkins/`.
- DB mới **không tự tạo dự án nào**: màn đầu có nút "+ New project" (sau đó thay bằng màn `EmptyPlatform`, xem trên). Dữ liệu demo Pay-Core chỉ còn trong
  `backend/tests/demo_seed.py` cho test.
- Script chung của Jenkins chuyển sang `infra/ci-tools/` (sau đó, cũng 2026-12-25, bị thay bằng pipeline sinh tự động
  và xoá).
- Dự án Pay-Core trong DB cũ (`git_mode = local`) vẫn còn nhưng phần Code báo "no longer supported"; cũng còn
  đang chạy trên máy: container `pay-gitops`, ApplicationSet `refunds` (app `refunds-*`), job Jenkins `pay-core-*`,
  4 sandbox `ws-srv-u-*` trong `kata-poc`. (Đã gỡ hết cùng ngày, xem mục trên.)

### 2026-12-22: vòng agent chuyển sang LangGraph + deepagents

- `backend/app/services/agent_graph.py` (mới): mỗi lượt là một graph `create_agent` của LangChain trên LangGraph,
  model qua `ChatOpenAI` trỏ vào OpenRouter. Thay vòng `httpx` tự viết trong `agent_runner.py`; prompt, danh sách
  tool và mọi luật trong `_execute_tool` giữ nguyên. Tool chạy lần lượt (khoá), đúng thứ tự như trước.
- **Mỗi role nhớ hội thoại của mình trong từng thread**: checkpoint (nay ở Postgres, trước 2026-12-25 là SQLite), khoá
  `<project>:<thread>:<ROLE>`, chỉ giữ checkpoint mới nhất (`durability="exit"` + xoá bản cũ). Lượt đầu lấy 10 tin cuối
  của thread như cũ; lượt sau chỉ thêm tin chưa thấy (`seen_ids` trong state), không lặp lại câu trả lời của chính nó.
- Middleware: `SummarizationMiddleware` của deepagents (nén khi > 60k token, giữ 20 tin), `PatchToolCallsMiddleware`
  của deepagents, `TurnLimits` (24 lần gọi model, cảnh báo trước 4, lần cuối không có tool) và ảnh chụp màn hình chỉ
  gửi model một lần, không lưu vào checkpoint.
- Không dùng hệ file ảo hay subagent của deepagents: agent vẫn chỉ có `bash`; `handoff`/`delegate` vẫn là của platform
  vì mỗi role có thread, server và trạng thái Jira riêng. Duyệt (merge, release, handoff sang DEVOPS) vẫn ở platform.
- Chế độ không có `LLM_API_KEY` (agent kịch bản) không đổi. Thư viện ghim cùng phiên bản `jarvis-backend`.
- Test: `tests/test_agent_graph.py` (model giả theo kịch bản). Chạy thật với OpenRouter: DEV chạy `git log` trong
  sandbox, lượt sau trả lời từ kết quả tool đã lưu.
- Muốn một role quên một thread: `agent_graph.forget_thread("<project>:<thread>:<ROLE>")`. Chưa nối Langfuse.

### 2026-12-22: thêm/bớt môi trường không cần sửa code

- Môi trường nằm trong bảng `environments` (DB), sửa ở **Deployments → Environments** (TECH_LEAD, DEVOPS hoặc
  maintainer). Mỗi môi trường: nhận bản từ CI sau mỗi merge **hoặc** release từ môi trường khác; có thể là nơi QA;
  có thể **protected** (vai trò được chỉ định bấm *Approve release of &lt;version&gt;*, dùng một lần, hết hạn sau 2 h).
- Thêm môi trường → platform ghi `overlays/<tên>` vào repo GitOps → **ApplicationSet** `refunds` của ArgoCD tự tạo app
  (~20 s). Xoá → ArgoCD gỡ app + pod (~1 phút; namespace rỗng còn lại). Đã chạy thử thật với `uat` rồi xoá đi.
- Agent DEVOPS có tool `deploy_status` và `release(environment)`; không còn gọi `triggerBuild` của Jenkins. Production
  không còn dựa vào chữ "prod" trong tin nhắn mà cần nút Approve.
- Jenkins: `pay-core-ci` thêm `DEPLOY_ENVS`; `pay-core-promote` đổi sang `FROM/TO/TAG` (từ chối nếu FROM không còn
  chạy đúng TAG). Ba file app ArgoCD cũ thay bằng `infra/deploy/argocd/appset.yaml`.
- Chưa làm: rollback về bản cũ (job đã nhận `TAG`, chỉ cần thêm luật), thanh "4 Project Envs" ở sidebar vẫn là danh
  sách server SSH cũ, không liên quan môi trường deploy.

### 2026-12-21

1. **Tech Lead duyệt spec**: MR đụng `docs/spec/` cần TECH_LEAD duyệt đúng commit đầu MR rồi maintainer mới merge
   được; push mới thì phải duyệt lại. Bộ spec gốc được chuyển khỏi main sang MR !9.
2. **Kata PoC** trên `kata-poc`: Kata 4.5.0 (`kata-qemu-runtime-rs`) + agent-sandbox v1.0.15. Đo được: kernel riêng
   6.18.62, cold start ~3.5 s, thêm ~300 MB RAM mỗi VM.
3. **Git server HTTP** (`app/git_http.py`): `git http-backend`, mỗi thành viên một token (DB chỉ lưu SHA-256);
   push lên `main` vẫn bị hook chặn.
4. **Server chế độ `sandbox`**: 4 server cá nhân chạy trong VM Kata (`ws-srv-u-*`, ns `jarvis-ws`), clone vào
   `/workspace/pay-core`. Image `jarvis-ws:0.3` có Python, Node 20, npm, git, pytest. Xoá server chỉ tạm dừng VM, giữ ổ.
5. **Preview** (`app/preview.py`): Servers → thẻ sandbox → **Preview** → chọn cổng. Mỗi preview một origin riêng
   `http://<cổng>--<sandbox>.localhost:8102`; HTTP + WebSocket (hot reload Vite chạy được); ai trong project cũng mở
   được (vé HMAC 60 s → cookie 8 h); cổng 8888 bị chặn. Dev server phải nghe `0.0.0.0`.
6. **Sửa lỗi** lệnh chạy nền (`npm run dev &`) làm tool bash của agent treo 45 s → giờ trả về ngay.
7. **Đổi tên project** sang Pay-Core ở mọi nơi (source, DB, repo, job Jenkins, ArgoCD, sandbox, Penpot) và đưa
   code lên GitHub `jarvis_eap`.

Test backend: **38 passed** (`cd backend && .venv/bin/python -m pytest -q tests`).

## 5. Bẫy đã biết

- **Image sandbox `jarvis-ws:0.3`** là máy làm việc của agent (runtime `:8888` + git, Node 20, pytest, user uid
  1000), build **trong node `kata-poc`**, không qua registry. Đổi công cụ: build **tag mới** rồi đặt
  `SANDBOX_IMAGE` trong `backend/.env`; sandbox **đã có giữ image cũ** (nằm trong template của từng `Sandbox`), phải
  patch từng cái. Chi tiết: `infra/sandbox/README.md`, mục "The workspace image". `0.1`/`0.2` còn trong node, không dùng.
- GitLab (8929, 2224, 5050) và Jenkins (8080, 50000) nghe trên **mọi interface**, không chỉ loopback. GitLab cần
  vì ArgoCD/sandbox gọi qua `192.168.77.1` / `192.168.67.1`; Jenkins thì không. Máy ra mạng chung thì chặn bằng
  firewall hoặc bind vào các địa chỉ đó.
- Sandbox chạy runc từ 2026-12-28: **dùng chung kernel của máy này** (node minikube là một container). Pod đã siết
  (uid 1000, không capability, không leo quyền, seccomp, không token API). Đưa lên server dùng chung thì cần lại một
  lớp VM (Kata hoặc gVisor). Sandbox cũ tạo trên Kata tự chuyển sang runc khi platform bật nó lần sau.
- Mạng `pay-mvp` gắn vào node `kata-poc` phải có `--ip 192.168.77.3`: không ghi thì Docker có thể cấp
  `192.168.77.2` (IP của node `pay-mvp` khi nó đang tắt), lần sau `pay-mvp` không lên được (gặp 2026-12-28).
- inotify của host phải ≥ 1024 instances (đã đặt vĩnh viễn ở `/etc/sysctl.d/99-inotify.conf`), nếu không kube-proxy chết.
- **Backend ở ngoài cluster mà vẫn gọi được sandbox** chỉ vì cùng một máy: node `kata-poc` là một container Docker
  (`192.168.67.2`), máy host có `192.168.67.1` trên cùng bridge đó nên gọi thẳng IP node. Backend đi qua 2 cửa:
  `kubectl --context kata-poc` (API `https://192.168.67.2:8443`, kubeconfig của user chạy backend) để tạo/dừng/đánh
  thức sandbox, và sandbox-router (NodePort `30880`, token `Bearer` + header `X-Sandbox-ID`) để chạy lệnh; router
  chuyển vào pod ở `:8888`. Pod sandbox không lộ ra ngoài. Chiều ngược lại sandbox gọi host qua `192.168.67.1`
  (`sandbox_host_address`). Backend ở **máy khác** hoặc cluster thật: IP này không tới được nữa, cần mở router qua
  LoadBalancer/Ingress (+ TLS, đặt `SANDBOX_ROUTER_URL`), kubeconfig của một ServiceAccount chỉ có quyền
  `sandboxes`/`pods` trong `jarvis-ws`, `sandbox_host_address` là địa chỉ pod tới được; hoặc đưa backend vào cluster.
- Router: không nhận HEAD/OPTIONS, giải nén gzip mà vẫn để header `Content-Encoding`, bỏ header `Authorization` của
  app. Preview proxy đã xử lý hai cái đầu; cái thứ ba là giới hạn (cookie thì vẫn qua).
- Node kata-poc có 4 GB: một dự án Dev có ~7 sandbox, đừng bật hết cùng lúc. Chưa có tự tạm dừng sandbox khi
  rảnh, chưa có chặn egress.
- Backend chạy `--reload`: sửa `backend/app/db.py` là nó khởi động lại và chạy `init_db` ngay trên DB thật. Sửa
  file backend **khi agent đang chạy**: uvicorn đóng cổng 8000 ngay nhưng đợi lượt agent xong mới lên lại (có thể
  ~10 phút), trong lúc đó UI không gọi được API. Jira MCP đã tách ra :8011 nên agent không còn mất Jira vì chuyện này.
- GitLab 17.5.2: `GET /merge_requests/<iid>/diffs` có `per_page` trả 500 (lỗi của GitLab); platform tự chuyển sang
  `/changes`.
- Trang Deployments coi môi trường là "up" khi health path của form trả 200 + JSON (có `status` thì phải là `ok`).
- Postgres phải chạy trước backend và trước khi chạy test (`docker ps | grep jarvis-postgres`).
- `*.localhost` chỉ mở được trên chính máy này.
- Agent-sandbox: với sandbox được *claim* thì xoá SandboxClaim, không xoá Sandbox (ở MVP không dùng claim).
- CD Docker: backend phải chạy trên **cùng Docker** với Jenkins (image build ở đó, không push). Backend tắt thì không
  ai rollout (container cũ vẫn chạy, Docker tự restart). Chỉ một process backend làm việc này, không dùng khi backend
  chạy trong cluster.
- Dải cổng chỉ tránh cổng trùng **trong cùng dự án**: hai dự án cùng `30100-30199` (ArgoCD hay Docker) sẽ đụng cổng;
  Docker báo "port is already allocated" trên thẻ môi trường. Mỗi dự án một dải riêng.
- Platform build chạy trên **máy của backend**: test của dự án chạy trong container với mạng Docker mặc định (ra
  internet được, không vào `--network host`), user là user chạy backend. Backend tắt giữa chừng thì build thành failed,
  merge trong lúc backend tắt được watcher bắt lại khi lên.
- CD Docker không dọn image cũ: mỗi build để lại một `<key>-app:<sha>` trên máy (ổ đang ~95%). Dọn tay:
  `docker image ls <key>-app`.

## 6. Bản đồ code

| Ở đâu | Là gì |
|---|---|
| `backend/app/services/agent_runner.py` | prompt, danh sách tool, `_execute_tool`, handoff/delegate, điều phối |
| `backend/app/services/agent_graph.py` | vòng agent LangGraph: checkpoint theo role/thread, middleware, giới hạn lượt |
| `backend/app/services/executor.py` | chạy lệnh / đọc ghi file trong sandbox của agent, guard read-only |
| `backend/app/services/sandbox.py` | tạo/tạm dừng sandbox, chạy lệnh qua router, cấp token git, provision |
| `backend/app/preview.py` | process phụ: preview proxy (:8102) |
| `backend/app/services/preview.py` | vé/cookie preview, dò cổng |
| `backend/app/services/code_host.py` | GitLab: MR, trạng thái, `propose_files` (đề xuất file qua MR) |
| `backend/app/services/spec_tools.py` | Mermaid/draw.io lưu vào repo |
| `backend/app/services/orchestrator.py` | Orchestrator của ticket: chạy nền, ngủ chờ sự kiện, đánh thức |
| `backend/app/services/deploy.py` | gọi Jenkins (CI, release), trạng thái môi trường, luật release |
| `backend/app/services/pipeline.py` | sinh Jenkinsfile + `base/` GitOps, tạo job/credential Jenkins |
| `backend/app/services/setup_run.py`, `mr_ci.py` | các bước sau Create (Retry); tự chạy job test MR / CI không cần webhook |
| `backend/app/services/argocd.py` | đăng ký repo GitOps + tạo ApplicationSet qua API ArgoCD |
| `backend/app/jira_mcp_server.py` | Jira MCP giả lập, process riêng :8011 (router `app/api/mock_jira_mcp.py`) |
| `backend/app/services/repo_setup.py`, `starter.py` | tạo group + repo + token Developer trên GitLab, app mẫu |
| `backend/app/services/environments.py` | bảng môi trường, ghi overlay GitOps, duyệt release |
| `backend/app/services/docker_cd.py` | CD Docker: cho container trên máy khớp overlay GitOps (thay ArgoCD) |
| `backend/app/services/builder.py` | CI "Platform build": test MR, build + deploy sau merge, release (thay Jenkins) |
| `backend/app/db.py` | schema, pool Postgres, `get_conn()` |
| `infra/postgres/` | compose của Postgres; `backend/scripts/sqlite_to_postgres.py` chép DB SQLite cũ sang |
| `frontend/src/components/` | các màn hình (ServersView, CodeView, SpecView, WorkspaceView…) |
| `infra/sandbox/` | agent-sandbox, router, namespace, image workspace — **README có toàn bộ bước cài** |
| `infra/deploy/` | dựng cluster deploy + registry + ArgoCD (chung, không gắn dự án nào) |
| `infra/penpot/`, `infra/mermaid/`, `infra/drawio/` | Penpot + bridge, Mermaid MCP, draw.io MCP + viewer |
| `infra/README.md`, `infra/postgres/README.md` | tổng quan infra: từng thư mục, thứ tự dựng máy mới, các `.env`, dữ liệu nào backup có/không; Postgres: DB giữ gì, dump/restore |
| `infra/jenkins/`, `infra/gitlab/` | Jenkins (image + plugin MCP Server) và GitLab CE 17.5.2, dùng chung cho mọi dự án |

Bí mật chỉ nằm trong các file `.env` (không có trong git): `backend/.env` (khoá LLM, token router
`SANDBOX_ROUTER_TOKEN`), `infra/sandbox/.env` (cùng token, để tạo Secret của router), `infra/penpot/.env`, `infra/deploy/.env` (token ArgoCD của account `jarvis`), `infra/postgres/.env` (mật khẩu DB; `DATABASE_URL` trong
`backend/.env` chứa nó). Token GitLab/Jenkins của dự án nằm trong DB, dạng chữ thường.

## 7. Sao lưu

- Code: GitHub `jarvis_eap`, nhánh đang làm `project-templates`.
- **Dữ liệu**: bản mã hoá gpg AES-256 ở nhánh **`backup-data`** của `jarvis_eap`; chỉ giữ bản mới nhất. Hai file:
  - `jarvis-mvp-data-*.tar.gz.gpg`: `data/platform.pgdump` (`pg_dump` của Postgres, cả checkpoint agent) + phần còn
    lại của `backend/data/` (ảnh agent chụp, `preview.key`);
  - `jarvis-mvp-extras-*.tar.gz.gpg`: mọi file `.env` của repo.
  - GitLab, Jenkins, ArgoCD, Penpot và plugin **không** sao lưu: dựng lại trên máy mới.
  - Chạy lại (nên chạy sau mỗi buổi làm): `infra/backup/backup-data.sh`.
  - Mật khẩu: `~/.config/jarvis-mvp/backup-passphrase` (mode 600). **Phải chép sang trình quản lý mật khẩu**, nếu
    không thì mất máy là mất luôn chìa để mở backup.
  - Khi clone code, dùng `git clone --single-branch -b <nhánh> …` để không tải nhánh backup.

### Secret tự sinh: lệnh sinh (lần đầu) và đổi (khi đã chạy)

Các secret dưới đây là chuỗi ngẫu nhiên tự đặt, không lấy từ dịch vụ nào. Lệnh nào cũng chỉ ghi vào file, không in
giá trị ra màn hình; chạy ở thư mục gốc repo. Secret phải **lấy từ công cụ** (khoá LLM, token ArgoCD, token Jenkins
`jarvis-agent`, setup token GitLab, MCP key của bot Penpot) xem `infra/README.md` và README của từng công cụ.
draw.io MCP không còn token (bỏ 2026-12-25).

| Secret | Ở đâu | Phải khớp với |
|---|---|---|
| `POSTGRES_PASSWORD` | `infra/postgres/.env` | mật khẩu trong `DATABASE_URL` của `backend/.env` |
| `SANDBOX_ROUTER_TOKEN` | `infra/sandbox/.env` | `backend/.env` + Secret `sandbox-router-auth` trong cluster `kata-poc` |
| `PENPOT_SECRET_KEY` | `infra/penpot/.env` | chỉ Penpot |
| `PENPOT_BOT_PASSWORD` | `infra/penpot/.env` | mật khẩu tài khoản bot trong Penpot |
| mật khẩu backup | `~/.config/jarvis-mvp/backup-passphrase` | trình quản lý mật khẩu (để mở backup) |
| `preview.key` | `backend/data/preview.key` | backend tự sinh lần chạy đầu, không cần làm gì |

**Postgres.** Lần đầu (volume chưa có):

```bash
(cd infra/postgres && umask 077 && echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > .env)
set -a; . infra/postgres/.env; set +a
umask 077; echo "DATABASE_URL=postgresql://jarvis:$POSTGRES_PASSWORD@127.0.0.1:5433/jarvis" >> backend/.env   # nếu chưa có dòng này
```

Đổi khi DB đã có dữ liệu: biến môi trường chỉ có tác dụng lúc tạo volume, phải đổi trong Postgres:

```bash
(cd infra/postgres && umask 077 && echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > .env)
set -a; . infra/postgres/.env; set +a
docker exec jarvis-postgres psql -U jarvis -d jarvis -qc "ALTER USER jarvis PASSWORD '$POSTGRES_PASSWORD'"
sed -i "s|^DATABASE_URL=.*|DATABASE_URL=postgresql://jarvis:$POSTGRES_PASSWORD@127.0.0.1:5433/jarvis|" backend/.env
# rồi khởi động lại backend (:8000) và Jira MCP (:8011)
```

**Router sandbox.** Lần đầu và khi đổi (giống nhau):

```bash
(cd infra/sandbox && umask 077 && echo "SANDBOX_ROUTER_TOKEN=$(openssl rand -hex 32)" > .env)
set -a; . infra/sandbox/.env; set +a
kubectl --context kata-poc -n agent-sandbox-system create secret generic sandbox-router-auth \
  --from-literal=auth-token="$SANDBOX_ROUTER_TOKEN" --dry-run=client -o yaml | kubectl --context kata-poc apply -f -
kubectl --context kata-poc -n agent-sandbox-system rollout restart deployment/sandbox-router-deployment
sed -i "s|^SANDBOX_ROUTER_TOKEN=.*|SANDBOX_ROUTER_TOKEN=$SANDBOX_ROUTER_TOKEN|" backend/.env   # lần đầu: thêm dòng
# rồi khởi động lại backend
```

**Penpot.** Chỉ sinh **trước** lần đầu `docker compose -p penpot up`:

```bash
cd infra/penpot && umask 077
echo "PENPOT_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(64))')" >> .env
echo "PENPOT_BOT_PASSWORD=$(openssl rand -hex 16)" >> .env    # rồi đăng ký bot ở http://localhost:9001 bằng mật khẩu này
```

Đổi `PENPOT_SECRET_KEY` khi Penpot đã có dữ liệu thì mọi người bị đăng xuất và MCP key của bot nhiều khả năng mất
hiệu lực (phải tạo lại và cập nhật ở My Agent & MCPs): tránh đổi. Đổi mật khẩu bot: đổi trong Penpot (đăng nhập
bằng bot → Your account → Password) rồi sửa `.env` cho bridge.

**Mật khẩu backup.** `infra/backup/backup-data.sh` tự sinh nếu chưa có
(`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` vào `~/.config/jarvis-mvp/backup-passphrase`, mode
600). Đổi mật khẩu thì các bản backup cũ chỉ mở được bằng mật khẩu cũ; vì nhánh `backup-data` chỉ giữ bản mới nhất,
chạy lại script ngay sau khi đổi.

### Dựng lại trên máy khác (khung trống)

Chỉ dựng khung: code + các file `.env`. Không mang dữ liệu dự án cũ; lần chạy đầu backend tự tạo DB mới, không có dự án
nào; có hai template Dev/PV để tạo dự án bằng form. Cần sẵn: docker, minikube, kubectl, git, gpg,
python 3.14, node 22.

```bash
# 0. mật khẩu backup (để lấy các file .env): chép từ trình quản lý mật khẩu
mkdir -p ~/.config/jarvis-mvp && chmod 700 ~/.config/jarvis-mvp
(umask 077; cat > ~/.config/jarvis-mvp/backup-passphrase)      # dán mật khẩu, Enter, Ctrl-D

# 1. code
mkdir -p ~/workspace/jarvis-all && cd ~/workspace/jarvis-all
git clone --single-branch -b project-templates git@github.com:ngocnamk3er/jarvis_eap.git jarvis-platform-mvp
git clone -b jenkins-buildx git@github.com:ngocnamk3er/jarvis.git ~/workspace/jarvis   # compose GitLab + Jenkins
M=~/workspace/jarvis-all/jarvis-platform-mvp

# 2. các file .env (khoá LLM, token router sandbox, key Penpot/draw.io): chỉ lấy file extras của backup
git clone --single-branch -b backup-data git@github.com:ngocnamk3er/jarvis_eap.git ~/jarvis-backup
gpg --batch --pinentry-mode loopback --passphrase-file ~/.config/jarvis-mvp/backup-passphrase \
    -d ~/jarvis-backup/jarvis-mvp-extras-*.tar.gz.gpg | tar -C ~/jarvis-backup -xzf -
cp -a ~/jarvis-backup/extras/env/. "$M/"
#    (không có mật khẩu: tạo backend/.env từ backend/.env.example và điền khoá LLM)

# 3. backend + frontend
cd "$M/backend" && python3.14 -m venv .venv && .venv/bin/pip install -r requirements.txt
cd "$M/frontend" && npm ci

# 4. tự dựng những gì cần: Jenkins (infra/jenkins/README.md: user jarvis-agent + token), GitLab
#    (infra/gitlab/README.md), cluster pay-mvp + registry + ArgoCD (infra/deploy/README.md, "Re-creating from
#    scratch"), Penpot (infra/penpot/README.md)
#    Mermaid MCP; draw.io MCP + draw.io viewer (không cần token)
cd "$M/infra/mermaid" && docker compose up -d      # :1122 Mermaid
cd "$M/infra/drawio" && docker compose up -d       # :3001 draw.io MCP, :8095 viewer
#    Postgres: infra/postgres/.env đã có từ bước 2 (backend/.env có DATABASE_URL khớp); không có thì tạo như README.md
cd "$M/infra/postgres" && docker compose up -d     # 127.0.0.1:5433; backend tự tạo bảng khi chạy

# 5. chạy: mục 3 ở trên (backend, frontend, ...); dự án mới tạo bằng "+ New project" (mục 3, "Tạo dự án mới")
#    (cần: setup token Owner/Maintainer GitLab nếu để platform tạo repo; token ArgoCD ở infra/deploy/.env — tạo lại
#     account jarvis theo infra/deploy/README.md nếu dựng ArgoCD mới; không có thì làm tay theo README đó)
```

Nhánh `backup-data` giữ bản backup mới nhất: `data/platform.pgdump` (`pg_restore` vào DB rỗng) nếu cần lấy lại dữ liệu.

## 8. Dọn dẹp

Đã làm 2026-12-25 (mục 4, "Dọn hết dữ liệu dựng sẵn"). Còn group `shop` (repo `shop-demo`, `shop-deploy`) trên
GitLab local: xoá cần token admin. Gỡ dự án TODO (nếu không giữ): group `todo` trên GitLab, job + credential
`todo-*` trong Jenkins, ApplicationSet `todo` (+ secret repo) và namespace `todo-*` trên `pay-mvp`, 2 sandbox
`ws-srv-836b8e520b`/`ws-srv-ea64fdfbac` (+ PVC) trên `kata-poc`, image `todo-app` trong registry, dòng DB + checkpoint.
