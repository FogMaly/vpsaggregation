# VPSAggregation 当前架构

本文档描述仓库在 2026-09-19 的实现、运行边界和下一阶段部署目标。产品概念使用“用户 / 路由 / 存储”；数据库与 API 中的 `consumer`、`provider`、`broker` 是已经落地的兼容名称。代码改造和隔离验收不等于生产部署；生产版本、凭据轮换和真实 NAS/S3 接入仍需维护窗口与运行证据。

## 2026-09 升级工作状态

R0 凭据事件处置工具、R1 PostgreSQL/浏览器门禁、R2 Provider 节点批量读取，以及 R3 持久任务表、租约、fencing 和独立 Worker 入口已在仓库中实现并通过隔离测试。R3 当前仍是 opt-in 基础设施：现有 11 项周期任务尚未全部迁移到 `background_jobs`，因此不能把独立 Worker 入口描述成完整任务接管。

本轮候选 schema head 为 `20260918_0049`；当前运行中的生产进程仍需通过发布清单核对后，才能确认已经部署该版本。`/health` 中的发布字段用于记录制品、提交、配置、Worker registry 和 Agent 协议范围，不承诺磁盘源码已经部署到生产。

## 实现状态与部署边界

| 阶段 | 当前状态 | 含义 |
| --- | --- | --- |
| P0 生产基线 | 已完成 | 生产鉴权、readiness、Alembic 和测试基线已落地 |
| P1 节点、私网、资源池 | 四节点 canary 已运行，继续扩容验收 | Agent、资源池、Headscale 管理适配、真实 direct/DERP/恢复证据已存在 |
| P2 存储连接器 | 代码完成、待真实多设备部署验收 | WebDAV/S3/HTTP 登记、加密凭据和探测已存在 |
| P3 可靠传输 | 代码完成、待真实多设备部署验收 | 大小感知计划、租约、多源 Range、fallback 和 checkpoint 已存在 |
| P4 控制台 | 代码完成、待真实多设备部署验收 | 新信息架构和关键操作页面已存在 |
| P5 部署与阶段验收 | 进行中 | 真实网络、存储、跨区域传输和运维门禁仍需验收 |
| 企业统一私网控制层 | 代码闭环、待真实基础设施验收 | 默认拒绝、身份绑定、链路/路由/Relay/服务/策略、Agent intent 和部署模板已落地 |

必须区分“仓库中有代码/模板”和“真实基础设施已经部署”：

- Headscale `v0.29.2` 和四节点 canary 已实际部署；正式 DNS、独立入口、六个自建 Relay、ACL/DNS/撤销传播和灾难恢复仍未完成。
- 没有据此宣称真实 NAS、Garage、MinIO、SeaweedFS、AWS S3 或其他 S3 服务已接入。
- 日本、香港、美国与控制 VPS 的跨国 Overlay 已跑通，包含 direct、公共 DERP 和一次 direct -> DERP -> direct 切换；无公网终端和自建 Relay 尚未验收。
- DERP 模板可以回退承载端到端加密的 WireGuard 包，但尚未真实部署；文件传输层仍没有把通用 `relay` 资源池当作正文 Provider executor。
- 存储管理 API 仍只负责登记、加密凭据和健康/容量探测；独立 WebDAV/S3 executor/验收 CLI 可以直连后端传输正文，但尚未自动接入 planner，也没有真实设备验收证据。

详细交付阶段见 [ROADMAP.zh-CN.md](./ROADMAP.zh-CN.md)。

## 本地验收证据

本地 loopback 数据面验收已经完成以下闭环：3 个实际 Provider、32 个 16 MiB 分块、11 个 fallback 分块；Consumer 在完成 2 个 checkpoint 分块后被终止，使用同一稳定 worker ID 重启后立即续领并恢复；最终完整 hash 校验通过，plan 进入 `completed`。验证脚本同时检查缺少 token、错误 plan scope 返回 `401`，以及正确 token/Range scope 返回 `206`。

先启动一个迁移完成、节点注册表为空的一次性 PostgreSQL/API，再执行：

