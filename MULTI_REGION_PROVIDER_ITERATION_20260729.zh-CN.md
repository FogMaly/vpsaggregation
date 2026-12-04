# 多区域 Provider 入网、速率分配与完整替代执行基线

- 基线时间：2026-07-29 11:37 UTC（全节点只读复核）
- Consumer：`legacy-ui-synology`
- 入网顺序：NL -> GB -> US -> HK，严格串行
- 目标发送顺序：GB -> NL -> US -> HK；只有同一验收窗口的真实报告可以改变顺序
- 质量边界：`qos_guarantee=false`；节点名称、标称端口、Web 测速和 `free_bandwidth_mbps=0` 都不是容量证据
- 网络边界：普通 Provider/Consumer 只加入主机级 Overlay，不发布站点路由；生产 `network_routes=0` 是预期状态

## 1. 当前生产事实

| 节点 | 已确认状态 | 当前硬阻塞 | 现在可分配 |
| --- | --- | --- | --- |
| NL `komari-b03c2780` | healthy，`bash-0.4`，盘 27%，内存约 30% | enrollment 已过期；无 Headscale identity、Provider data plane、storage authority、inventory、path/goodput | 不可发送；并行上限预置 1，带宽预算未测量 |
| GB `komari-aafc0952` | healthy，`bash-0.4`，盘 91%，内存约 86% | 根盘未降到 `<85%`；enrollment 已过期；其余 Provider 门禁全部缺失 | 不可入网/发送；并行上限预置 1，带宽预算未测量 |
| US `komari-52134121` | `bash-0.5`，enrollment connected，Headscale peer `10` 在线 | identity 观测过期，`provider_verified_up=false`，无 storage authority、inventory、path/goodput | 不可发送；刷新前固定 1，带宽预算未测量 |
| HK `komari-5aa0bf13` | connected，peer `7` 在线，双端 data plane verified，5 条 generation-bound inventory | 缺新鲜 identity/path 和 15 分钟内同 transport goodput | 只保留 canary/fallback；历史单流 cap 1、1.6081 Mbps，历史 envelope 1.3669 Mbps |
| 群晖 `legacy-ui-synology` | healthy，peer `8` 在线，Consumer data plane verified | identity 观测需要刷新 | 正式 canary 前先刷新，不改默认 Tailscale |

全生产节点清单共 24 台，不只是上表的四个 Provider 候选：

- 3 台已有受管 identity：`legacy-ui-synology`、`komari-5aa0bf13`、`komari-52134121`；
- 19 台 healthy 但尚未连接，将按 NL、GB、US、JP、KR、VN、CN、HK 的固定顺序串行接入；
- `komari-5ce338a7` 当前 `down`，必须跳过且不得占据串行队首，恢复心跳后再补入；
- `komari-f74fc856` 当前 `draft`且没有 Agent 凭据，在正式安装前不得伪报已入网。

生产进程当前读取：

```ini
CP_TRANSFER_PRIMARY_PROVIDER_IDS=komari-aafc0952,komari-b03c2780,komari-52134121
CP_TRANSFER_FALLBACK_PROVIDER_IDS=komari-5aa0bf13
CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY=true
```

该列表只是候选顺序。硬门禁会拒绝未合格节点，不能据此宣称 NL/GB/US 已上线。HK 历史
1 GiB 单流为 1.6081 Mbps 且 SHA-256 一致；2/4/8 路均失败，所以 HK 不允许并行晋级。

## 2. 自动入网迭代

正式入口为 `POST /api/device-enrollments/managed/batch`。一次提交全部明确 intent，服务端按
NL、GB、US、JP、KR、VN、CN、HK 排序并逐台领取；不需要操作者逐台点击，但 Owner MFA step-up、审批记录、
节点身份回读和串行锁仍必须保留，不能绕过审计。
服务端会对 `down`、`draft`、`disabled`、`draining` 节点明确返回跳过，不创建
enrollment 或升级任务；一台离线节点不再阻塞后面可达节点。

每台进入下一台之前必须同时满足：

1. 正式 Agent 安装成功，10 分钟心跳无超时；
2. enrollment 为 `connected`，且绑定唯一 Headscale peer；
3. Provider inventory 回读同一 peer，shielded join 与解除 shield 均确认；
4. 默认 Tailscale PID、state、socket、ControlURL、`tailscale0` 和 table 52 未改变；
5. 受管 Overlay 使用独立 state/socket/TUN 和固定 UDP 端口；
6. 本节点失败时保留可恢复状态并停止队列，不跨过失败节点继续制造半入网状态。

