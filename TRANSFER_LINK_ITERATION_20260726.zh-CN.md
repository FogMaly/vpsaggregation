# 香港 Provider → 群晖链路迭代方案

- 日期：2026-07-26
- 范围：香港 Provider 到群晖 Consumer 的数据传输、速率分配、稳定性和替代链路
- 结论状态：代码与部署模板已完成，当前生产仍是 DERP 单流；新链路尚未部署，也没有新的
  1 GiB 实链验收结果

## 1. 当前结论

当前可安全使用的生产参数是 `parallelism=1`，Consumer 侧每 Provider 的 LocalAPI 请求槽
设为 `1`。这不是优化后的目标值，而是现有 DERP 路径的保守基线。

| 项目 | 真实证据 | 结论 |
| --- | --- | --- |
| 对象 | 1,073,741,824 bytes，32 个 32 MiB chunk | 物理不可压缩测试文件 |
| 完整 SHA-256 | `sha256:8b92eda6d0716bf3bdf50f9b92dd9ce40edd1da9a9defbf3342153596af05d96` | 单流 expected/actual 一致 |
| 单流 | 5,341,549 ms（1:29:01.549），1.6081 Mbps，346 个 Range / 1 次 retry | 成功，可作为回滚基线 |
| 2 / 4 / 8 路 | 5/5 个 1 GiB 终态试验失败，完整对象报告为 0 | 当前路径禁止并行晋级 |
| 数据路径 | Tailscale LocalAPI + WireGuard，经 DERP | 双向可达但非直连 |
| UDP | 香港侧不可用；本机防火墙已排除 | 首要外部根因仍是上游 UDP |
| 路径稳定性 | 最新现场快照为香港→群晖 `DERP(lax)`、群晖→香港 `DERP(hkg)`；验收包也记录过 `sfo` 与自建香港 DERP | relay、首包、RTT、dial 和吞吐会变化 |
| QoS | `qos_guarantee=false` | 所有速率都是历史观测和调度预算，不是 SLA |

原始脱敏证据位于
[`acceptance/evidence/hk-synology-1g-20260726/`](./acceptance/evidence/hk-synology-1g-20260726/)，
其中 `acceptance-summary.json` 是当前事实来源。2/4/8 路失败后不能用 16 MiB 小文件成功
替代 1 GiB 验收，也不能把“Overlay 双向可达”写成“性能已优化”。

两个 16 MiB 并行 canary 虽然 hash 通过，但 4 路只有 0.0759 Mbps、48/211 次 retry，
2 路只有 0.0903 Mbps、13/134 次 retry，均明显劣于 1 GiB 单流。验收包里的旧续传证据只
记录 `resumed_chunk_count=1`；它证明整块 checkpoint 恢复，不证明本轮新增的块内 Range
续传。后者必须由发布后的新报告字段重新验收。

## 2. 交付状态

| 能力 | 状态 | 当前生产影响 |
| --- | --- | --- |
| 按 Provider、transport 隔离的速率策略 | 已实现、已单测，待随控制面发布 | 未发布前不改变现网 |
| Preview/plan 的 `rate_allocation` 与 `endpoint_decision` | 已实现 | 发布后可审计调度理由 |
| Range 活性重试、块内续传、Provider 限流与 circuit breaker | 已实现、已单测，待随 Agent 发布 | 未发布前不能声称现网已获得新能力 |
| `token_tls_gateway` loopback Provider 模式 | 已实现，默认关闭 | 当前没有 HTTPS candidate |
| 双 Relay TLS 反向隧道模板 | 已完成，未部署 | 需要 Relay、DNS、证书和 SSH key |
| 恢复 UDP 直连 | 依赖香港上游 | 仓库内无法完成 |
| S3 兼容对象存储最终兜底 | 设计项，尚未接入 transfer candidate | 不能作为当前自动 fallback |

## 3. 速率与链路分配

### 3.1 并行度上限

请求中的 `max_parallelism` 只是上限，调度器可以继续下调。单 Provider 的默认分配如下：

| transport / 网络路径 | 冷启动 cap | 有效证据后的最高 cap | 晋级方式 |
| --- | ---: | ---: | --- |
| `tailscale_localapi` / `relay`、`unknown` | 1 | 1 | 不晋级；当前香港链路属于此行 |
| `tailscale_localapi` / `subnet` | 1 | 2 | 在 1 路取得重复健康样本后升 2 |
| `tailscale_localapi` / `direct` | 2 | 4 | 在 2 路取得重复健康样本后升 4 |
| `tailscale_localapi` / `lan` | 4 | 8 | 在 4 路取得重复健康样本后升 8 |
| 独立 `https` transport | 1 | 4 | 1 → 2 → 4，每级独立取证 |