```bash
cd control-plane
VPSAGG_CONTROL_URL=http://127.0.0.1:34113 \
VPSAGG_ADMIN_KEY=admin-e2e \
VPSAGG_ENROLLMENT_KEY=node-e2e \
.venv/bin/python scripts/verify_live_transfer.py
```

`verify_live_transfer.py` 拒绝非 loopback 控制面和非空节点注册表。脚本只清理它创建的 Provider、Consumer 与临时文件；一次性数据库/API 由调用方创建、迁移、启动并在验收后删除。

控制台现有 fixture-backed Playwright/浏览器契约测试，以及真实 FastAPI + SQLite + HTTPS 的 live 浏览器门禁；二者都在 CI 运行。它们不覆盖生产反向代理、真实 PostgreSQL/Redis、目标设备浏览器、键盘流程或跨区域性能，这些仍属于发布验收。

本地数据面证据只验证代码闭环；四节点 canary 另行证明首批 Headscale 跨国组网。两者均不表示真实 NAS/S3、正式入口、六 Relay 或大规模部署已经完成。

## 设计目标

- 一个主控统一管理节点身份、资源分类、策略、传输计划和审计状态。
- 节点使用自身身份持续上报资源，并按计划直接传输数据。
- 控制面不成为大文件默认中转，业务数据优先在 Provider 与 Consumer 之间直连。
- 同一节点可以同时提供计算、存储、出口或 relay 能力，不被单一角色锁死。
- 调用方先声明文件大小或 byte range，调度成本随传输规模增加。
- 大文件任务必须可租用、可暂停、可恢复、可校验，并能在 Provider 故障时降级。
- 私网、存储和计算能力采用可替换接口，避免把项目绑定到一个具体厂商。

明确非目标：

- 不承诺把多台 VPS 带宽无条件合成一个 TCP 单连接。
- 不自行实现新的 VPN 加密协议；私网复用 Tailscale/WireGuard/Headscale。
- 不在短期内实现完全去中心化 DHT、结算系统或复杂纠删码。
- 不默认开放远程 root 执行；`CP_REMOTE_EXEC_ENABLED` 默认是 `false`。

## 运行拓扑

```text
                         管理员 / 前端
                         │ Bearer / X-API-Key
                    ┌──────────▼──────────┐
                    │ FastAPI 控制面       │
                    │ 身份 / 资源 / 计划   │
                    └──────┬────────┬─────┘
                           │        │
                    PostgreSQL   Redis（可选）
                           │
       X-Node-Token        │                         管理 API（可选）
  ┌────────────────────────┼──────────────────────────────┐
  │                        │                              │
┌─▼─────────────┐    ┌─────▼────────────┐        ┌────────▼───────┐
│ 常驻 Node Agent│    │ Consumer Worker   │        │ Headscale       │
│ 心跳 / 能力    │    │ 租约 / 下载 / 上报│        │ peer/key 管理    │
└───────────────┘    └────────┬─────────┘        └────────────────┘
                               │ HTTP GET / Range + HMAC
                         ┌─────▼────────────┐
                         │ Provider Server   │
                         │ 本地文件正文      │
                         └──────────────────┘
```

PostgreSQL 是持久状态的事实来源。Redis 默认是可选缓存/健康依赖；只有设置 `CP_HEALTH_REDIS_REQUIRED=true` 时才阻断 readiness。控制面可以管理多个执行节点，但当前仍是单主控部署模型。

## 核心角色

### 主控 / 路由层

控制面负责：

- 节点注册、审批、token、心跳和健康状态。
- 资源池、成员分配和结构化能力记录。
- Headscale 健康、节点清单和短期 pre-auth key 的可选管理适配。
- 文件 manifest、Provider inventory、信誉与冷却状态。
- 存储连接器元数据、加密凭据、探测和容量快照。
- 传输请求、候选评分、计划、租约、chunk 进度、报告和策略审计。
- 前端所需的总览、节点、存储和传输 API。

主控不默认读取或转发文件正文。

### 用户节点 / Node Agent

`agent/vpsagg_agent.py` 是标准库实现的常驻 Agent，支持 Python 3.9+：

