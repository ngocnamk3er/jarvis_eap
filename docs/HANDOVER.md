# Bàn giao — Jarvis Platform MVP

Cập nhật: **2026-12-22**. Đọc mục 1–3 là đủ để làm tiếp; các mục sau dùng khi cần tra cứu.

## 1. Tóm tắt

- **Là gì:** prototype nền tảng agent theo vai trò (PO, PM, BA, DEV, REVIEWER, TESTER, DEVOPS + Tech Lead là người).
  Backend FastAPI + SQLite (:8000), frontend Next.js (:3000). Agent chỉ có một tool `bash`; MCP chỉ dùng cho dịch vụ
  bên ngoài (Jira mock, Playwright, Penpot, Mermaid, draw.io, Jenkins). Merge luôn do người làm.
- **Project demo:** **Pay-Core** (`proj_pay_core`, Jira key `PAY`), một service refunds nhỏ, deploy qua
  Jenkins + ArgoCD lên cluster minikube `pay-mvp`. Môi trường là dữ liệu, thêm/bớt trên UI (hiện dev → staging →
  production, production được bảo vệ).
- **Workspace của từng người** (Nam, Linh, Huy, Minh) là **microVM Kata** trên cluster minikube `kata-poc`
  (agent-sandbox), clone code qua git server HTTP, xem web app trong VM bằng **Preview**.
- **Code:** `~/workspace/jarvis-all/jarvis-platform-mvp`, git, remote `origin` =
  `git@github.com:ngocnamk3er/jarvis_eap.git` (private). Không có trong git: mọi `.env`, `backend/data/`, video demo.
- Mở **http://localhost:3000** → chọn vai trò ở thanh trên cùng (không có đăng nhập).

## 2. Việc đang chờ quyết định

| # | Việc | Ai | Ghi chú |
|---|---|---|---|
| 1 | **MR !9 `spec-baseline`**: Tech Lead duyệt spec, rồi maintainer merge | Hai Dang (TECH_LEAD) → Quang Do | Phải merge **trước** !8. Bộ spec gốc do Claude viết từ code, chưa ai review. |
| 2 | **MR !8** (PAY-418, spec do BA agent viết) | như trên | Dựng trên !9; thử merge-tree: cả hai merge sạch. |
| 3 | **MR !10 `chore-rename-pay-core`**: đổi tiêu đề trang refunds sang "Pay Core" | Quang Do merge | 118 test pass. Merge xong Jenkins tự deploy dev; staging release qua DEVOPS; production cần TECH_LEAD/PO bấm **Approve** trước. |
| 4 | Agent làm quá phần được hỏi ("@ba hi" chạy cả chuỗi BA→PO→PM, sửa ticket) | anh | Đề xuất: chỉ làm đúng việc được hỏi; tự handoff chỉ DEV↔REVIEWER, TESTER→DEV. Chưa trả lời. |
| 5 | Đăng nhập Keycloak thay cho nút chuyển vai trò | anh | Chưa trả lời. |
| 6 | Deploy Jarvis lên server/cluster chung để người khác dùng | anh | Hiện chỉ chạy trên máy này; preview cần tên miền wildcard (`preview_domain`). |
| 7 | Cho TESTER mở Preview (kiểm thử nhánh trước khi merge) | anh | Cần cấp vé cho agent + thêm origin vào Playwright MCP. |

Đã quyết, không làm nữa: 4 server môi trường (DEV/TEST/STAGING/PRODUCTION) **để `local` trên máy**, không đưa vào
sandbox (2026-12-21). Các hướng đã bàn nếu làm sau: ops console dạng sandbox + RBAC theo namespace; pod app chạy
Kata bằng `runtimeClassName` trong Deployment. **Không** dùng `Sandbox` cho môi trường app: đã thử, controller không
thay pod khi đổi image nên ArgoCD báo Synced mà vẫn chạy bản cũ.

## 3. Khởi động lại sau khi tắt máy