默认自动晋级至少需要同一级别 2 个历史样本，失败率阈值为 25%。生产灰度采用第 7 节更
严格的 3/3 个 1 GiB 门槛。LocalAPI 的有效历史吞吐还会形成二次上限：`<5 Mbps → 1`、
`<25 Mbps → 2`、`<100 Mbps → 4`、其余最多 8。RTT ≥250 ms、丢包 ≥2%、抖动
≥100 ms、探测失败或整体/并行失败率达到阈值都会回到单流。

现有自动策略还没有“晋级样本必须为 1 GiB”的对象大小门槛，完整的 16 MiB 报告也可能
成为层级样本；因此第 7 节的 1 GiB 门禁是发布控制，不是已经自动执行的策略。只有未显式
指定 `max_parallelism` 的单 Provider Range 计划会由策略自动晋级。

当前 worker 已读取每个 Provider 持久化的 `parallelism_cap`，并用跨 HTTPS、LocalAPI 和
direct 的通用 semaphore 强制执行；LocalAPI 还会叠加独立 transport limiter。缺失或畸形的
旧 payload 安全降为单流，fallback 不会继承 primary 的并发度。控制面的 multi-Provider
aggregate cap 仍保守固定为 `1`，解除这一额外保护需单独做多 Provider 真实回归。

### 3.2 带宽预算

每个 Provider 的调度预算为：

```text
min(按交付字节加权的有效历史吞吐,
    新鲜且成功的 LocalAPI 链路吞吐探测,
    Provider/Inventory 声明容量)
× CP_TRANSFER_LINK_BANDWIDTH_HEADROOM_RATIO
```

不存在的候选项不参与 `min`；默认 headroom 为 `0.85`。HTTPS 不复用 LocalAPI 的吞吐
探测，HTTPS 与 LocalAPI 历史也按 transport 隔离。当前香港只读演算为：

```json
{
  "effective_throughput_mbps": 1.6081,
  "bandwidth_budget_mbps": 1.3669,
  "parallelism_cap": 1,
  "preferred_transport": "tailscale_localapi",
  "network_path_type": "unknown",
  "qos_guarantee": false
}
```

`bandwidth_budget_mbps` 是调度 envelope，不是 tc 限速、预留带宽或 QoS 保证。
上面的 `network_path_type=unknown` 表示控制面没有可用的新鲜持久化快照，并不推翻实机
DERP 证据；`unknown` 与 `relay` 在当前策略中都会固定 cap 1。

### 3.3 transport 选择和熔断

- 有健康 `direct` / `lan` LocalAPI 时优先 LocalAPI。
- 网络路径为 `relay` / `unknown` 且 inventory 有安全 HTTPS candidate 时，优先独立 HTTPS，
  从单流收集该 transport 自己的证据。
- Consumer 报告中的自报 transport 不受信任；控制面使用持久化 plan 的
  `candidate_index` 反查实际 transport。
- HTTPS 只有在单 Provider、完整 chunk 覆盖、所有 chunk 使用同一 HTTPS candidate 且无
  HTTPS failover 时才能贡献晋级成功样本。
- HTTPS circuit 打开后回退 LocalAPI 单流。默认 900 秒后进入仅 HTTPS 单流的
  half-open；新失败会重置计时，成功证据继续以单流收集，直到历史画像关闭熔断后才恢复
  正常 1 → 2 → 4 晋级。
- 多控制面副本目前没有数据库级 half-open reservation，可能同一时刻各创建一个探测
  plan。这是下一迭代必须消除的边界，当前可通过单一计划创建副本控制风险。
- 历史目前按 consumer、Provider 和 transport 隔离，但没有 path epoch。恢复 direct 后，
  同一 LocalAPI transport 的旧 DERP 失败仍会保留到 30 天窗口或 500 条截断；首次 direct
  灰度必须使用独立的实时 path 门禁，下一迭代再把 path epoch 纳入历史 key。

## 4. 稳定性提升

本轮代码已完成以下保护，但需要发布 Agent bundle 后才会作用于生产：

- adaptive Range 对明确的活性故障最多重试 12 次，每个 segment 使用 15 分钟绝对
  monotonic deadline，并以 0.25–5 秒指数抖动退避。
