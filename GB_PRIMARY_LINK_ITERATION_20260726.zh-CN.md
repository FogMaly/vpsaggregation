# 英国 VeloxMedia 主发链路迭代与完整替代方案

- 日期：2026-07-26
- Primary 候选：`komari-aafc0952`（英国 2H4G / VeloxMedia）
- Consumer：`legacy-ui-synology`（群晖）
- 显式 fallback：`komari-5aa0bf13`（香港）
- 目标：香港不再承担任何新计划的初级发送；英国通过真实链路证据后成为唯一初级发送者
- 质量声明：所有速率都是实测历史和调度预算，`qos_guarantee=false`

## 1. 当前事实与瓶颈

英国节点名称中的“10Gbps”是静态声明，不是已验收吞吐。`free_bandwidth_mbps=0` 是旧
Agent 的“未测量”哨兵，也不能解释为零带宽或回退成 10Gbps 容量。

| 层次 | 已有证据 | 当前判定 |
| --- | --- | --- |
| 公网可达性 | 控制机 ICMP 20/20，平均约 188ms；TCP 22/80/443 可达 | 仅证明主机在线 |
| 现有 Web 应用路径 | 32MiB 单 session 约 17.9Mbps；4 session 仅 1 个完成 | 提示并发/服务竞争，不能代表 Provider |
| 控制心跳 | 37 个样本中位约 1.34s、P95 约 8s，并有 3 个大于 150s 的间隔 | Agent/控制路径抖动是首个稳定性瓶颈 |
| 资源 | CPU 空闲；内存约 86%；49GB 根盘约 91% | 磁盘是部署硬阻塞，内存是预警 |
| Overlay | 无英国节点 Headscale identity | 尚无英国→群晖数据路径 |
| 数据面 | Provider data plane 缺失 | 不能签发 Provider 能力 |
| 存储 | 无 approved storage authority、无 inventory | 不能合法发布测试对象 |
| 传输证据 | 无英国→群晖 path/probe/report | Canary/Primary 都不合格 |

脱敏事实包位于
[`acceptance/evidence/gb-synology-preflight-20260726/`](./acceptance/evidence/gb-synology-preflight-20260726/)。
当前只读评估必须输出 `canary_eligible=false`、`primary_eligible=false`；在下列门禁完成前
不得写成“英国链路已优化”或“10Gbps 已可用”。

### 1.1 生产发布状态

- 控制面已在 2026-07-26 18:59 UTC 切换到 `20260726.0047.6`，真实 `/health` 与
  `/ready` 均返回 200。
- 严格 GB primary / HK fallback 配置已由运行进程读取。基于现有取消请求做的只读决策
  演练命中 `strict_primary_evidence_gate`，`hk_became_primary=false`。
- 英国 readiness 仍被磁盘 91%、identity、Provider data plane、storage authority、inventory
  和 transport goodput 缺失阻断；这正是 fail-closed 的预期状态。
- 已启动最长一小时、每 10 秒一次的后台只读 readiness 监测；它只记录状态变化，不创建
  传输或修改节点。
- 最新 data-plane bundle 尚未在群晖和香港节点激活。二者必须通过 Owner 受保护升级后，
  Consumer 通用 Provider cap 与本轮稳定性代码才算进入真实数据面。

## 2. 已实施的首发与回退规则

生产调度配置采用严格模式：

```ini
CP_TRANSFER_RATE_POLICY_ENABLED=true
CP_TRANSFER_PRIMARY_PROVIDER_IDS=komari-aafc0952
CP_TRANSFER_FALLBACK_PROVIDER_IDS=komari-5aa0bf13
CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY=true
```

其语义是：

1. 普通请求只有英国节点通过身份、storage、generation-bound inventory、双端数据面、
   Consumer→Provider 新鲜 path 和同一实际 transport 的吞吐门禁后才能生成计划。
2. 每个初始 chunk 的 `provider_id` 都只能是英国节点。香港只进入
   `alternate_provider_ids`，不参与初始轮询。
3. 英国未合格时请求保持 `pending`；调度器不会把香港提升为 sole primary。
4. 香港只有在英国 chunk 实际失败且 worker 执行显式 alternate rotation 时才发送该 chunk。
5. 速率总预算只计算实际 primary；休眠的香港 fallback 不叠加带宽预算。
6. manual priority 只在证据等级相同且已测健康的候选中排序，不能绕过硬门禁或把未测
   “10Gbps”节点提升为 primary。

