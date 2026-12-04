# VPSAggregation 系统完整性矩阵

本文按“能否形成真实操作闭环”记录当前状态，避免把页面、数据库表或适配器误写成已经部署的数据面能力。状态分为：`可用`、`代码闭环待实机验收`、`部分闭环`、`未实现`。

## 2026-09-19 升级候选的边界

本轮 R0–R3 改造已经落在仓库：凭据事件处置/离线重加密工具、强制 PostgreSQL 与浏览器门禁、Provider 节点批量查询、`background_jobs` 持久任务基础、租约/fencing、独立 Worker 启动入口和 schema `20260918_0049`。这些结果均来自隔离环境；生产仍运行旧发布时，不能把候选代码、临时数据库或测试 Worker 当成生产状态。

R3 目前只完成可接管的执行基础设施和入口分离，现有 11 项周期任务尚未全部迁移；R4 传输 Attempt/对象版本/原子预占、NAS/S3 进入普通调度、多主控和 PITR 仍未完成。生产凭据也没有在本轮自动撤销或轮换，必须由负责人安排维护窗口并分别验证旧凭据拒绝、新凭据权限不扩大。

| 子系统 | 状态 | 已形成的闭环 | 仍缺少的部分 |
| --- | --- | --- | --- |
| 管理员登录 / IAM | 本地账号已部署，企业 IAM 待验收 | Gitea v1.27.0 固定源码参考；本地密码、TOTP、10 个一次性恢复码、持久锁定、改密撤销；浏览器使用 `__Host-` HttpOnly/Secure/SameSite Cookie、同源写保护且不再持久化 bearer；OIDC+PKCE、近期 step-up、资源 RBAC、单一最高所有者或 four-eyes 和会话撤销代码闭环 | 账号持有人绑定 TOTP、企业 IdP 实租户、WebAuthn 和审批值班演练 |
| 节点管理 | 正式安装器隔离实链已验证，待首台正式设备 | 票据、设备名称/类型绑定、指纹核对、唯一 owner TOTP/step-up、精确审批、一次性凭据交付、真实 PAK 入网、身份绑定、心跳、非 root 数据面、服务重启和撤销均由未修改的网页安装脚本通过 | 容器以受限 systemctl shim 验证 unit，真实 systemd/journald 仍须首台 VPS；生产旧节点仅作未验证历史数据且不可调度，正式 enrollment、网络身份和可用库存仍为 0 |
| 私网身份 / Overlay | 隔离实链已验证，待正式设备 | Headscale v0.29.2、`n.fogmaly.top` DNS-only 443、默认拒绝 Grants、一次性 node-scoped enrollment、PAK/Provider ID 核验、身份绑定、撤销联动和 read-back；隔离双节点真实 WireGuard 已通过 | 现有生产 Headscale 节点未由正式 enrollment 管理；需由首台、第二台正式设备证明 ACL/DNS、direct/DERP、撤销传播和恢复 |
| 链路 / 路由 / Relay | 路由隔离实链已验证，正式链路与 Relay 待验收 | 真实 site-gateway/客户端/独立站点目标完成 advertise -> Owner 批准 -> Headscale read-back -> TLS 正文 -> 撤回 -> 恢复；上游手工漂移 5.321 秒内由 singleton Worker 通过新 outbox 修复；网站可看权威状态和执行精确审批 | 正式节点的路径时序、六个自建 Relay、整区故障和容量证据 |
| 服务目录 / 企业访问 | ACL 防绕过已实测，其余待实机验收 | SCIM 权威主体、节点主体映射、签名 posture、防回滚、服务策略、最长 60 秒一次性 Connector grant 与 replay/revoke；真实 Headscale deny -> allow -> deny 已证明直接 Overlay IP 和子网 IP 不能绕过 ACL | 企业 IdP/MDM/Connector 实机联调，并把服务目录 grant 与生产 Provider ACL 自动发布绑定 |
| 网络策略 | Headscale 隔离实链已验证，生产 Provider 已接通 | 默认拒绝编译、candidate/diff/revision、单 active guard、Headscale database-mode check/publish/read-back、持久 outbox、reconcile、rollback/audit；真实 deny -> allow -> deny 传播及正文访问已通过；生产已用克隆数据库演练并切换到 database mode，当前 ACL 从数据库权威读回且控制面 read/check 通过 | 首次生产网站策略 mutation 仍须唯一 Owner MFA/精确审批；尚缺多 Provider 租户和大规模传播证据 |
| 外部 Agent Skill/API | 真实 mTLS 隔离链已验证，生产待启用 | v2 OAuth JWT+真实 client-certificate mTLS、短期 jti、DB revoke、trust-domain/resource allowlist、跨副本原子预算、幂等 intent、独立审批、精确 route 读取和 fail-closed Skill；精确 route 仅回传该路由的脱敏 Provider authority 证据，不泄露同节点其他前缀 | 生产 v2 仍关闭；需企业 workload issuer/PKI/mTLS gateway 实机联调和撤销传播测量 |
| 资源池 | 部分闭环 | 池/成员 CRUD；传输可严格限定启用池成员 | 权重、成员优先级、分配比例、配额和容量尚未参与评分 |
| 资源能力 | 部分闭环 | 节点能力 CRUD、容量/可用量、来源与观测时间 | Agent 自动持续上报、过期判定及调度消费尚未完整接通 |
| 文件与 Provider | 正式安装器下的隔离 WireGuard 正文已验证，待正式设备 | Manifest、generation-bound Inventory、HTTP/Range Provider、短期 range grant、最多 8 个候选；Overlay 监听只绑定 Tailscale IP，Consumer 强制 LocalAPI `ts-dial`，正式安装器双节点已传输 33,554,569 字节且底层 TCP/18080 为 0 | 两台正式 VPS 的目录 watch、公网 TLS/relay 与 DERP 正文路径验收 |
| 传输任务 | 隔离完整链已验证，待正式设备 | 数据面协议 0.2.0；真实计划/租约/报告、Range、checkpoint 后重启续传、逐块/整文件校验和撤销 fail-closed 已在同一 PostgreSQL/API/Headscale/WireGuard 链通过 | 两台正式 VPS 上的跨区域正文、Provider fallback、direct/DERP 切换与长期压力证据 |
| NAS / S3 连接器 | 代码闭环待实机验收 | WebDAV/S3/HTTP 登记、加密凭据和连通/容量探测；WebDAV/S3 流式 PUT/GET、Range 恢复、长度/SHA-256、real/local CLI | 真实 NAS/S3 最小权限验收、自动注入 Provider/调度 |
| 计算与公共代码 | 未实现 | 只能登记 compute 能力 | OCI runner、任务队列、日志、产物、隔离与数据就近调度 |
| 可观测与运维 | 生产依赖 TLS 已部署，其余代码闭环待实机验收 | correlation ID、126 个 mutation endpoint 审计策略门禁、ORM/Core mapped DML before/after、PostgreSQL raw SQL/trigger/FK cascade mutation staging、递归脱敏、异步原子入 append-only hash chain 与 SIEM/WORM outbox、TRUNCATE fail-closed、trigger/断链/积压健康；控制面到 PostgreSQL/Redis 已验证证书与主机名，明文降级 fail-closed | 独立企业 SIEM/Object Lock、PITR、双站点恢复、断链告警和生产发布演练；row trigger 不防御 superuser、DDL、`DISABLE TRIGGER` 或物理篡改 |
| 高可用 | 模板交付、待实机验收 | 单主控逻辑、数据库租约、双站点网关、三大区各双 DERP 模板 | 多主控/领导者选举、真实 Headscale 恢复和跨区域故障切换 |

