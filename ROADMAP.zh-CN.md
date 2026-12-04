# VPSAggregation 长短期实施路线图

本文档把“连接全部 VPS、统一调度流量/存储/算力、支持 NAS 与可靠分块传输、重做控制台”拆成可独立验收的阶段。阶段编号表示依赖顺序，不代表必须一次性上线全部能力。

## 最终目标

VPSAggregation 的目标形态是一个主控、多执行节点的资源网络：

```text
                     ┌──────────────────────────┐
                     │ VPSAggregation 主控      │
                     │ 身份 / 策略 / 资源 / 审计 │
                     └────────────┬─────────────┘
                                  │ 管理面
                     ┌────────────▼─────────────┐
                     │ Headscale / Tailscale    │
                     │ WireGuard 私网与中继兜底  │
                     └──────┬───────────┬───────┘
                            │           │
               ┌────────────▼───┐   ┌───▼────────────┐
               │ 公网/出口节点   │   │ 无公网计算节点  │
               │ egress / relay │   │ compute        │
               └────────┬───────┘   └──────┬─────────┘
                        │                  │
                  ┌─────▼──────────────────▼─────┐
                  │ NAS / S3 / WebDAV 存储节点   │
                  │ storage / provider           │
                  └───────────────────────────────┘
```

- 主控负责身份、接入、策略、资源分配、任务计划、审计和告警。
- Agent 负责节点状态、资源上报和任务执行，不持有管理员密钥。
- Headscale/Tailscale 负责 WireGuard 私网；业务数据优先节点直连，控制面不默认搬运数据。
- 节点可以同时属于多个资源池，例如一台机器既是 `storage`，也是 `relay`。
- 小文件走简单路径，大文件才启用分块、多源、重试和中继，避免调度成本高于传输本身。

## 短期计划

### P0：生产基线

状态：已完成。

交付物：

- 生产环境鉴权 fail-closed，管理员密钥和节点令牌分离。
- 节点操作绑定 `X-Node-Token`；远程 root 执行默认关闭。
- `/health` 和 `/ready` 分离，数据库、Redis、worker 可观测。
- Alembic 成为生产 schema 唯一来源，旧数据库可安全迁移。
- 单元测试、数据库烟测和临时端口运行验证形成固定回归入口。

退出条件：生产配置无密钥时拒绝受保护请求；全新数据库可迁移到 head；旧数据库迁移后 schema 零差异；测试不依赖本机生产密钥。

### P1：节点 Agent、私网和资源分配

状态：四节点真实 canary 已运行，继续扩展验收。Headscale `v0.29.2` 已部署到生产控制 VPS，日本、香港、美国和控制 VPS 已加入同一 Overlay；已保存 direct、DERP 和 direct -> DERP -> direct 的实机证据。正式 DNS、无公网终端、ACL/DNS/撤销传播、六个自建 Relay 和恢复演练仍待完成。

目标：所有设备先做到“可注册、可审批、可持续观测、可加入私网、可被明确分类”。

交付物：

- 零第三方 Python 依赖的常驻 Agent，支持首次注册、独立节点令牌、心跳、退避、优雅停止和 systemd。
- CPU、内存、磁盘、负载、连接数、系统版本、虚拟化和 Agent 版本上报。
- 通过 `tailscale status --json` 上报 WireGuard overlay 状态、私网地址、在线 peer、直连 peer 与 DERP 状态。
- Headscale 健康、节点清单、短期 pre-auth key、一次性 identity binding 和撤销接口。
- Provider peer ID 由控制面绑定表解析后形成 link telemetry，不信任 hostname、IP 或 cryptographic map key。
- 规范化资源池：`compute`、`storage`、`egress`、`relay`、`custom`。
- 节点可以加入多个池，并设置优先级、分配比例、启用状态和自定义元数据。
- 规范化能力记录包含总容量、可用容量、单位、数据来源和采样时间。

关键安全边界：