逐台动作：

| 顺序 | 动作 | 放行条件 |
| ---: | --- | --- |
| 1 NL | 升级 `bash-0.4`，建立隔离 Overlay，绑定 identity | connected + peer 回读 + 10 分钟心跳 |
| 2 GB | 先清理或挂载独立数据卷，再升级/入网 | 根盘 `<85%`、fixture/checkpoint 卷至少 3 GiB 可用、内存不持续高于 85% |
| 3 US | 保留现有 peer，刷新 identity/data-plane 状态，不重复创建身份 | 原 peer `10` 一致、provider/consumer verified、无 identity 漂移 |
| 4 HK | 保留 peer `7` 与现有 fallback，不重置默认 Tailscale | 原 identity/inventory 一致，历史对象仍可验证 |

入网只授予 `compute`、`accept_site_routes=false`。随后对 NL/GB/US 的精确 identity 单独授予
storage/provider authority，才允许发布测试 fixture；HK 权限不向其他节点继承。

## 3. 速率与链路分配

### 3.1 初始分配

在没有同一 Consumer、Provider、transport、对象和 15 分钟窗口的成功报告前：

```text
parallelism_cap = 1
bandwidth_budget = unmeasured
qos_guarantee = false
```

不得把未测量写成 `0 Mbps`，也不得回退使用 1 Gbps/10 Gbps 标签。每个 Provider 的有效
envelope 为：

```text
0.85 * min(
  相同 transport 的新鲜成功 goodput，
  新鲜 Consumer -> Provider path 吞吐观测，
  generation-bound inventory 的正值容量
)
```

缺失任一关键观测时不发布 primary 预算。HK 的 1.3669 Mbps 只是历史回滚 envelope；新鲜
path/goodput 恢复前不作为当前 QoS。

### 3.2 transport 并行上限

| 实际路径 | 冷启动 | 最高值 | 规则 |
| --- | ---: | ---: | --- |
| Tailscale LocalAPI `relay/unknown` | 1 | 1 | 永不晋级；HK 当前属于此类 |
| Tailscale LocalAPI `subnet` | 1 | 2 | C1 后才试 2 |
| Tailscale LocalAPI `direct` | 1 | 4 | 1 -> 2 -> 4 |
| 独立 HTTPS/443 | 1 | 4 | 每个 transport 独立 1 -> 2 -> 4 |
| 同站 LAN | 1 | 8 | 1 -> 2 -> 4 -> 8；跨区链路不适用 |

RTT `>=250ms`、jitter `>=100ms`、loss `>=2%`、最新 probe 失败或滚动失败率 `>=25%` 时
立即固定为 1。身份、TLS、Content-Range、peer 或 hash 错误立即失败关闭，不进入活性重试。

首轮不做多 Provider 带宽拼接：一个初始 chunk 只有一个 Provider，alternate 按
GB -> NL -> US -> HK 轮转。fallback 使用自己的 cap，绝不继承 primary 并发度。

### 3.3 实测晋级

| 阶段 | 负载 | 通过条件 | 失败动作 |
| --- | --- | --- | --- |
| C0 | 32 MiB、1 路 | endpoint/peer 可归因，完整 Range，SHA-256 一致 | 修身份/路径，不进入 1 GiB |
| C1 | 1 GiB、1 路，连续 3 次 | 3/3 完整 hash；retry ratio `<=1%`；同 transport | 保持单流并回 C0 |
| R1 | C1 中断后恢复 | `resumed_range_bytes>0` 或已验证 chunk 恢复；最终 full hash 相同 | 不晋级、不发布 primary |
| C2 | 1 GiB、2 路，连续 3 次 | path cap 允许；3/3 成功；中位吞吐不下降 | 回到 1 路 |
| C3 | 1 GiB、4 路，连续 3 次 | C2 通过；3/3 成功；中位吞吐有实质提升且 retry 不恶化 | 回到最佳已验收级别 |

最终 GB/NL 顺序由 C1 的中位 goodput、最慢样本、retry 和 24 小时稳定窗共同决定。若 NL
实测优于 GB，则通过配置版本变更调整顺序；不因节点标签预判。

## 4. 实时瓶颈确认与稳定性

每轮只改变一个变量，固定按以下顺序采证：

```text
identity / authority / inventory
  -> 双向 path（direct/DERP、RTT、loss、jitter）
  -> 32 MiB 单流（握手、首包、Range、goodput）
  -> 1 GiB 单流（CPU、内存、磁盘延迟、NIC、retry）
  -> 2 路 aggregate 提升
  -> 4 路连接槽、NAT/Relay、磁盘和 Provider 竞争
```