Theo thứ tự. Các container docker (Jenkins, GitLab, Penpot, spec MCP/draw.io, `pay-registry`) tự chạy lại.

```bash
cd ~/workspace/jarvis-all/jarvis-platform-mvp

# 1. hai cluster
minikube start -p pay-mvp --keep-context
docker network disconnect pay-mvp kata-poc 2>/dev/null || true       # BẮT BUỘC trước khi start, xem dưới
minikube start -p kata-poc --keep-context
minikube -p kata-poc ssh -- sudo mount -o remount,size=3G /dev/shm   # BẮT BUỘC, mất sau mỗi lần restart node
docker inspect kata-poc --format '{{json .NetworkSettings.Networks}}' | grep -q pay-mvp \
  || docker network connect pay-mvp kata-poc                         # để sandbox gọi được dev/staging/prod

# 2. các process (mỗi lệnh một terminal, hoặc chạy nền)
(cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app)
(cd frontend && npm run dev)
(cd backend && .venv/bin/uvicorn app.preview:app --host 127.0.0.1 --port 8102)
(cd infra/penpot/bridge && set -a && . ../.env && set +a && node bridge.mjs)
# Playwright MCP cho TESTER: lệnh đầy đủ trong README.md, mục "Optional services"
```

Kiểm tra nhanh:

```bash
curl -s localhost:8000/api/health
kubectl --context kata-poc -n jarvis-ws get sandbox            # 4 cái READY True
kubectl --context pay-mvp -n argocd get applications           # Synced / Healthy
curl -s -X POST localhost:8000/api/servers/srv_u_nam/exec -H 'content-type: application/json' \
  -d '{"command":"uname -r; git log -1 --oneline"}'            # kernel 6.18.x = đang ở trong VM Kata
```

Start `kata-poc` khi node còn gắn mạng `pay-mvp` thì minikube thấy 2 IP, báo "container addresses should have 2
values" và ghi đè cấu hình control-plane sang `192.168.77.3` (chứng chỉ chỉ hợp lệ cho `192.168.67.2`): etcd,
controller-manager, scheduler lỗi, sandbox mới Pending mãi. Sửa (đã gặp 2026-12-25): trong node, sao lưu rồi
`sed -i 's/192\.168\.77\.3/192.168.67.2/g'` trên `/etc/kubernetes/manifests/{etcd,kube-apiserver}.yaml` và
`/etc/kubernetes/{controller-manager,scheduler}.conf`, rồi `crictl stop` container kube-scheduler để nó đọc lại.

Nếu sandbox không READY (thường do quên remount `/dev/shm` trước khi pod chạy): remount, rồi tạm dừng và chạy lại
nó. Ổ dữ liệu được giữ.

```bash
kubectl --context kata-poc -n jarvis-ws patch sandbox ws-srv-u-nam --type merge -p '{"spec":{"operatingMode":"Suspended"}}'
kubectl --context kata-poc -n jarvis-ws patch sandbox ws-srv-u-nam --type merge -p '{"spec":{"operatingMode":"Running"}}'
```

## 4. Đã làm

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

### 2026-12-25: bỏ hẳn git local (Platform git)

- Repo chỉ còn ở GitLab (`git_mode` gitlab) hoặc không có (`none`, dự án PV). Đã xoá: `LocalGit`, `app/git_http.py`
  (:8100), Platform CI (`ci_command`), nút Merge trong platform, repo trên đĩa `data/remotes`, pipeline Pay-Core
  (`infra/deploy/{git-server,gitops,argocd,jenkins}`, `pay-gitops`), `infra/gitlab-jenkins/`.
- DB mới **không tự tạo dự án nào**: màn đầu có nút "+ New project". Dữ liệu demo Pay-Core chỉ còn trong
  `backend/tests/demo_seed.py` cho test.
- Script chung của Jenkins chuyển sang `infra/ci-tools/` (`set-tag.sh`, `get-tag.sh`, image `jarvis-ci-tools:1`
  thay `pay-gitops-server:1`); job SHOP đã cập nhật và chạy lại được.