- 只重试 timeout、短读、HTTP 408/425/429/5xx 和明确 LocalAPI liveness 错误；401/403、
  TLS、Content-Range/framing、身份和策略错误立即失败关闭。
- 每个完整 sub-range 写入后 `fsync`，再原子登记累计 bytes 与 SHA-256。相同
  plan/fingerprint 可在一个 32 MiB chunk 内恢复；恢复先重算本地前缀 hash，完成后仍做
  chunk/full SHA-256。
- 每 Provider 有来自计划 `rate_allocation.parallelism_cap` 的跨 transport 通用 semaphore；
  LocalAPI Range 另有范围 1–8、代码默认 2 的 limiter，当前 DERP 部署明确覆盖为
  `VPSAGG_LOCALAPI_REQUESTS_PER_PROVIDER=1`。
- token 只在依次拿到 Provider 和 LocalAPI 所需请求槽后解析或刷新，单次 attempt 结束就
  反向释放槽，再进入退避，避免排队消耗短期能力 TTL。
- endpoint circuit breaker 线程安全，16 线程竞争时只发放一个进程内 half-open lease；
  token/control-plane 错误不会污染 endpoint circuit。
- 报告新增 `resumed_range_bytes` 和 `resumed_range_chunk_count`，可以区分块内续传与旧的
  `resumed_chunk_count` 整块复用。

建议随 bundle 发布立即使用的非秘密配置：

```ini
CP_TRANSFER_RATE_POLICY_ENABLED=true
CP_TRANSFER_LINK_HISTORY_DAYS=30
CP_TRANSFER_LINK_HISTORY_REPORT_LIMIT=500
CP_TRANSFER_LINK_OBSERVATION_MAX_AGE_SECONDS=900
CP_TRANSFER_LINK_BANDWIDTH_HEADROOM_RATIO=0.85
CP_TRANSFER_LINK_FAILURE_RATE_THRESHOLD=0.25
CP_TRANSFER_LINK_MIN_PARALLEL_SAMPLES=2
CP_TRANSFER_LINK_TRANSPORT_HALF_OPEN_SECONDS=900

# 香港 Provider 对应 Consumer/worker 环境
VPSAGG_LOCALAPI_REQUESTS_PER_PROVIDER=1
```

发布后先只读检查 preview 的 `rate_allocation`：必须看到 cap 1、无虚构 direct、
`qos_guarantee=false`，再创建 canary。不要为了匹配配置示例而修改历史报告或网络 path。

## 5. 完整链路替代

替代不是一条未经验证的新单点，而是四层、可独立回滚的路径：

```text
L1 首选：Consumer -- Tailscale/WireGuard direct UDP --> Provider
                  |  直连不可用
L2 当前保底：Consumer -- Tailscale LocalAPI / DERP --> Provider
                  |  relay/unknown 且安全 HTTPS 可用
L3 在线替代：Consumer -- HTTPS/443 --> Relay A 或 B
                              -- SSH reverse tunnel --> Provider Nginx TLS
                              --> loopback token_tls_gateway
                  |  Provider/双 Relay 长时不可用，且对象已预复制
L4 灾难兜底：Consumer -- scoped HTTPS GET --> 私有对象存储副本
```

### L1：恢复 UDP 直连

这是性能和路径复杂度最优方案。需要香港上游允许出站 UDP、返回流量和 NAT 映射，并由
双向 `tailscale ping` 持续报告 `direct`。只改本机防火墙、偶发一次 direct 或仅控制面
可达都不算验收完成。直连恢复后仍保留 L3，作为与 Tailscale 数据中继不同的故障域。

### L2：DERP 单流保底

保持现有可用路径，固定单流和每 Provider 一个 LocalAPI 请求槽。自建双 DERP 可以减少
公共 relay 的容量和故障域不确定性，但它仍是中继，不是直连，也不构成完整数据链替代。

### L3：双 Relay TLS 反向隧道

完整部署拓扑、模板、安全限制、灰度和回滚见
[`deploy/data-path/README.zh-CN.md`](./deploy/data-path/README.zh-CN.md)。核心边界是：

- Relay A/B 位于不同云厂商或故障域，各使用 DNS-only 域名和独立 SSH key。
- Relay 上 HAProxy 仅做 TCP/SNI passthrough；TLS 私钥和终止点都在香港 Provider。
- 香港 Provider 只需向外建立持久 SSH/TCP 连接，不依赖香港 UDP 或公网入站。
- Nginx 和 Python Provider 都只监听 loopback；没有公网 HTTP fallback。
- 最长 60 秒 capability 绑定 provider、consumer、plan、content、range 和 Provider peer。
- 当前没有 Consumer 客户端证书，因此不能声称 mTLS；该路径提供服务器 TLS、短期
  capability 和 Provider Headscale peer 回读。