- 首次使用 enrollment key 注册，换取并本地保存每节点 `X-Node-Token`。
- 持续上报 CPU、内存、磁盘、负载、连接数、系统和虚拟化信息。
- 把计算、存储和 overlay 状态同步为规范化 `node_capabilities`。
- 读取本机 `tailscale status --json` 并上报地址、peer、直连/DERP 等观察值。
- 有界超时、指数退避、优雅停止和 systemd service。

Agent 不持有管理员 Key，不给自己分配资源池，也不安装 Tailscale 或修改主机网络。

### Provider

`app.agent.provider_server` 扫描本地目录，以 `sha256:<hex>` 索引文件并提供：

- `GET /agent/health`
- `GET /agent/manifest`
- `HEAD/GET /agent/files/{content_hash}`
- 单一 HTTP byte range，严格返回 `206` 和 `Content-Range`

生产方向使用 Provider 的 `node_id + X-Node-Token` 验证控制面签发的 HMAC token。静态 bearer `--token` 只用于隔离本地测试；没有配置任何 token 时文件端点会开放，因此生产不得这样启动。Provider server 本身只提供 HTTP，公网暴露时需要 TLS 反向代理。`/agent/health` 和 `/agent/manifest` 当前不校验传输 token，敏感元数据需要私网或反向代理 ACL 保护。独立 Provider Server 在进程启动时建立内存索引；正式托管数据面会周期重扫共享目录、同步新增文件并撤销已经消失的 inventory。

### Consumer

`app.agent.consumer_worker` 使用 Consumer 自身的 `X-Node-Token`：

- 拉取可领取的 plan，原子 claim 并定期续租。
- 在租期刷新时取得新的 Provider 短期 token。
- 按 plan 执行普通 GET 或并发 Range。
- 上报单块进度与最终 report。
- 观察 pause/cancel，保留本地 checkpoint 并按规则恢复。

`app.agent.consumer_downloader` 也能执行本地 plan JSON，主要用于调试和兼容；常驻运行应使用 worker。

## 身份与安全边界

### 控制面身份

- 首次访问由唯一管理员完成初始化；之后网页使用服务端持久会话和 host-only `__Host-` HttpOnly Cookie 登录。
- 自动化和故障恢复可以使用 `X-API-Key`，来源为 `CP_API_API_KEYS`，不作为日常网页密码。
- 首次节点注册使用 `CP_API_NODE_API_KEYS` 中的 enrollment key。
- 注册完成后，节点操作使用数据库中每节点独立的 `X-Node-Token`。
- `node_id:key` 形式是兼容的 scoped node key；未绑定的全局注册 Key不能操作已有节点资源。
- 生产环境没有配置所需 Key 时 fail-closed；只有显式 `development/test` 环境保留无 Key 兼容模式。
- 网页不保存或读取 Bearer；Cookie 写操作必须通过精确管理 Origin 校验。显式 Bearer 只保留给非浏览器兼容客户端。

`provider_sync` 优先使用节点自身的 `X-Node-Token`；`X-API-Key` 只保留给兼容 CLI。不要把管理员 Key 放到 Provider 节点。

### Provider 传输授权

控制面使用 Provider 的节点 token 作为 HMAC secret，为每个选中 Provider 生成短期 token。token 同时绑定：

- `provider_id`
- `consumer_id`
- `content_hash`
- `plan_id`
- `expires_at`

Consumer 请求正文时必须同时发送 bearer token、`X-VPSAgg-Plan-ID` 和 `X-VPSAgg-Consumer-ID`。Provider 对 token、scope 和过期时间一起验证；不同 plan、Consumer、Provider 或 content 之间不能复用。worker claim/续租会刷新快过期的 token。

### 存储秘密

WebDAV 密码/Bearer token 和 S3 access key 使用独立的 Fernet key 加密。生产必须设置 `CP_STORAGE_CREDENTIAL_KEY`，不能复用 `CP_API_SECRET_KEY`。API 只返回 `has_credentials`，不返回明文或密文；加密 key 丢失后只能重新录入连接器秘密。

## 节点、资源池和能力

`nodes` 保留兼容的 `role/roles/capabilities/tags` 字段；结构化资源使用：

- `resource_pools`：`compute`、`storage`、`egress`、`relay`、`custom`。
- `resource_pool_members`：节点可加入多个池，并设置优先级、分配比例、启用状态和元数据。
- `node_capabilities`：记录能力类型/key、总容量、可用容量、单位、来源和观察时间。