- Dự án Pay-Core trong DB cũ (`git_mode = local`) vẫn còn nhưng phần Code báo "no longer supported"; cũng còn
  đang chạy trên máy: container `pay-gitops`, ApplicationSet `refunds` (app `refunds-*`), job Jenkins `pay-core-*`,
  4 sandbox `ws-srv-u-*` trong `kata-poc`. Gỡ tay khi không cần.

### 2026-12-22: vòng agent chuyển sang LangGraph + deepagents (chưa commit)

- `backend/app/services/agent_graph.py` (mới): mỗi lượt là một graph `create_agent` của LangChain trên LangGraph,
  model qua `ChatOpenAI` trỏ vào OpenRouter. Thay vòng `httpx` tự viết trong `agent_runner.py`; prompt, danh sách
  tool và mọi luật trong `_execute_tool` giữ nguyên. Tool chạy lần lượt (khoá), đúng thứ tự như trước.
- **Mỗi role nhớ hội thoại của mình trong từng thread**: checkpoint SQLite `backend/data/checkpoints.sqlite`, khoá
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

- `/dev/shm` của node kata-poc chỉ 64 MB → qemu lỗi "kvm run failed Bad address". Phải remount sau mỗi lần restart.
- inotify của host phải ≥ 1024 instances (đã đặt vĩnh viễn ở `/etc/sysctl.d/99-inotify.conf`), nếu không kube-proxy chết.
- `kubectl port-forward` không vào được pod Kata; mọi lưu lượng đi qua sandbox-router (NodePort 30880, cần token).
- Router: không nhận HEAD/OPTIONS, giải nén gzip mà vẫn để header `Content-Encoding`, bỏ header `Authorization` của
  app. Preview proxy đã xử lý hai cái đầu; cái thứ ba là giới hạn (cookie thì vẫn qua).
- Node kata-poc có 4 GB; 4 VM đang dùng ~2.1 GB. Chưa có tự tạm dừng VM khi rảnh, chưa có chặn egress.
- Backend chạy `--reload`: sửa `backend/app/db.py` là nó khởi động lại và chạy migration ngay trên DB thật.
- `*.localhost` chỉ mở được trên chính máy này.
- Agent-sandbox: với sandbox được *claim* thì xoá SandboxClaim, không xoá Sandbox (ở MVP không dùng claim).

## 6. Bản đồ code

| Ở đâu | Là gì |
|---|---|
| `backend/app/services/agent_runner.py` | prompt, danh sách tool, `_execute_tool`, handoff/delegate, điều phối |
| `backend/app/services/agent_graph.py` | vòng agent LangGraph: checkpoint theo role/thread, middleware, giới hạn lượt |
| `backend/app/services/executor.py` | chạy lệnh / đọc ghi file trong sandbox của agent, guard read-only |
| `backend/app/services/sandbox.py` | tạo/tạm dừng sandbox, chạy lệnh qua router, cấp token git, provision |
| `backend/app/preview.py` | process phụ: preview proxy (:8102) |
| `backend/app/services/preview.py` | vé/cookie preview, dò cổng |
| `backend/app/services/code_host.py` | code host local (bare repo) / GitLab, MR, merge |
| `backend/app/services/spec_review.py`, `spec_tools.py` | Tech Lead gate; Mermaid/draw.io lưu vào repo |
| `backend/app/services/deploy.py` | gọi Jenkins (CI, release), trạng thái môi trường, luật release |
| `backend/app/services/environments.py` | bảng môi trường, ghi overlay GitOps, duyệt release |
| `backend/app/db.py` | schema, seed, migration |
| `frontend/src/components/` | các màn hình (ServersView, CodeView, SpecView, WorkspaceView…) |
| `infra/sandbox/` | Kata, router, namespace, image workspace — **README có toàn bộ bước cài** |
| `infra/deploy/` | dựng cluster deploy + registry + ArgoCD (chung, không gắn dự án nào) |
| `infra/ci-tools/` | `set-tag.sh` / `get-tag.sh` + image `jarvis-ci-tools:1` cho job Jenkins |
| `infra/shop/` | ví dụ đầy đủ: GitLab + Jenkins + ArgoCD cho dự án SHOP |
| `infra/penpot/`, `infra/spec-mcp/` | Penpot + bridge, Mermaid/draw.io |