## 当前优先顺序

1. 由唯一 owner 完成首台正式 Linux VPS 的 MFA 审批，证明 ticket -> claim -> bind -> delivery ACK -> connected 与撤销闭环。
2. 接入第二台正式 VPS，完成真实 WireGuard 正文、Range、断点恢复、SHA-256 和 direct/DERP 切换验收。
3. 在真实节点执行限速 ping/netcheck，保存 RTT、丢包、MTU、NAT 与路径切换历史；再部署六个自建 Relay。
4. 将 Agent v2 接企业 workload issuer 与 mTLS gateway，实测 jti revoke、跨副本预算和最小 allowlist。
5. 将 SCIM/posture/Connector、真实 NAS/S3、双站点恢复与 S/M/L/10k 容量测试逐项接入并保存签名实机证据。

四节点 canary 的脱敏证据见 [`deploy/network-validation/CANARY_RESULT_20260719.zh-CN.md`](./deploy/network-validation/CANARY_RESULT_20260719.zh-CN.md)；本地账号上游参考和差异见 [`control-plane/LOCAL_ACCOUNT_REFERENCE.zh-CN.md`](./control-plane/LOCAL_ACCOUNT_REFERENCE.zh-CN.md)。
完整隔离控制链/数据链的运行说明见 [`control-plane/tests/integration/full_chain_e2e/README.zh-CN.md`](./control-plane/tests/integration/full_chain_e2e/README.zh-CN.md)。2026-07-22 最新权威运行传输 33,554,569 字节，checkpoint 恢复 1 块，最终 SHA-256 一致，撤销传播 1.610 秒；旧 capability 的 HMAC/作用域已验证且被拒绝后仍余 58 秒。抓包观测 WireGuard UDP 16,734 包、TCP/18080 为 0，API/Headscale/PostgreSQL/Redis TLS 均有流量，认证材料和正文哨兵明文匹配均为 0。该证据来自一次性隔离环境，不计入生产正式节点数量。