- 节点令牌只能更新自身心跳和能力，不能给自己分配资源池。
- 资源池分配、Headscale key 签发和节点审批只允许管理员。
- pre-auth key 默认一次性、短有效期；API 响应和日志不暴露 Headscale 管理密钥。
- node disable/reject/delete 前先 expire Headscale identity；Provider 失败时保留 `revocation_pending` 并阻断删除。
- 主控不通过远程 shell 安装 Tailscale；安装和加入网络是显式运维动作。

退出条件：在一台公网 VPS 和一台无公网设备上安装 Agent，两者出现在控制台；审批后持续心跳；加入同一 tailnet；主控能看到私网状态；管理员能把它们分别加入出口池和计算/存储池；节点不能越权修改另一节点能力。

### P2：NAS / S3 存储连接器

状态：代码闭环、待真实设备验收。WebDAV、S3 和 HTTP 的登记、加密凭据与探测链路已实现；WebDAV/S3 另有流式 PUT/GET、Range 恢复、长度/hash 校验和显式 real/local 验收 CLI，但尚未据此宣称真实 NAS 或 S3 后端已接入。

目标：先把“NAS 开一个口子”变成统一、可测试的存储登记接口，为后续数据面 executor 和调度接入提供稳定元数据。

首批连接器：

- `webdav`：适合 NAS 暴露目录，支持 Basic/Bearer 认证和配额探测。
- `s3`：适配 Garage、MinIO、SeaweedFS S3、AWS S3 等兼容后端。
- `http`：登记只读文件源；当前控制面只做 `HEAD` 探测，正文仍由后续数据面访问。

控制面接口：

- 创建、查看、修改、删除连接器；列表永不返回明文凭据。
- 测试 DNS、TCP/TLS、认证和 bucket/path 可访问性。
- 保存最后探测时间、延迟和错误码；WebDAV 在上游提供 quota 属性时同步总容量与可用容量。
- 可将连接器绑定到已登记节点，并与 `storage` 资源分类一起管理。
- 保存规范化访问元数据；当前版本尚不向传输 planner 自动注入 connector，正文 executor 由显式验收 CLI 调用。

数据面原则：

- 管理 API 只保存连接器元数据和加密凭据，不作为大文件反向代理。
- 独立 executor 可由目标 Agent/受控运维进程执行；验收 CLI 的进程会直接连接存储后端，正文不经过管理 API。
- WebDAV/S3 凭据必须是最小权限、可撤销的专用账号。
- 生产环境必须配置独立的凭据加密密钥；缺少密钥时拒绝保存秘密。

退出条件：NAS WebDAV 和一个 S3 兼容后端均用 `verify_storage_connector_data.py --real` 完成最小权限 PUT/GET、Range 恢复和 hash 验收；控制台显示容量、延迟和错误原因；证据/API/日志/数据库明文字段均不出现秘密；禁用连接器不能执行探测或正文操作。自动注入传输 planner 仍是后续工作。

### P3：按大小调度的可靠传输

状态：代码完成、待真实多设备部署验收。控制面与本地多 Provider 数据面闭环已实现；跨国 VPS、私网和真实存储后端上的最终验收仍属于 P5。

本地 loopback 验收已通过：3 个 Provider、32 个分块，其中 11 个分块切换到备选 Provider；worker 在写入 2 个 checkpoint 分块后被终止，使用相同稳定 worker ID 重启后立即续领并恢复，最终完整 hash 正确且 plan 为 `completed`。可在空节点注册表的一次性数据库/API 上运行 `cd control-plane && VPSAGG_CONTROL_URL=http://127.0.0.1:34113 VPSAGG_ADMIN_KEY=admin-e2e VPSAGG_ENROLLMENT_KEY=node-e2e .venv/bin/python scripts/verify_live_transfer.py` 重复检查；该脚本拒绝非 loopback 地址，不创建或删除数据库。这是本地代码验收，不替代 P5 的真实多设备验收。

目标：调用方先声明文件或区间大小，主控选择与成本匹配的计划。