首轮证据通过显式 `link_canary=true` 获取：必须同时以 `target_region=GB` 或 storage pool
收敛到一个 Provider，显式 `requested_length` 为 1～32MiB，`max_parallelism=1`。Canary 只
豁免“已有 goodput”这一项，不豁免 identity、storage、inventory、双端数据面或新鲜成功的
Consumer 链路探测。高 RTT/抖动会把速率限制为单流，但只要探测成功且丢包低于 2%，不会
形成无法采集首轮 goodput 的循环。

Primary 的自动证据下限为：同一实际 transport、15 分钟内累计至少 32MiB 成功传输，失败
率严格低于 25%，最新探测未失败且丢包低于 2%。Readiness CLI 使用同样的 32MiB/15 分钟
窗口，避免工具显示“可用”而调度器仍拒绝。

## 3. 速率分配与晋级

速率预算为以下可用证据的最小值再乘 0.85 headroom：

```text
min(同 transport、按交付字节加权的历史 goodput,
    新鲜成功的 Consumer 链路吞吐探测,
    正值的实时可用带宽或合法声明 ceiling)
× 0.85
```

实时带宽字段存在但为 0 时按“未测量”处理，不回退使用 10Gbps 声明。预算是调度 envelope，
不是 `tc` 限速、预留带宽或 SLA。

| 阶段 | 对象/并行 | 晋级条件 | 失败动作 |
| --- | --- | --- | --- |
| C0 | 32MiB，1 路 | hash 一致、完整 Range、成功报告、实际 transport 可归因 | 保持 pending，修接入/路径 |
| C1 | 1GiB，1 路 | 连续 3 次成功、hash 100% 一致、重试率不超过 1% | 回 C0，不测试并发 |
| C2 | 1GiB，2 路 | C1 通过且路径允许晋级；3/3 成功 | 回 1 路 |
| C3 | 1GiB，4 路 | C2 通过；3/3 成功且中位吞吐确有提升 | 回 2 路或 1 路 |

自动策略的路径 cap：relay/unknown 永远 1；subnet 为 1→2；direct 为 2→4；独立 HTTPS 为
1→2→4；LAN 才允许 4→8。RTT ≥250ms、抖动 ≥100ms、丢包 ≥2%、最新探测失败或失败率达到
25% 都会回到单流。任何一次 hash、身份、TLS 或 Content-Range 错误立即失败关闭，不参与
吞吐晋级。

Consumer 会读取每个 Provider 持久化的 `rate_allocation.parallelism_cap`，并以跨 HTTPS、
LocalAPI 和 direct 的通用 semaphore 强制执行；缺失或畸形的旧 payload 安全降为 1。LocalAPI
再叠加独立 transport limiter。因此即使英国计划已晋级到 4 路，多个 chunk 同时失败并轮转
到香港时，香港自己的 cap 1 仍把实际请求压成单流，不会继承英国或全局计划的并发度。

最终采用的稳定速率必须由英国→群晖真实 1GiB 报告决定。现阶段不能从 17.9Mbps
looking-glass 样本或 10Gbps 标签预填生产速率。

## 4. 稳定性提升方案

### 4.1 英国节点

1. 先把根盘降到 85% 以下，且 1GiB fixture、临时 Range 和 checkpoint 所在卷保留至少
   3GiB 可用空间；优先使用独立 Provider 数据盘。
2. 将 legacy `bash-0.4` 升级为正式常驻 Agent，确认 10 分钟内无 heartbeat gap、无
   `healthy → down → healthy` 抖动，再开始数据测试。
3. Managed Headscale 接入默认 `accept-dns=false`，不改服务器 DNS。若本机已经登录到另一
   ControlURL，installer 在使用一次性 PAK 和执行 `tailscale up` 前 fail closed。
4. Provider 只发布 generation-bound inventory；Agent 重启或 generation 改变后旧 inventory
   自动失效，防止陈旧 endpoint 被继续使用。

### 4.2 Consumer 与传输

