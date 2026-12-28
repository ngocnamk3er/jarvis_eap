# Workspace sandboxes (agent-sandbox)

A server row with `exec_mode = "sandbox"` is not a machine we connect to: it is a
[agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox) `Sandbox` in our own cluster: one pod per agent,
run by the cluster's **default runtime (runc)**. The backend creates it on first use, and the agent's `bash` tool
runs inside it.

Until 2026-12-28 each sandbox was a **Kata Containers microVM**. Kata is no longer used: runc needs no KVM, no
`/dev/shm` fix after each restart and no ~300 MB per VM. The price: a sandbox shares the kernel of the node, and the
node (`minikube` with the docker driver) is a container on this machine, so it is this machine's kernel. The pod is
locked down for that (`backend/app/services/sandbox.py`): uid 1000, `runAsNonRoot`, all capabilities dropped, no
privilege escalation, seccomp `RuntimeDefault`, no Kubernetes API token. A sandbox made on Kata is moved off it the
next time the platform starts it (its volume stays). For a shared server, put a VM boundary back (Kata or gVisor).

```
backend ──kubectl──▶ Sandbox ws-<server id>  (ns jarvis-ws, default runtime, locked-down pod)
   │                     ▲  PVC "workspace" 5Gi at /workspace, HOME=/workspace/.home
   └──HTTP + token──▶ sandbox-router (NodePort 30880) ──▶ POST :8888/execute
sandbox ──git over HTTP, the project's token──▶ GitLab (localhost becomes 192.168.67.1, sandbox_host_address)
```

- One sandbox per **personal** server row, named `ws-<server id>` (`srv_u_nam` → `ws-srv-u-nam`).
  A sandbox server needs an owner; commits carry that member's name/email.
- Commands are sent as `timeout -k 5 N bash -c '<script>'` (the runtime runs argv, no shell).
- First use provisions: credential helper with the project's GitLab token, `user.name`/`user.email`, clone (or
  fetch) of the GitLab repository into `work_dir`. A project without a repository (product verification) gets no
  clone. Creating a project from a template sets up its sandboxes at once, three at a time.
- `main` is protected in GitLab (Developers cannot push or merge): merges stay human-only.
- The agent's prompt says each turn whether the workspace holds the clone (origin, branch), checked then.
- Deleting the server row **suspends** the pod and keeps the Sandbox and its volume. Removing them is a
  manual `kubectl -n jarvis-ws delete sandbox ws-…` once the member's files are no longer wanted.

## The workspace image (`jarvis-ws`)

Every sandbox pod runs one image, `jarvis-ws:<version>` (setting `sandbox_image`, default `jarvis-ws:0.3`). It is
the agents' machine, not the product's: the apps a project deploys are built from the project's own Dockerfile by its
CI. It has nothing to do with the image registry either.

What is in it ([Dockerfile.workspace](Dockerfile.workspace)):

| Part | What for |
|---|---|
| Base `python-runtime-sandbox` (agent-sandbox), pinned by digest | The runtime API on `:8888` the router sends commands to (`POST /execute`, files); Python 3. Pinned so a rebuild cannot change it. |
| git, curl, make, jq, file, zip/unzip, less, procps, openssh-client, iproute2 | What a developer agent's shell needs (`git push`, `curl` an environment, `ss -ltn` for a preview port). |
| Node 20 + npm | Front-end work (`npm install`, `npm run dev` for a preview). |
| pytest | Running a project's tests (pip constrained to the runtime's own packages, so they stay as they are). |
| User `jarvis`, uid/gid 1000, HOME `/workspace/.home` | The pod runs as uid 1000 (`runAsNonRoot`); git, ssh and pip need a name for it. HOME is on the volume, so a git config or a pip `--user` install survives a restart. |

It is built **inside the `kata-poc` node** (install step 6), so pods find it there (`imagePullPolicy: IfNotPresent`)
and no registry is involved; `docker images` on this machine does not show it, `minikube -p kata-poc image ls` does.