默认策略（全部可配置）：

| 传输范围 | 默认计划 | 原因 |
| --- | --- | --- |
| `<= 8 MiB` | 单源整文件直传 | 减少计划和分块开销 |
| `8–64 MiB` | 单源 HTTP Range，可断点续传 | 可靠性优先，不引入多源协调 |
| `>= 64 MiB` | 多源 Range 分块 | 使用多个可用出口/副本并发 |
| 当前 Provider 不可用 | 同块按备选 Provider fallback | 控制面不成为默认中转 |

计划现在为每个 Provider 生成最多 8 个 endpoint candidate：显式 inventory 候选、已绑定 Overlay identity 和节点默认地址；也接受显式 `relay` 候选。Consumer 在发送正文前以严格 `HEAD`/Range、长度和 Content-Range 预检，拒绝重定向，再按候选和备选 Provider 切换，并输出不含 URL/token 的选择证据。真实公网/Overlay/relay 路径仍须在 P5 环境验收；DERP 自动承载 Overlay 包不等同于独立 HTTP relay executor。

计划输入：

- 内容 hash、manifest 中已知的 `size_bytes`、可选 byte range。
- Consumer 节点、幂等键和最大并发；优先级已持久化，但当前尚未驱动 worker 队列排序。
- 允许区域、指定区域、所需协议、排除 Provider、最大负载、最低带宽、最大 RTT 和 Provider 资源池等已实现约束。
- 指定资源池后仅启用池中的启用成员且分配比例大于 0 的节点；池不存在、被禁用或没有可用成员时严格拒绝规划，不会回退到全局节点。
- 资源池权重、成员优先级/分配比例、存储连接器、费用/出口限制、自动私网与 relay 约束是后续扩展，不属于当前评分输入。

计划输出：

- 策略名和选择原因。
- provider、已登记 endpoint 和同块备选 Provider 顺序。
- 每块 offset、length、hash、分配节点和备选节点。
- 有效期、并发度和 plan/chunk 重试预算；传输限速尚未实现。
- 只对指定 provider/content/consumer/plan 有效的短期授权。

任务状态机：

```text
active -> running -> completed
   │         │
   ├─────────┴──> paused -> active
   ├────────────> cancelled
   └────────────> failed
```

Request 另有 `pending -> planned -> completed` 状态。租约通过 `claimed_by` 和 `lease_expires_at` 表达，不使用旧草案中的 `leased/verifying` plan 状态。

可靠性要求：

- plan 领取使用租约，避免两个 worker 重复执行。
- 下载写入 `.part`，checkpoint 原子更新，进程重启后只补缺失块。
- 有 chunk hash 时每块校验后再标记完成；完整文件最终必须校验内容 hash。
- Range 响应必须验证状态码、`Content-Range` 和长度。
- 同一块失败后按备选 provider 重试；超过预算才让整个任务失败。
- provider 端验证短期授权，不接受计划里生成但无法验证的“装饰性 token”。
- 进度按块上报，主控可取消、暂停、重试和查看错误原因。
- 部分范围缺少任一 chunk hash 时只能报告 `length_only`；legacy `whole_file` 兼容计划没有块级 checkpoint。

退出条件：小文件只产生一个简单任务；大文件至少由两个 provider 并发完成；中途杀死 worker 后可以恢复；破坏一个分块会被检测并重传；关停首选 provider 后使用备选；取消任务后不再下载新块。

### P4：运维控制台重构

状态：代码完成、待真实多设备部署验收。页面和关键工作流已完成代码迭代，仍需在真实设备与目标反向代理环境中做桌面/移动端验收。

本地 Playwright 检查已覆盖 1440px 桌面和 390px 手机，共 10 个页面/视口组合，结果为 0 失败。真实反向代理、目标设备浏览器、平板、键盘工作流和性能预算仍需在 P5 验收。

目标：页面成为数据可信、移动端可用的操作台，而不是展示型大屏。

当前信息架构：