Node token 只能写自身 heartbeat 和 capability。资源池创建、成员分配和审批属于管理员操作。资源池表达“允许如何使用这台设备”，不会自动安装执行器或改变网络路由。

## 私网与 Headscale

控制面可选启用 `CP_OVERLAY_PROVIDER=headscale`。安全边界包括：

- `GET /api/overlay/health`
- `GET /api/overlay/nodes`
- node-scoped 一次性 enrollment；控制面用 Headscale node ID、PAK ID 和 `AUTH_KEY` 注册方式核验绑定。
- 节点 disable/reject/delete 前先 expire Headscale node；失败保存 `revocation_pending` 并阻止本地删除。
- Provider peer ID 到内部 node ID 的服务端解析，Agent 不按 hostname、IP 或 node key 猜测身份。
- policy candidate/diff/revision；Headscale file mode 只输出 artifact，database mode 才调用 0.29.2 `/policy/check` 和 `/policy` 发布。

管理 API Key 只保存在控制面。pre-auth key 默认一次性并受有效期约束，只在创建响应中出现。普通节点列表不返回 node token。`deploy/headscale/` 使用默认拒绝 Grants、保留本地 DNS 和 180 天新节点 expiry；管理员仍需部署 Headscale、创建用户/API key、替换域名并执行真实客户端验收。

规范化网络模型位于 `network_identities`、`network_links`、`network_routes`、`relay_regions`、`network_services` 和 `network_policies`。服务目录可从已绑定 Overlay DNS/IP 自动生成 target，并按 node/tag 主体返回最小响应；权威设备 posture 尚未接入，因此带 posture 条件的服务解析 fail closed。

`deploy/relay/` 提供东京、法兰克福、America 三大区各两个 DERP 的版本占位模板，
要求操作者提供经过审查并固定的镜像 tag/digest；`deploy/site-gateway/` 提供双
Subnet Router 模板。所有域名/IP 都是占位符；本地 resilience harness 只验证工具
自身的 fallback，不构成真实容量、收敛时间或 SLA 证据。

## 存储连接器

控制面登记三类 connector：

- `webdav`：Basic/Bearer 凭据，使用 `PROPFIND Depth: 0` 探测并读取 quota 属性。
- `s3`：S3 兼容配置和 SigV4，使用 path-style bucket `HEAD` 探测。
- `http`：只读 URL，使用 `HEAD` 探测。

所有 probe 都有超时、禁用重定向和系统代理，并把外部错误归一为脱敏错误码。生产只允许启用证书校验的 HTTPS endpoint。probe 在连接前只解析一次 DNS，校验完整 answer set 后连接到固定 IP，同时保留逻辑 Host、TLS SNI 和 S3 签名主机；混合安全/不安全 answer 会整体 fail closed。全局可路由地址默认允许；私网、ULA 等非全局目标需要精确 hostname 与 CIDR 双重授权。loopback、link-local、multicast、unspecified 和云 metadata 目标不可被 allowlist 放行。成功探测会保存检查时间、延迟，以及 WebDAV 上游可提供的 quota 容量信息。

`storage_connector_data.py` 复用相同 DNS pinning/SSRF 边界，支持 WebDAV 和 S3 的流式 PUT/GET/DELETE、GET Range 恢复、原子落盘、精确 Content-Length 与 SHA-256 校验。S3 对每种 method 和 payload hash 分别计算 SigV4。正文不经过管理 API；`verify_storage_connector_data.py` 必须显式选择 `--real` 或 `--local`。real 模式强制 verified HTTPS 和真实网络栈/系统 DNS，拒绝 loopback、占位域名及注入 transport/resolver；验收必须实际续传 Range、完成 hash 回读、DELETE 并确认对象消失。JSON 证据不含 endpoint、对象 key 或凭据。

当前边界：

- connector API 只做管理员 CRUD、凭据加密、健康/容量探测。
- `CP_STORAGE_BACKEND` 等变量只提供存储页状态和副本目标；正文 executor 只读取显式 connector。
- connector 尚未自动转成 `provider_inventory`，executor 也不接收常规 transfer plan。
- 真实 WebDAV/S3 上传、下载和 NAS 权限仍需在 P5 中用实际设备验收。