正式网页安装器的独立运行说明见 [`control-plane/tests/integration/formal_installer_e2e/README.zh-CN.md`](./control-plane/tests/integration/formal_installer_e2e/README.zh-CN.md)。同日实测两台节点直接下载真实 `/install-node.sh`，完成 ticket claim、Owner 审批、PAK、身份绑定、bundle、UID 999、服务重启、断点传输和撤销；撤销传播 1.789 秒，WireGuard UDP 11,689 包，四类旧凭据/能力全部被拒绝，明文匹配为 0。

真实路由与策略链说明见 [`control-plane/tests/integration/headscale_route_policy_e2e/README.zh-CN.md`](./control-plane/tests/integration/headscale_route_policy_e2e/README.zh-CN.md)。最新证据为 `/var/tmp/vpsaggregation-evidence/headscale-route-policy-20260722T195142Z-3893689-28196/`：8 MiB 直接 Overlay 正文与 12 MiB 子网正文（含恢复重传）SHA-256 全部一致；deny -> allow -> deny、批准 -> 撤回 -> 重批均实际影响连接；Headscale 侧手工删批准后 5.321 秒内自动修复并记录 `system:route-authority-reconciler`。底层抓到 WireGuard UDP 3,353 包，Overlay underlay 直出应用 TCP 为 0，站点侧 TLS 1,935 包，两个 pcap 的正文哨兵和 HTTP 明文匹配均为 0，358 条隔离审计链验证有效。

## 本轮闭环

- 历史运行证据曾记录控制面 `20260722.0044.1` / schema `20260722_0044`；这不是当前候选发布的生产读回。当前仓库候选 head 为 `20260918_0049`，PostgreSQL 与 Redis 的 loopback/TLS/HBA 保护仍需在对应维护窗口中按发布清单重新验收。不得用历史 0044 证据证明 0049 已部署。
- 生产 Headscale v0.29.2 已从 file policy mode 切换到 database mode：先在线一致性备份并在克隆库完成 config/check/set/read-back/`quick_check`，再停服务导入现行 ACL、启动并核对 5 节点/2 内部命名空间不变；控制面运行进程已加载 database 模式并通过真实 policy read/check。首个网站策略 mutation 仍保留 Owner MFA/精确审批门禁。
- Cloudflare DNS mutation 新增带数据库 advisory lease 的自动恢复：先权威读回，已经匹配就完成，不匹配才按原始 intent 重放并再次读回；网页同时提供唯一 Owner + MFA/step-up + 精确审批的手动恢复入口，Token 仍不回显。
- 正式网页安装器现有独立隔离 E2E，不再用测试 enrollment helper 代替。它验证真实脚本下载哈希、非复用 PAK、正式 bundle、降权进程、服务重启、正文传输与所有旧凭据撤销；容器 PID 1 不是 systemd 的边界在证据中明确保留。