- `/`：总览。
- `/nodes`：节点列表与详情。
- `/access`：设备接入、审批与 Headscale 状态。
- `/capabilities`：资源池和结构化能力。
- `/storage`：存储概览和连接器。
- `/user-access`：文件搜索、请求、候选和策略工作流。
- `/routes`：传输、块进度、报告和任务操作。

第一轮必须修复：

- 共享 AppShell、响应式侧栏/移动抽屉、统一主题和状态字典。
- 带宽只显示 Mbps/Gbps，不再误标成 TB；在线率不冒充 SLA。
- 地图和详情统一使用 `node_id`。
- `degraded` 在所有页面采用同一语义。
- 管理 Key 默认不长期保存在 `localStorage`。

关键工作流：

- 节点注册、审批、改角色、加标签、分资源池。
- Headscale 状态与节点清单可在接入页查看；控制台可以生成一次性短期 pre-auth key，并生成完整 Agent + Tailscale 一键安装命令。
- 存储连接器创建、测试、保存、禁用和容量刷新。
- 传输创建先输入大小/范围，再预览直传、分块或多源计划；relay 计划尚未实现。
- 任务详情显示进度字节、块状态、provider、重试、暂停/取消；实时速度与 ETA 仍是后续观测增强项。

退出条件：桌面、平板和 390px 手机均可完成上述流程；loading/empty/error/stale/401 状态有测试；关键操作可用键盘完成；首路由 JS gzip 受性能预算约束。

### P5：部署与阶段验收

状态：进行中。

上述本地传输闭环、Playwright 结果和四节点 Headscale canary 都是 P5 的阶段证据，不会把 P5 标记完成；真实 NAS/S3、无公网设备、正式入口、自建 Relay、灾难恢复和容量仍必须在目标基础设施上验收。

交付物：

- 主控、PostgreSQL、Redis、Headscale、反向代理的可重复部署模板。
- 数据库备份、迁移、回滚前检查和 readiness 发布门禁。
- Agent 版本兼容矩阵、升级和回滚步骤。
- 全链路验收脚本：注册、审批、分池、存储测试、创建传输、恢复、校验、审计。
- 指标、结构化日志、告警规则和最低运行手册。

发布门禁：迁移在一次性 PostgreSQL 和现有库备份副本上通过；所有自动化测试通过；真实小文件和大文件闭环通过；旧 Agent 在兼容窗口内仍能心跳；无高危默认开关。

### 并行企业统一私网工作流

状态：仓库内 N0-N3 控制闭环已交付，N4 只交付安全测试工具；真实基础设施验收仍在 P5。

| 阶段 | 已交付 | 待完成的退出条件 |
| --- | --- | --- |
| N0 安全基线 | 默认拒绝 Grants、保留本地 DNS、180 天 expiry、一次性 PAK/Provider ID 绑定、节点撤销联动 | 两个真实 trust domain 的 deny/allow、MagicDNS/split DNS、离职传播实测 |
| N1 网络模型 | Provider 契约、identity/link/route/relay migration、peer path 上报、限速 RTT/loss/MTU/netcheck/NAT 时序、CIDR overlap 和同站点 HA；四节点 direct/DERP/恢复 canary 已完成 | 把实机观察写入主动探测历史，并补控制台任意节点对的路径解释 |
| N2 站点/服务/Relay | 双网关模板、三大区各双 DERP、SCIM 主体、权威 posture、服务策略、一次性 Connector grant | 两个真实站点、六 Relay、真实 IdP/MDM、Provider ACL 防 Overlay IP 绕过和无客户端 NAS 验收 |
| N3 策略/Agent | candidate/diff/revision、Headscale check/publish/read-back、outbox/reconcile、append-only SIEM/WORM audit、Agent v2 OAuth+mTLS/JTI/resource allowlist/共享预算/审批/Skill；本地 SIEM/archive 已接收生产投递 | 企业 workload issuer、独立 SIEM/Object Lock、真实策略 canary 和撤销传播验收 |
| N4 企业 Provider/容量 | Tailscale/Headscale/ZeroTier/NetBird/企业 SASE 选型；Tailscale Enterprise/NetBird 严格 mock conformance；S/M/L loopback harness | 隔离企业租户真实 conformance；获批的真实 S/M/L、10k、重连风暴和灾难恢复报告 |