To change it (a tool the agents miss):

```bash
cd infra/sandbox
# edit Dockerfile.workspace, then build a NEW tag (never rebuild an existing one: pods keep whatever they started with)
minikube -p kata-poc image build -t jarvis-ws:0.4 -f Dockerfile.workspace .
# backend/.env: SANDBOX_IMAGE=jarvis-ws:0.4, restart the backend
```

New sandboxes get the new image. **Existing ones keep theirs**: the image is in each `Sandbox`'s pod template, set when
it was created. To move one (its volume, so the clone and HOME, stays):

```bash
kubectl --context kata-poc -n jarvis-ws patch sandbox <ws-srv-…> --type json \
  -p '[{"op":"replace","path":"/spec/podTemplate/spec/containers/0/image","value":"jarvis-ws:0.4"}]'
# then suspend and resume it (Sandboxes page, or operatingMode Suspended → Running) so a new pod starts
kubectl --context kata-poc -n jarvis-ws get sandbox \
  -o jsonpath='{range .items[*]}{.metadata.name} {.spec.podTemplate.spec.containers[0].image}{"\n"}{end}'
```

On 2026-12-28 all six sandboxes run `jarvis-ws:0.3`. The node also holds `jarvis-ws:0.1` and `0.2`, earlier builds
nothing uses (`minikube -p kata-poc image rm jarvis-ws:0.1 jarvis-ws:0.2` frees their space).

## Preview: open a web server running in a sandbox

A front-end dev server, an API, Storybook or a test report started inside a sandbox opens in the browser at its
own origin: `http://<port>--<sandbox>.localhost:8102/`, e.g. `http://5173--srv-u-nam.localhost:8102/`. On the card
of a sandbox server, **Servers → Preview** lists the ports something listens on and opens one in a new tab.

```
browser ─▶ app.preview (127.0.0.1:8102) ──token + X-Sandbox-Pod-IP──▶ sandbox-router ─▶ <pod ip>:<port>
              session cookie per origin            (HTTP and WebSocket, so hot reload works)
```

- The app runs at `/`, as on localhost: no base path to configure. `*.localhost` resolves to 127.0.0.1 in
  Chrome and Firefox. A shared deployment would use a wildcard DNS name instead (`preview_domain`).
- The dev server must listen on `0.0.0.0`, not only localhost: `npm run dev -- --host 0.0.0.0`, `next dev -H 0.0.0.0`.
  It sees `Host: <pod ip>:<port>`, which Vite and Next accept without `allowedHosts`.
- To call the dev environment's API from the page, proxy it in the dev server (Vite `server.proxy`:
  `"/api": "http://192.168.77.2:30081"`): no CORS, and the browser does not need to reach the dev cluster.
- Who: any member of the server's project (a reviewer or tester looks at a developer's work). Jarvis issues a
  60-second HMAC ticket (`POST /api/servers/{id}/preview`); the proxy trades it for an HttpOnly cookie on that
  origin only (8 h). Key: `backend/data/preview.key` (mode 600, made on first use).