节点归因：

- NL：首要瓶颈是未入网/旧 Agent，不预判 1H1G 端口；先取得真实 path。
- GB：当前确定瓶颈是根盘 91%，内存约 86% 为预警；完成存储治理前不传 1 GiB。
- US：当前确定瓶颈是 identity/data-plane freshness 和 provider verification，不是 CPU/磁盘。
- HK：确定瓶颈是 UDP 不可用导致 DERP；维持单流，停止重复用并发放大失败。
- 群晖：每 Provider 独立 semaphore；LocalAPI 另设 transport slot；短期 token 在拿到槽后刷新。

稳定性控制：

- 每段 `fsync` 后原子 checkpoint；恢复先重算本地前缀，结束仍校验 chunk/full SHA-256；
- 活性错误有界指数退避，half-open 同时只允许一个探测；
- 每个新 Provider 晋级前观察 30 分钟，无 heartbeat gap、identity 漂移、data-plane stale；
- primary 发布后观察 24 小时；完整性错误立即撤下，活性错误先降并发再切 source；
- 每次配置变更保存版本、preview、plan、report、path 和 hash；read-back 不一致恢复上一版本。

## 5. 完整链路替代

区域 source failover 和 transport failover 必须同时存在：

```text
Source: GB -> NL -> US -> HK emergency

每个 Source 内：
  L1  Synology <- WireGuard direct UDP <- Provider
    | direct 不可用
  L2  Synology <- Tailscale LocalAPI / DERP <- Provider
    | Overlay 慢或故障
  L3  Synology <- HTTPS/443 <- Relay A/B TLS reverse tunnel <- Provider loopback
    | Provider 与双 Relay 长时不可用
  L4  Synology <- scoped HTTPS Range GET <- 私有对象存储预复制副本
```

L3 要求两个独立故障域、DNS-only 域名、独立 SSH key/host-key pin、服务器 TLS 和最长 60 秒
range-bound capability。没有客户端证书时只声明服务器 TLS，不声明 mTLS。L4 按 content hash
保存不可变对象，启用对象级短期只读授权、Range、服务端加密、版本/保留与访问审计。

当前生产 `relay_regions=0`、`storage_connectors=0`，所以 L3/L4 尚未上线。区域 Provider
fallback 不能替代独立 transport 和对象副本故障域。

只有同时满足以下条件，才可以移除 HK 并称为完整替代：

1. GB/NL/US 至少两条 source 通过 C0、C1、R1 和 24 小时稳定窗；
2. L3 的 Relay A/B 分别完成断链、错误 CA/SNI、SSH 中断和 1 GiB hash/续传故障注入；
3. L4 已预复制同一 1 GiB content hash，并在 Provider/L3 都不可用时完成 Range 恢复；
4. GB -> NL -> US -> HK 的持久化轮转顺序与 Consumer 报告一致；
5. 默认 Tailscale、审计链、PostgreSQL、Redis、Headscale 和 worker 全程健康。

## 6. 当前完成度与下一执行点

隔离发布门已于 2026-07-29 通过：真实 33,554,569-byte 传输、checkpoint 恢复、full SHA-256、
固定 UDP 41642、9,873 个 WireGuard UDP 包、37,177,012 UDP payload bytes、0 个明文 Provider
TCP 包；卸载后受管 namespace/state/socket/units 均移除，默认 Tailscale PID/state/socket/
ControlURL/TUN/table 52 不变。

当前控制面已发布并从公网回读：`release_id=20260729.0048.6`，`schema_revision=20260727_0048`，
`runtime_source_sha256=800ce2ad2c5589f7fefd246cf0b77cc49c5dadcdb4eaa195f6e85b2b201e6261`。
安装器冻结哈希为：`install.py=fbc16bd285948daf96072c1a90ce68007eb6b5cdb9315b24c9544e3a47a5ad89`，
`INSTALL_SCRIPT=fd4b8c9e749f7592debc45ffd48aae91467c2d9d8218945a5ba1a94206d6a955`。

生产下一执行点仍是由真实 Owner MFA 浏览器会话一次提交全量批次；服务器只保存
会话 JTI/Refresh 的不可逆摘要，不能从数据库重建 Cookie，API key 也明确不具备 MFA/step-up。
批次开始后 NL 先行；GB 在 Provider 晋级前必须降盘到 `<85%`；US/HK 只刷新并验证现有
identity，不重复建立身份。任何节点在 readiness 变为 canary 前都不创建 1 GiB 生产计划。