## 传输控制面

### 数据模型

- `file_manifests`：内容 hash、总大小、文件名、MIME、可选 chunk size/hash，以及 owner、trust domain、共享主体和姿态要求。
- `provider_inventory`：Provider、endpoint、协议、负载、带宽、TTL、冷却和内容级信誉。
- `provider_reputation`：跨内容的 Provider 全局成功/失败画像。
- `transfer_requests`：Consumer、content hash、大小/range 约束和状态。
- `download_plans`：策略、Provider、token、范围、并发、租约和 attempt 预算。
- `transfer_chunks`：稳定 byte range、主/备 Provider、hash、进度和重试预算。
- `transfer_reports`：最终字节数、耗时、速度、成功/错误和校验元数据。
- `transfer_strategies` / `transfer_strategy_audit`：可预演、激活、回滚和审计的评分权重版本。

生产 schema 只由 Alembic 管理。候选 head 是 `20260918_0049`；`CP_DB_AUTO_CREATE_SCHEMA` 仅用于本地兼容，生产必须保持 `false`。0049 增加 opt-in 的持久后台任务、按资源 fencing 和 PostgreSQL `SKIP LOCKED` 领取；它尚未替代现有 11 项周期任务。0013 将节点 bearer credential 从 plaintext 列迁移为 keyed digest，并使旧 token 失效/受控恢复；0019 增加存储 connector 的 hostname/CIDR egress policy；0020/0021/0022 分别增加主动网络路径证据、Agent workload 安全和权威 SCIM/posture/Connector enforcement；0023 对曾运行早期 0011-0020 脚本的 PostgreSQL 部署执行幂等 schema repair；0024 增加数据库行级 mutation staging、递归脱敏与 fail-closed TRUNCATE 防护；0038 为 manifest 增加 owner-only 默认 ACL，并在 request、plan、claim 三处重新校验权威身份与姿态。

### 大小感知计划

默认阈值来自 `.env.example`，均可配置：

| 请求 | 实际策略 | 默认执行 |
| --- | --- | --- |
| 完整文件 `<= 8 MiB` | `single_provider` | 一个普通 GET，一个块，并发 1 |
| 部分范围 `<= 8 MiB` | `single_provider_range` | 一个严格 Range |
| `8–64 MiB` | `single_provider_range` | 一个 Provider、多个可恢复块 |
| `>= 64 MiB` 且至少两个 Range Provider | `multi_provider_range` | 最多 4 个 Provider，块轮转与并发 |
| 大文件但不足两个 Range Provider | `single_provider_range` | 单源分块恢复 |

chunk size 默认在 4–32 MiB 之间，并以大约 32 块为目标；计划并发默认最多 8。部分范围必须至少有一个声明 `http_range` 的 Provider。

Provider 先按节点可用性、inventory 状态/TTL、冷却和请求约束过滤，再按健康、带宽、RTT、负载、内容/全局信誉和人工优先级评分。控制台可以查看入选与拒绝原因、预演权重、评估影响，并通过版本化策略激活/回滚。

### 实际状态机

代码中的 plan 状态不是旧草案里的 `leased/verifying`，而是：

```text
active -> running -> completed
   │         │
   ├─────────┴──> paused -> active
   ├────────────> cancelled
   └────────────> failed
```

- 创建计划后是 `active`。
- claim 成功后进入 `running`，同时写入 `claimed_by` 和 `lease_expires_at`。
- 每块完成不直接结束 plan；Consumer fsync、最终校验、原子 rename 并提交成功 report 后才进入 `completed`。
- pause 清除租期并让 worker 尽快停止；resume 回到 `active`；cancel 是终态。
- 失败 report 会影响 Provider 冷却/信誉，并允许重新规划或人工 retry。

### 租约、稳定 worker ID 和立即 reclaim

Consumer worker 只读取 `status=claimable` 的 plan。查询携带稳定 `worker_id` 时，还会返回该 worker 自己仍持有的 `running` plan；其他 worker 看不到未过期租约。