当前仓库已提供 Provider 模式和全部模板，但没有 Relay、域名、证书、生产 SSH key，也
没有真实 1 GiB 报告，所以状态仍是“可部署设计”，不是“替代链路已上线”。

### L4：对象存储最终兜底

这一层用于 Provider 或双 Relay 长时间不可用，不参与本轮自动调度。下一迭代应把按
content hash 命名的不可变对象预复制到私有 S3 兼容 bucket，由控制面在授权 plan 后签发
短期、只读、对象级 GET，Consumer 禁止代理/重定向并继续校验完整 SHA-256。bucket 应启用
服务端加密、最小权限、版本化/保留策略和访问审计。

它必须是“预复制”路径：香港 Provider 已经失联后，未上传的对象无法凭空进入对象存储。
在 storage connector 成为正式 endpoint candidate、令牌 TTL/撤销、Range、费用预算和
1 GiB 恢复验收完成前，只能作为计划项或受审计的离线恢复，不能写入自动 fallback 顺序。

## 6. 迭代顺序

### P0：保守发布本轮代码

1. 发布控制面速率策略，先只读 preview，确认香港分配仍为 cap 1。
2. 滚动发布 Consumer 稳定性 bundle，并设置 LocalAPI slot 为 1。
3. 用 1 MiB、16 MiB resume、1 GiB 单流依次回归；任一步失败就恢复旧 bundle/env。
4. 保存脱敏 plan/report、hash、retry、resume 和 path 证据，不记录 bearer 或节点凭据。

P0 的目标是降低失败放大和改善恢复性，不设吞吐提升承诺。

### P1：争取恢复 direct UDP

由香港上游配合排查 UDP/NAT；双向 direct 稳定后才进入 2 路灰度。若上游不可改变，停止
反复调本机参数，直接推进 P2。

### P2：部署 L3 双 Relay TLS 路径

取得 Owner 对两台 Relay、两个域名、公共 SAN 证书和两套 SSH key/host-key pin 的授权，
按部署文档先建 B 路再建 A 路，完成负向安全测试和 1 GiB 灰度后才发布 HTTPS candidates。
切换时必须冻结计划入口、确认 pending request 为 0，并在所有 available inventory 完成 A/B
双 endpoint PATCH 与回读后才解冻，避免第一次单 endpoint sync 签发不可变旧计划。
relay/unknown 场景下策略会将 HTTPS 作为首选；HTTPS 熔断则回到 DERP 单流。

### P3：消除调度器边界

- 通用 per-Provider semaphore 已实现；先做真实多 Provider 回归，再决定是否解除控制面的
  multi-Provider aggregate cap 1。
- 为 HTTPS half-open 增加数据库 reservation，避免多 API 副本同时探测。
- 给自动晋级增加最小对象大小/工作负载类别门槛，并把 LocalAPI 历史扩展为 path epoch，
  避免小 canary 晋级或 DERP/direct 历史互相污染。
- 为历史读取增加 `transfer_reports(participant_id, created_at DESC[, plan_id])` 复合索引。
- 由 supervisor 原生发布双 HTTPS endpoint，取消逐 inventory PATCH 运维步骤。

### P4：接入对象存储兜底

实现预复制、对象级短期授权、Range、完整 hash、成本上限和灾难恢复 runbook，再加入候选
排序。对象存储与 Relay 必须使用独立故障域和凭据边界。

## 7. 灰度、晋级和回滚门槛

代码默认的 2 个样本是自动调度下限；生产路径变更使用下面更严格的运维发布门槛。这些
3-run、比例和驻留时间规则尚未由代码自动执行。

### 7.1 单路径验收

1. 1 MiB：HEAD、Range、完整 hash；错误/过期 token、错误 consumer/plan/hash/range 全拒绝。
2. 16 MiB 块内恢复：在同一个计划块的 sub-range 完成后中断，恢复报告必须满足
   `resumed_range_bytes > 0`、`resumed_range_chunk_count > 0` 和完整 hash。