- 每个 Provider 使用来自计划的跨 transport 通用 semaphore；LocalAPI Range 再叠加独立
  transport semaphore。锁顺序固定为 Provider → LocalAPI，反向释放。
- 动态短期 token 只有在拿到 Provider/LocalAPI 所需请求槽后才刷新，排队线程不提前消耗
  能力 TTL。
- 活性错误做有界指数退避；认证、身份、TLS、framing 和 hash 错误不重试绕过。
- 每段持久化后 `fsync`，再原子更新块内 checkpoint；恢复时先重算本地前缀 hash，最终仍校验
  chunk/full SHA-256。
- endpoint circuit breaker 在半开阶段只放一个探测；失败回到已验收 transport。
- 报告以 persisted `candidate_index` 反查真实 transport，不信任客户端自报的 transport 标签。
- `resumed_range_bytes`、`resumed_range_chunk_count` 和完整 hash 一起作为断点续传验收证据。

### 4.3 实时瓶颈归因

每轮只改一个变量，并按以下顺序定位：

```text
readiness 硬门禁
  → Consumer→GB path/UDP/DERP
  → 32MiB 单流握手、首包、goodput
  → 1GiB 单流 CPU/磁盘/网络利用率
  → 2 路并发是否提升 aggregate goodput
  → 4 路是否出现连接、磁盘或服务端竞争
```

- 单流慢且 CPU/磁盘空闲：优先判定 RTT、relay、丢包或上游整形。
- 单流正常、并发下降：优先判定 Provider 服务槽、NAT/Relay 限制、磁盘争用或连接队列。
- 网络空闲但磁盘延迟高：换独立卷，不增加并发。
- 仅 dashboard heartbeat RTT 高：只能判定控制路径，不替代 GB→群晖数据面证据。

## 5. 完整替代链路

香港退为过渡性故障回退后，英国对象的完整路径顺序为：

```text
L1  群晖 Consumer ← WireGuard direct UDP ← 英国 Provider
                direct 不可用
L2  群晖 Consumer ← Tailscale LocalAPI / DERP ← 英国 Provider
                relay 慢或 Overlay 故障
L3  群晖 Consumer ← HTTPS/443 ← 双 Relay/TLS 隧道 ← 英国 loopback Provider
                英国与双 Relay 长时不可用
L4  群晖 Consumer ← scoped HTTPS Range GET ← 私有对象存储预复制副本

过渡 fallback：英国 chunk 失败 → 香港 alternate（绝不承担初始 chunk）
```

L1 性能最好，但必须由双向持续 `direct` 证据确认。L2 仍由英国发送，只把 DERP 当传输中继，
因此即使 UDP 不通也不退回香港首发。L3 使用独立故障域、DNS-only 域名、服务器 TLS、短期
range-bound capability 和两套 Relay；它不能在未部署证书/密钥时宣称上线。L4 必须预复制
不可变 content hash 对象并使用对象级短期授权、Range 与完整 SHA-256；源节点失联后未预
复制的数据无法凭空恢复。

当 L1/L2 与 L3 至少各有一条通过 1GiB/故障注入验收，且 L4 完成预复制与恢复演练后，可
从配置中移除香港 fallback，形成完全不依赖香港源节点的链路。此前香港仅是 dormant
alternate，不计入正常速率和容量。

## 6. 执行顺序与完成定义

1. 已发布严格调度代码和上述生产配置，并验证真正 API `/health`、`/ready` 与只读 readiness。
2. Owner 对英国节点完成“服务器/VPS + 存储与传输 → 准备并升级加入内网”的受保护操作。
3. 清理/挂载 Provider 数据盘，稳定 heartbeat，取得 identity、双端数据面、storage authority
   和 generation-bound inventory。
4. 运行 C0 32MiB canary，再运行 C1 1GiB 单流和 C2/C3 分级并发；保存 hash、retry、resume、
   path 和 transport 归因证据。
5. 部署并验收 L3，再接入 L4；全部独立替代链通过后移除香港 fallback。

只有英国 1GiB 实传、完整 hash、断点续传、稳定性窗口和回退故障注入都通过，才能标记
“英国主发链路完成”。只有 L3/L4 也通过且香港从 fallback 配置移除，才能标记“完整链路
替代完成”。