Bí mật chỉ nằm trong các file `.env` (không có trong git): `backend/.env` (khoá LLM), `infra/sandbox/.env` (token
router), `infra/penpot/.env`, `infra/spec-mcp/.env`. Token Jenkins nằm trong DB.

## 7. Sao lưu

- `backend/data/backup-2026-12-21-before-rename/`: DB, 2 bare repo, 2 job Jenkins trước khi đổi tên.
- `backend/data/platform.db.bak-2026-12-21-before-sandbox*`, `…-before-spec`, các bản 2026-12-19: DB trước từng bước.
- Code: GitHub `jarvis_eap`, nhánh `main`.
- **Dữ liệu**: bản mã hoá gpg AES-256 ở nhánh **`backup-data`** của `jarvis_eap`; chỉ giữ bản mới nhất. Hai file:
  - `jarvis-mvp-data-*.tar.gz.gpg`: `backend/data/` (DB, repo Pay-Core, workspace, ảnh), trừ `.venv`/`node_modules`;
  - `jarvis-mvp-extras-*.tar.gz.gpg`: mọi file `.env` của repo.
  - GitLab, Jenkins, ArgoCD, Penpot và plugin **không** sao lưu: dựng lại trên máy mới.
  - Chạy lại (nên chạy sau mỗi buổi làm): `infra/backup/backup-data.sh`.
  - Mật khẩu: `~/.config/jarvis-mvp/backup-passphrase` (mode 600). **Phải chép sang trình quản lý mật khẩu**, nếu
    không thì mất máy là mất luôn chìa để mở backup.
  - Khi clone code, dùng `git clone --single-branch -b <nhánh> …` để không tải nhánh backup.

### Dựng lại trên máy khác (khung trống)

Chỉ dựng khung: code + các file `.env`. Không mang dữ liệu dự án cũ; lần chạy đầu backend tự tạo DB mới, có sẵn
dự án demo Pay-Core và hai template Dev/PV để tạo dự án bằng form. Cần sẵn: docker, minikube, kubectl, git, gpg,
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

# 4. tự dựng những gì cần: Jenkins (~/workspace/jarvis/jenkins, mạng docker citools), GitLab
#    (~/workspace/jarvis/gitlab), cluster pay-mvp + registry + ArgoCD (infra/deploy/README.md, "Re-creating from
#    scratch"), Penpot (infra/penpot/README.md)
#    Mermaid MCP + draw.io MCP + draw.io viewer: một lệnh (token draw.io nằm trong infra/spec-mcp/.env ở bước 2)
cd "$M/infra/spec-mcp" && docker compose up -d     # :1122 Mermaid, :3001 draw.io MCP, :8095 viewer

# 5. chạy: mục 3 ở trên (backend, frontend, ...); dự án mới tạo bằng "+ New project"
#    (giá trị mẫu cho SHOP: infra/shop/README.md; GitLab/Jenkins/ArgoCD cho nó: infra/shop/setup-gitlab.sh)
```

Nhánh `backup-data` vẫn giữ `backend/data` của máy cũ (2026-12-25) nếu sau này cần lấy lại một dự án cũ.

## 8. Dọn dẹp (tuỳ chọn, chưa làm)

- Nhánh thử `sandbox-smoke-2026-12-21` (một commit rỗng) trong repo app.
- App Vite demo trong sandbox của Nam: `~/preview-demo`, đang chạy ở cổng 5173 (mất khi VM khởi động lại).
- 4 video trong `docs/` vẫn mang tên project cũ trong hình; quay lại sau khi merge !10 nếu cần.
- Lịch sử commit/nhánh cũ của repo app và các bản sao lưu DB vẫn có tên cũ (chỉ trên máy, không lên GitHub).