3. 1 GiB 单流连续 3 次：3/3 成功、SHA-256 100% 一致、无静默短读。
4. 新路径的 3 次单流中位吞吐至少为 `2.0101 Mbps`（DERP 基线 +25%），且最慢一次不低于
   `1.6081 Mbps`、每次 Range retry ratio ≤1%，才允许把它作为性能首选。这是迁移门槛，
   不是 QoS/SLA。
5. TLS 路径必须双向注入 Relay A/B 故障、SSH 断开、tailscaled 身份消失、错误 CA/SNI、
   HTTP/redirect；新计划仍能经健康 Relay 完成，所有安全错误失败关闭。

direct 候选进入上述测试前，先取得 10 分钟内分布的 3 个新鲜 Consumer→Provider 快照：
3/3 都必须为 `direct`、successful，且 loss <2%、jitter <100 ms、RTT <250 ms。出现任何
relay 样本都不能把该窗口命名为 direct。

### 7.2 并行晋级

- `relay` / `unknown` LocalAPI 始终保持 1，不做 2 路试探。
- HTTPS：完成单流门槛后测试 2 路；2 路 1 GiB 3/3 成功后才测试 4 路。
- direct：双向 direct 稳定且单流门槛完成后，以 2 路作为初始灰度；2 路 3/3 成功后升 4。
- LAN：4 路 3/3 后才测试 8；香港→群晖跨区链路不属于 LAN。
- 每级保存中位数、最慢值、Range 重试率、endpoint failover 和完整 hash；任一级失败立即回到
  上一级，不跳级，也不使用一次峰值作为长期参数。

新 transport 通过实验门槛后，按 10% → 25% → 50% → 100% 放量；每档至少驻留 24 小时
且完成 10 个完整对象。只有 full-hash/identity 失败为 0、终态成功率 100%、Range retry
ratio ≤1% 才进入下一档。这是运维建议，当前调度器不会自动执行比例和驻留时间。

### 7.3 自动降级与人工回滚

以下任一条件立即停止晋级并回到已验收路径/cap：

- 任意 hash 不一致、Content-Range/framing 违规或身份/TLS 验证失败；
- 任一完整计划失败先停止晋级；连续两个完整计划失败，或历史整体/并行失败率达到 25%，
  执行路径回滚；
- HTTPS certificate/hostname 异常、Provider peer 回读失败或双 Relay 同时不可用；
- direct 重新变为 DERP，或最新探测达到 RTT/丢包/抖动保护阈值；
- 两个连续 3-run 窗口的中位吞吐低于 1.6081 Mbps 基线。

回滚时先停止新计划并保留 checkpoint，恢复上一份 root-owned 环境和 inventory，验证 1 MiB
与 16 MiB canary 后再恢复业务。修改 inventory 不会重写已签发 plan，因此切换前必须 drain
或取消旧计划。hash 或身份错误不得用重试、HTTP、静态 token 或匿名模式绕过。

## 8. 完成定义与外部授权

本轮“代码完成”的定义已经满足：策略、报告字段、稳定性、gateway 和模板已写入工作树，并
通过相关自动化测试。下列条件没有满足前，“链路优化完成”或“替代链路已上线”仍为错误
表述：

- 新 bundle 已在香港 Provider 与群晖 Consumer 灰度；
- 至少取得一组新的 3/3 真实 1 GiB 报告和完整 hash；
- direct 或双 Relay TLS 至少一条通过第 7 节；
- 回滚和双 Relay 故障注入有脱敏证据；
- Owner 已授权并提供所需 Relay、DNS、证书和 SSH 资源。

因此无需外部资源即可立即做的是 P0 保守发布；P1/P2/P4 分别受上游 UDP、Relay/DNS/证书
以及对象存储资源阻塞。任何阶段都保持 `qos_guarantee=false`。

## 9. 仓库验证

- 脱敏验收目录的 `SHA256SUMS` 全部通过。
- 速率策略、Transfer/Consumer、LocalAPI、Provider identity/limits、数据面和部署模板联合
  回归：`241 passed`；32 条 warning 均为既有 Pydantic v2 deprecated 提示。
- 五个变更 Python 模块的 `py_compile` 通过，`git diff --check` 和验收模板 JSON 解析通过。
- 渲染后的 Nginx 1.18、HAProxy 2.4.30、OpenSSH 8.9 与 systemd 单元均通过各自配置解析；
  HAProxy 实际启动还确认 worker 降权和 Runtime socket 的 `0660` / `level user` 边界。

这些结果证明代码和模板达到可灰度状态，不替代 Relay/DNS/证书部署或新的真实 1 GiB 验收。