网络模板和 harness 的边界是强制的：`deploy/relay/` 中域名/IP 都是占位符，`scripts/validate_network_resilience.py` 只能绑定其自己创建的 loopback fixture。任何容量或 SLA 声明必须来自真实、可重复且保存证据的验收报告。

## 长期计划

### L1：多主控与灾难恢复

- 控制面无状态化，worker 使用数据库租约/领导者选举。
- PostgreSQL 备份与时间点恢复；Redis 仅作为可重建缓存。
- 两个区域部署只读/热备主控，Headscale 和 DNS 有明确故障切换流程。
- 所有计划、租约和幂等键可以在主控重启后继续。

### L2：高级网络路径

- 已完成 peer 可达性、RTT、丢包、Relay 区域、NAT/MTU 主动探测和历史切换证据；下一步是在真实运营商/NAT 环境标定预算、采样与保留期，并把可信路径分数接入生产调度。
- 自托管 DERP/relay 池、区域亲和和容量限制。
- 对 OpenWrt/OMR 提供声明式路由/NAT/QoS 下发，带 dry-run、审计和回滚。
- 多 WAN/多出口策略，避免单连接“伪聚合”；只在协议支持时采用真正多路径。

### L3：高级存储和内容网络

- 副本策略、修复队列、跨区域复制、生命周期和配额。
- 大对象 multipart、服务端复制、去重和冷热分层。
- 内容寻址、块级索引、稀疏文件和可选纠删码。
- 存储健康评分与恢复演练，避免“索引显示有副本但实际不可读”。

### L4：计算和公共代码

- 节点声明 CPU、内存、GPU、架构、运行时和允许镜像。
- 任务使用 OCI 容器或受限 runner；默认无特权、只读根文件系统和资源限额。
- 代码/制品进入内容寻址存储，任务只引用不可变 digest。
- 调度考虑数据位置，优先把计算移到数据旁边，减少跨国传输。
- 队列、取消、超时、日志、产物、重试和审计形成独立工作流。

### L5：权限、租户和治理

- 管理端 RBAC、OIDC/MFA/step-up、多管理员、four-eyes 和会话撤销已完成代码闭环；下一步是企业 IdP/WebAuthn/恢复因子和值班演练。
- 外部 Agent v2 已使用短期 OAuth JWT、mTLS、scope、资源 allowlist、jti 撤销与共享预算；下一步是 PKI/workload issuer 自动轮换和节点身份逐步 mTLS 化。
- 多租户资源配额、网络 ACL、对象命名空间和审计隔离。
- 策略仿真、变更审批、通知、SLO 和容量预测。

## 明确不在短期内做的事情

- 不把控制面变成所有流量必经的中心代理。
- 不承诺把多台 VPS 带宽无条件拼成一个 TCP 单连接；多源分块和多任务并发才是可验证的聚合方式。
- 不在缺少身份、授权、校验和恢复机制时开放远程 root 执行。
- 不自行实现新的 VPN 加密协议；私网复用 WireGuard/Tailscale/Headscale。
- 不一开始引入 DHT、完全去中心化信任、结算和复杂纠删码。

## 每阶段共同验收规则

- 数据库变化必须有 Alembic migration，生产不运行 `create_all` 补 schema。
- 管理操作和节点操作使用不同身份，并有越权测试。
- 外部请求必须有超时、有限重试和可识别错误；秘密不进入日志。
- 每个状态机变化可审计、可幂等；后台 worker 可以优雅停止。
- 后端单元/API/数据库烟测通过；前端构建和关键工作流测试通过。
- 新功能先在临时端口和一次性数据库验证，再迁移真实库和切换服务。