- 新增完整隔离 E2E：唯一 owner 本地账号与 TOTP、设备 ticket/claim/审批、Headscale PAK 注册、真实 Peer ID 身份绑定、节点心跳、Provider inventory、文件 grant、计划/租约/报告、Worker 中断恢复、SHA-256 和 enrollment 撤销全部由同一套真实控制面串联；节点 ID 使用 claim 返回的权威值，不再依赖测试名称。
- 隔离控制 API、Headscale、PostgreSQL 和 Redis 分别使用私有 CA/TLS，数据正文只经 WireGuard；pcap 与脱敏 JSON 生成独立 SHA256SUMS，默认结束后精确清理本轮资源。
- readiness 不再在每次请求内串行探测 Headscale；后台 Worker 周期执行完整认证 preflight，`/ready` 只读有时效快照，首次成功前仍 fail-closed，成功后连续失败达到门槛才判故障，避免一次 DNS 抖动把整个控制面误报为不可用。
- enrollment claim 必须精确匹配票据中的设备名称与类型，审批证据绑定 fingerprint、来源 IP、OS/架构和路由意图；二维码不携带票据，敏感票据只在目标终端隐藏输入。身份撤销与数据面 heartbeat 共用节点权威锁，旧节点 Token 不能把已撤销设备重新报成 healthy。
- 节点生命周期按 route withdraw/read-back -> enrollment key revoke -> identity expire 的顺序下发 Headscale；并发中的旧 route approve 会进入不可复活的 `superseded` 终态。
- 数据面协议 0.2.0 把每次进度绑定到 attempt、实际 Provider 和 endpoint；单 endpoint 失败只记证据，整 Provider 失败才切换，服务端不再伪造所有 chunk 完成。节点 Worker 必须先收到控制面对当前进程 generation 的 ACK，才可发布库存或领取传输任务。
- 外部 Agent Skill 的 CLI 与可复用客户端统一强制安全传输；只有 v2 service-mesh 模式可显式使用受控 HTTP，v1 和证书文件模式不会把凭据发送到明文远端。
- 生产域名自动化已启用并锁定唯一目标 `154.219.110.115`；系统用已加密保存的 Cloudflare Token 实际回读到 `n.fogmaly.top` 的单一 DNS-only A 记录、无 AAAA、有效 TLS 证书和 Headscale 认证节点清单。正式状态仍为 `draft`，必须由唯一 owner 在网站完成 MFA/近期验证后才能写入 `active`；Headscale 激活读回会对瞬时超时做三次有上限重试。

- PostgreSQL 业务表的 `INSERT`/`UPDATE`/`DELETE` 由 `ENABLE ALWAYS` row trigger 在原业务事务内写入脱敏 staging，回滚时 staging 同步回滚；FK cascade 和 raw SQL 也进入同一证据入口。独立 ingestor 使用 `SKIP LOCKED` 将 staging、hash-chain entry 和 SIEM/WORM delivery outbox 原子提交，并由唯一 `source_stage_id` 防止多副本重复入链。
- readiness 使用单个数据库快照核对 chain head、条数、序号范围和最新行哈希，避免活跃写入期间把旧 head 与新尾部混读；显式完整验链仍对快照 head 以内的全部历史逐条重算。生产实测完整验证 9684 条为有效，readiness tip 检查约 100ms。
- 数据库 companion audit 的 canonical actor 固定为 `postgresql_role:<session_user>`；应用通过 `SET LOCAL` 提交的 principal、request、session 和 roles 只作为 correlation claim，不能覆盖 canonical actor。所有 public 持久表（OIDC 临时表除外）拒绝 `TRUNCATE`，staging 直接写、证据字段修改和二次 settlement 由数据库 trigger 拒绝。
- 普通节点 API 和 `GET /nodes/{id}/token` 不再返回 bearer secret；Token 只在注册或管理员 reset 响应中显示一次，数据库保存 keyed digest、前缀、版本和撤销时间，迁移期旧 Token 只保留加密兼容材料。
- Headscale identity 绑定不按 hostname/IP 自动认领；节点禁用、拒绝和删除均先撤销 Provider 身份，失败持久化 pending 并阻断本地删除。
- Agent 上报的 Headscale Peer ID 由控制面绑定表解析，忽略 node/machine/disco key；单 peer 失败不阻断其他 telemetry。
- 路由、Relay、服务与策略形成规范化 API；路由批准/撤回/拒绝使用持久 outbox、逐路由 guard、Headscale publish/read-back、Provider checkpoint 与 reconcile，服务解析不回传敏感 metadata，服务目录只负责发现授权，策略 file mode 不伪造 active。
- 设备票据新增 Owner 批准的 `accept_site_routes`：默认关闭，普通客户端只有明确勾选才由正式安装器传给 `tailscale up`，site-gateway 在输入和持久化异常数据两层均强制关闭。未由 connected site-gateway 票据管理的历史节点不能新建路由。
- 已完成路由仍由后台持续读取 Headscale 权威状态；HA 部署使用数据库 singleton lease，漂移通过新的 durable mutation 修复。管理员 API/网站显示 available/approved routes 和脱敏 observation，Agent v2 的单路由读取只显示本前缀是否启用。
- 外部 Skill 默认使用 Agent v2 workload JWT+mTLS，按 trust domain/resource allowlist 读取并只提交有限、待审批的 intent；v1 必须显式选择，任何认证失败都不会降级。它不执行或自批变更，管理员凭据、节点 token 和 remote exec 均不在 Skill surface。
- 三大区六 DERP、双站点网关和 S/M/L resilience 模板的结构、Compose 渲染和受限
  loopback harness 已验证；这不等于真实设备、Relay TLS/STUN、路由收敛、容量或
  SLA 已验证，仍必须在获批隔离环境完成实机验收。