- 同一个稳定 worker ID 在进程崩溃后立即重启，可以在旧租约仍有效时续领，且不增加 `attempt_count`。
- 默认 worker ID 包含进程 PID，因此需要即时 reclaim 的服务必须显式设置持久 `--worker-id`。
- 换 worker ID 或在租约过期后重新 claim 会作为新的 attempt，并受 plan 重试预算约束。
- 恢复还要求相同持久 `--output-dir`；只有 worker ID 相同但本地 checkpoint 丢失，仍会重新下载正文。

### 下载、fallback 和主动停止

Worker 一次只向线程池提交不超过 `parallelism` 个块。每个块先使用计划指定的主 Provider，失败后依次尝试该块的 `alternate_provider_ids`。这是“已选 Provider 之间的块级 fallback”，不是网络 relay。

Range 下载严格要求：

- HTTP 状态必须是 `206`。
- `Content-Range` 的开始、结束和总大小必须与计划一致。
- `Content-Length` 必须精确等于块长度。
- 响应不能使用 gzip 等内容编码。
- 收到字节不能少于或多于计划长度。

worker 在读取正文期间每 0.5–2 秒探测 plan 状态。pause/cancel 或租约归属变化会停止提交新块、取消尚未运行的 future，并让正在读取的块尽快中断。pause/cancel 不提交伪造的最终失败 report。

### Checkpoint 和校验语义

当前 chunked plan 使用：

- `<output>.part`
- `<output>.part.checkpoint.json`
- 临时文件 + `fsync` + `os.replace` 的原子 checkpoint 更新
- 完成后 fsync 并把 `.part` 原子 rename 为最终文件

checkpoint 由 plan/range/chunk 指纹保护。恢复时只跳过本地已经完成的块；带 chunk hash 的块会重新读取并校验，失配的块重新下载。

校验等级必须如实解释：

- 完整文件：组装完成后始终计算 SHA-256 并与 `content_hash` 比较，报告 `full_hash`。
- 部分范围且每个块都有 hash：逐块验证，报告 `chunk_hashes`。
- 部分范围缺少任意 chunk hash：只能验证 Range/长度并报告 `length_only`。整文件 hash 不能证明部分范围正文正确。
- 无 hash 的 checkpoint 完成项只能依赖指纹/长度；完整文件还有最终 full hash 兜底，部分范围没有这一层兜底。
- 兼容的 legacy `chunks_json=[{"mode":"whole_file",...}]` 走普通 GET 和最终 full hash，但没有块级 checkpoint；中断后从头下载。

## 主要 API

文档和新客户端统一使用 `/api` 前缀；部分无前缀路由仅为旧客户端兼容。

- 节点：`/api/nodes`、审批、heartbeat、token。
- 资源池：`/api/resource-pools`、members、`/api/nodes/{node_id}/capabilities/...`。
- Overlay：`/api/overlay/health|nodes|preauth-keys|node-enrollment`。
- 统一私网：`/api/network/identities|links|routes|relays|services|policies`。
- 外部 Agent：默认通过 `/api/agent/v2` 使用短期 OAuth JWT+mTLS、trust-domain/resource allowlist 和共享预算读取/提案；`/api/agent/v1` 仅为显式兼容。管理员在 `/api/network/agent-operations` 独立审批，Agent 不能自批。
- 存储：`/api/storage/connectors` 及 `/{id}/test`。
- 文件：`/api/files/manifests`、search、availability、storage overview。
- Provider：`/api/providers/{provider_id}/inventory`、profiles。
- 传输请求：`/api/transfers/requests`、plan preview、candidates、reconcile。
- 执行：`/api/transfers/plans`、claim、chunks/progress、actions、reports、retry。
- 策略：`/api/strategies/transfer`、activate、rollback、audit。
- 运行状态：`/health` 是进程活性；`/ready` 检查数据库、可选 Redis 和后台 worker 状态。

管理员 API 与节点 API 的身份不可互换。尤其是 claim、chunk progress、plan action 和 report 都校验 Consumer 节点归属。

## 可执行运行命令

完整说明见中英文 README；以下是当前入口的最小真实形态。

命令中的 token/key 都是占位符。生产进程应通过受保护的 service environment 或秘密管理器注入对应环境变量，不应把真实秘密保存在仓库、普通日志或 shell history。