- Port 8888 (the runtime's command API) is never served. Non-GET requests and WebSockets from another origin are
  refused; the dev server sees its own origin.
- The router drops the request's `Authorization` header (it carries the router token), so an app that sends its own
  bearer token from the page will not receive it through a preview. Cookies work.
- All previews share the router's per-client limit of 64 WebSockets (the proxy is one client).
- Commands now write their output to temp files before returning it, so `npm run dev &` in an agent's bash call
  returns at once instead of holding the call open until the router's timeout.

## Install (the `kata-poc` minikube profile on this machine)

The profile keeps its old name. No sudo except the sysctl step.

```bash
# 0. host, once (sudo): kube-proxy dies with "too many open files" otherwise
sudo sysctl -w fs.inotify.max_user_instances=1024 fs.inotify.max_user_watches=524288
echo -e 'fs.inotify.max_user_instances=1024\nfs.inotify.max_user_watches=524288' | sudo tee /etc/sysctl.d/99-inotify.conf

# 1. cluster
minikube start -p kata-poc --driver=docker --container-runtime=containerd --memory=4096 --cpus=4 --keep-context

# 2. (no longer needed) Kata 4.5.0, still installed on this machine's cluster; kata-values.yaml is its chart values

# 3. agent-sandbox v1.0.15 (sandbox.yaml + extensions.yaml from the release)
kubectl --context kata-poc apply -f sandbox.yaml -f extensions.yaml

# 4. router (token in .env, never commit it), namespace + NetworkPolicy
[ -f .env ] || (umask 077; echo "SANDBOX_ROUTER_TOKEN=$(openssl rand -hex 32)" > .env)   # once
set -a && . ./.env && set +a
kubectl --context kata-poc -n agent-sandbox-system create secret generic sandbox-router-auth \
  --from-literal=auth-token="$SANDBOX_ROUTER_TOKEN"
kubectl --context kata-poc apply -f router.yaml -f workspaces.yaml

# 5. let sandboxes reach the dev/staging/production services on the pay-mvp cluster (TESTER/DEVOPS curl them).
#    The two minikube networks are isolated by docker; this gives the kata-poc node a second NIC (192.168.77.3,
#    given explicitly: without --ip it may take 192.168.77.2, the pay-mvp node's own address, while pay-mvp is
#    stopped). Undo with `docker network disconnect pay-mvp kata-poc`.
docker network connect --ip 192.168.77.3 pay-mvp kata-poc

# 6. workspace image (python-runtime-sandbox + git, make, pytest…), built inside the node
minikube -p kata-poc image build -t jarvis-ws:0.3 -f Dockerfile.workspace .
```

`.env` holds `SANDBOX_ROUTER_TOKEN=…` (mode 600) for the router's Secret; put the same line in `backend/.env`, where the
backend reads it.
Settings (`backend/app/config.py`, env prefix as for the others): `sandbox_kube_context`, `sandbox_namespace`,
`sandbox_router_url` (`http://192.168.67.2:30880`), `sandbox_image`,
`sandbox_cpu`/`sandbox_memory`/`sandbox_disk`, `sandbox_host_address` (`192.168.67.1`: this machine as the
sandboxes reach it, used for a code host at localhost).

## Run (after every reboot)

```bash
# minikube sees two addresses and refuses to start while the node is on the pay-mvp network: off, start, on again
docker network disconnect pay-mvp kata-poc 2>/dev/null || true
minikube start -p kata-poc --keep-context
docker network connect --ip 192.168.77.3 pay-mvp kata-poc
# preview proxy (its own port = its own origins)
cd backend && .venv/bin/uvicorn app.preview:app --host 127.0.0.1 --port 8102
```

Then **Code → Set up workspaces** (or any command on the server) creates/starts the sandboxes.

## Measured on this machine (2026-12-21, when sandboxes were Kata VMs)

| | Kata | runc |
|---|---|---|
| kernel seen inside | 6.18.62 (guest) | host 7.0.0 |
| CPU / memory seen | 2 vCPU / ~1.5 GB (the pod limits) | all 16 CPU / 30 GB of the host |
| cold start | ~3.5 s | ~1 s |
| extra memory per sandbox | ~300 MB (qemu + virtiofsd) | — |

## Known gaps

- No idle suspend yet: a sandbox runs until its server row is deleted or someone suspends it.
- No egress policy: sandboxes can reach anything the node can (incl. the pay-mvp services and NodePorts).
- Changing the image: build a new tag, set `sandbox_image`, then for each existing sandbox patch
  `/spec/podTemplate/spec/containers/0/image` and suspend + resume it (`operatingMode`); the volume is kept.
- Traffic to a sandbox goes through the router (pod IP / Service), as it had to with Kata.
- The node has 4 GB; without the VM overhead each sandbox uses what its processes use (limit 1.5 GB each).