新数据库和开发服务：

```bash
cp .env.example .env
scripts/vpsagg setup
VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://user:pass@host/db' scripts/vpsagg migrate
scripts/vpsagg start
curl -fsS http://127.0.0.1:34011/ready
```

已有原型数据库必须先备份并用 `control-plane/scripts/check_schema.py` 只读比较，再按识别结果选择 Alembic stamp；不能直接对未知 schema 运行基线 migration。

常驻节点 Agent：

```bash
sudo ./agent/install.sh \
  --endpoint https://control.example.com/api \
  --enrollment-key '<enrollment-key>' \
  --node-id uk-edge-01 \
  --region GB \
  --roles worker,egress
```

Provider 与 inventory：

```bash
cd control-plane
.venv/bin/python -m app.agent.provider_server \
  --root /srv/vpsagg/shared --port 18080 \
  --node-id provider-uk-01 --node-token '<provider-node-token>'

.venv/bin/python -m app.agent.provider_sync \
  --root /srv/vpsagg/shared \
  --control-url https://control.example.com/api \
  --provider-id provider-uk-01 \
  --endpoint-base http://provider-reachable-address:18080 \
  --api-key '<provider-scoped-node-key>'
```

Consumer worker：

```bash
cd control-plane
.venv/bin/python -m app.agent.consumer_worker \
  --control-url https://control.example.com \
  --consumer-id consumer-uk-01 \
  --node-token '<consumer-node-token>' \
  --worker-id consumer-uk-01:primary \
  --output-dir /var/lib/vpsaggregation/downloads \
  --lease-seconds 60 --interval 5
```

## 控制台

当前 Vue 控制台路由：

- `/`：总览。
- `/nodes`、`/nodes/:node_id`：节点列表与详情。
- `/access`：设备接入与审批。
- `/capabilities`：资源池和能力。
- `/storage`：存储概览与连接器。
- `/user-access`：文件搜索、请求、候选和策略工作流。
- `/routes`：传输计划、块进度、报告和操作。

旧 `/users`、`/consumers`、`/providers`、`/transfers` 路由保留重定向。P4 表示页面代码完成；本地 390px 检查已通过，真实反向代理、目标设备浏览器、键盘操作和目标性能预算仍属于 P5 验收。

## 当前限制与下一阶段

- Headscale 与四个 Tailscale 节点已经部署；当前仍是临时入口、公共 DERP 和 canary ACL，正式 DNS、六个自建 Relay、撤销传播与恢复需要独立完成。
- Provider plan 最多携带 8 个公网、Overlay 或显式 relay candidate；Consumer 以禁重定向 HEAD/Range 预检后切换并记录脱敏证据。Overlay 的 direct/DERP 已有实机证据，但正文 endpoint 自动切换仍待真实 NAS/S3 验收，且仍无独立通用 HTTP relay executor。
- 传输请求可以用 `resource_pool_id` 严格限制 Provider；池的调度权重、成员优先级和分配比例尚未参与评分或带宽配额。
- 独立 Provider Server 不做进程内文件 watch；正式托管数据面通过周期重扫完成 inventory 新增和撤销，变化生效时间受 `VPSAGG_DATA_INVENTORY_INTERVAL` 约束。
- `provider_sync` 已优先使用 `X-Node-Token`；旧 `X-API-Key` 参数仅供兼容调用。
- 存储 connector 有独立正文验收 executor，但不会自动成为 Provider inventory 或进入常规 transfer plan。
- Consumer checkpoint 必须保存在持久存储；legacy whole-file 无块级恢复。
- `CP_API_WORKERS>1` 时进程内维护 worker 会自动关闭，直到引入分布式领导/租约。
- 当前主控是单实例逻辑；多主控、高可用、PITR 和跨区域灾备属于长期阶段。
- 计算资源池已经能分类和表达容量，但 OCI/受限 runner、公共代码和制品调度尚未实现。

P5 的完成条件是把上述代码放到真实多设备环境中，至少验证注册/审批/分池、私网状态、真实存储探测、小文件、大文件多 Provider、首选 Provider 故障、稳定 worker ID 重启恢复、最终 hash、迁移/备份和控制台多端体验。
