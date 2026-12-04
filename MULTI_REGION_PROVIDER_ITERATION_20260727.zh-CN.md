# 荷兰、英国、美国、香港多级发送链路迭代方案

- 日期：2026-07-27
- Consumer：`legacy-ui-synology`（群晖）
- 目标顺序：英国 VeloxMedia 主发 → 荷兰 Delux 首选替代 → 美国 CC 次级替代 → 香港应急回退
- 当前状态：方案和安全门禁已具备；荷兰、英国、美国 CC 尚未完成受管入网和真实传输验收，生产切换不得提前执行
- 质量边界：标称端口、节点名称和普通心跳不是吞吐证据；所有速率都必须来自相同对象、Consumer、transport 和测试窗口的真实报告，`qos_guarantee=false`

## 1. 节点与当前瓶颈

| 层级 | 节点 | 当前资源预检 | 当前硬阻塞 | 准入状态 |
| --- | --- | --- | --- | --- |
| P0 主发 | `komari-aafc0952` / 英国 VeloxMedia | 在线；磁盘约 91%，内存约 84–86% | 旧 Agent；无受管 Overlay identity、Provider data plane、storage authority、generation-bound inventory、群晖方向 path/goodput；根盘超过 90% 是独立硬阻塞 | 不可 Canary |
| P1 首选替代 | `komari-b03c2780` / 荷兰 Delux 1H1G | 在线；磁盘约 27%，内存约 30%，CPU 低 | 旧 Agent；无受管 Overlay identity、Provider data plane、storage authority、generation-bound inventory、群晖方向 path/goodput | 不可 Canary |
| P2 低优先级备用 | `komari-52134121` / 美国 CC | 在线；磁盘约 17%，内存约 53%，CPU 低 | 旧 Agent；无受管 Overlay identity、Provider data plane、storage authority、generation-bound inventory、群晖方向 path/goodput | 不可 Canary |
| P3 应急回退 | `komari-5aa0bf13` / 香港 | 已接入，Provider/Consumer 数据面与 inventory 可用 | 香港 UDP/DERP 路径慢；新鲜 path 和同 transport goodput 证据仍需补齐 | 只保留 dormant alternate |

当前生产配置仍是英国 primary、香港 fallback。荷兰和美国尚未完成硬门禁前，不得仅修改
Provider ID 列表制造“已切换”。英国节点名称中的 `10Gbps`、历史 Web 测速和 Agent 的
`free_bandwidth_mbps=0` 哨兵值都不得进入容量预算。

## 2. 逐台入网与权限边界

批量入口只负责生成每台节点的精确 Owner 授权并排队；实际升级任务由数据库门禁串行领取。
前一台只有同时达到以下状态，下一台才会开始：

1. 正式 Agent 安装成功并持续心跳；
2. enrollment 为 `connected`；
3. 绑定唯一 Headscale identity；
4. enrollment 回读包含相同 Provider peer；
5. shielded join 和解除 shield 的 read-back 均成功。

入网 intent 默认始终是 `compute`、`accept_site_routes=false`。这保证“加入内网”不会顺便
授予数据所有权，也不会打开站点子网转发。生产 `route_count` 必须继续保持 `0`；普通
Provider/Consumer 只使用节点 Overlay 地址互通。

荷兰、英国和美国 CC 接入完成后，须再对这三个精确节点显式授予 storage/provider authority。
授权后 Agent 才能发布与当前进程 generation 绑定的 inventory。香港已有权限不代表其他
地区自动继承。

## 3. 生产选择与故障顺序

所有候选通过各自验收后，目标配置为：

```ini
CP_TRANSFER_RATE_POLICY_ENABLED=true
CP_TRANSFER_PRIMARY_PROVIDER_IDS=komari-aafc0952,komari-b03c2780,komari-52134121
CP_TRANSFER_FALLBACK_PROVIDER_IDS=komari-5aa0bf13
CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY=true
```

配置语义如下：

1. 英国、荷兰和美国都在有序的“可首发候选层”，但每个计划仍只有一个初始 Provider；三者都健康时固定先选英国。
2. 英国不合格时，只有已通过相同硬门禁和新鲜 goodput 的荷兰可接管初始 chunk；荷兰也不合格时才轮到美国。
3. 香港只写入 `alternate_provider_ids`，绝不参与初始 chunk 轮询；同一 ID 同时出现在 primary 与 fallback 配置时整个计划失败关闭。
4. worker 按持久化顺序故障轮转：英国 → 荷兰 → 美国 CC → 香港。
5. fallback 不继承 primary 并发度；每个 Provider 的独立 `parallelism_cap` 继续生效。
6. 未通过 identity、storage、inventory、双端数据面或 endpoint 安全检查的节点不会因为在列表中而进入计划。

切换必须分三步进行，每一步都要回读 preview/plan：

- S1：只接入和取证，不改生产列表；
- S2：英国、荷兰通过 C1 后，将两者设为 ordered primary，香港仍是唯一 fallback；
- S3：美国 CC 通过 C1 和故障注入后，加入 primary 候选末位、保持香港为唯一 fallback；任何 read-back 不一致立即恢复上一版本配置。

## 4. 速率与并行分配

### 4.1 冷启动与晋级

| path / transport | 冷启动 | 最高并行 | 晋级 |
| --- | ---: | ---: | --- |
| Tailscale LocalAPI / `relay` 或 `unknown` | 1 | 1 | 不晋级 |
| Tailscale LocalAPI / `subnet` | 1 | 2 | C1 通过后试 C2 |
| Tailscale LocalAPI / `direct` | 1（生产灰度） | 4 | 1 → 2 → 4 |
| 独立 HTTPS | 1 | 4 | 每个 transport 独立 1 → 2 → 4 |
| LAN | 1（生产灰度） | 8 | 1 → 2 → 4 → 8 |

生产验收采用比代码默认更严格的门槛：

| 阶段 | 负载 | 通过条件 | 失败动作 |
| --- | --- | --- | --- |
| C0 | 32 MiB、1 路 | 完整 Range、hash 一致、实际 endpoint/peer 可归因 | 修复接入或路径，不进入 1 GiB |
| C1 | 1 GiB、1 路，连续 3 次 | 3/3 hash 一致；完整对象；重试率 ≤1%；相同 transport | 固定单流并回 C0 |
| R1 | C1 中断后恢复 | `resumed_range_bytes>0` 或已验证 chunk 恢复；最终完整 hash 相同 | 不晋级、不发布备用 |
| C2 | 1 GiB、2 路，连续 3 次 | path cap 允许；3/3 成功；中位吞吐不下降 | 回 1 路 |
| C3 | 1 GiB、4 路，连续 3 次 | C2 通过；3/3 成功；中位吞吐有实质提升且重试不恶化 | 回 2 路或 1 路 |

### 4.2 带宽预算

每个 Provider 的调度 envelope 为：

```text
min(
  相同 Consumer + Provider + transport 的新鲜有效 goodput，
  新鲜且成功的 Consumer→Provider 链路吞吐观测，
  generation-bound inventory 的声明容量
) × 0.85
```

缺失项不伪造为标称端口；没有任何有效观测时保持单流和未测量状态。RTT ≥250ms、抖动
≥100ms、丢包 ≥2%、最新 probe 失败或滚动失败率 ≥25% 时强制 cap 1。认证、peer、TLS、
Content-Range 或 hash 错误立即失败关闭，不通过重试掩盖。

## 5. 实时瓶颈归因与稳定性提升

每轮只改变一个变量，按下列顺序定位：

```text
身份/权限/inventory 硬门禁
  → Consumer→Provider UDP、direct/DERP、RTT、loss、jitter
  → 32 MiB 单流的握手、首包、Range 与 goodput
  → 1 GiB 单流时 Provider CPU、内存、磁盘和网络利用率
  → 2 路 aggregate 是否提升
  → 4 路是否出现连接槽、磁盘、NAT/Relay 或服务端竞争
```

具体处理：

- 荷兰：先完成 Agent/Overlay；重点观察旧 Agent 心跳间隔和到群晖的 path，不预设 1H1G 是瓶颈。
- 英国：先把根盘降到 85% 以下，并在 fixture/checkpoint 卷保留至少 3 GiB；内存持续高于 85% 时不得并发晋级。
- 美国 CC：作为低优先级故障域，先验证长 RTT/路由稳定性；只有 R1 和 fallback 故障注入通过才发布。
- 香港：固定单流；UDP 未恢复前按 DERP 保守预算，不再承担正常首发。
- Consumer：每 Provider 使用独立通用 semaphore；LocalAPI 再叠加 transport slot；token 只在拿到槽后刷新。
- 续传：每段 `fsync` 后原子 checkpoint，恢复先校验本地前缀，完成后仍校验 chunk 和 full SHA-256。
- 熔断：endpoint 活性故障有界退避；half-open 只放一个探测；身份和完整性错误不进入 half-open 重试。

晋级前至少观察 30 分钟无身份漂移、无数据面 stale、无 heartbeat 超时；成为稳定 primary 后继续
观察 24 小时。稳定窗内发生一次完整性错误立即撤下；发生路径/活性错误则降低并行并按优先级轮转。

## 6. 完整链路替代

区域级 source failover 与 transport failover 必须同时存在：

```text
Source：GB → NL → US CC → HK emergency

每个 source 内：
  L1  群晖 ← WireGuard direct UDP ← Provider
    ↓ direct 不可用
  L2  群晖 ← Tailscale LocalAPI / DERP ← Provider
    ↓ Overlay 慢或故障
  L3  群晖 ← HTTPS/443 ← 双 Relay TLS 反向隧道 ← Provider loopback
    ↓ Provider 与双 Relay 长时不可用
  L4  群晖 ← scoped HTTPS Range GET ← 私有对象存储预复制副本
```

L3 必须使用两个独立故障域、DNS-only 域名、独立 SSH key/host-key pin、服务器 TLS 和短期
range-bound capability；没有客户端证书时不得写成 mTLS。L4 必须按 content hash 预复制，
使用对象级短期只读授权、Range、服务端加密、版本/保留和访问审计。源节点失联后，未预复制
对象无法由 L4 恢复。

当前生产尚无已配置的 storage connector，L3 也只有部署模板而没有双 Relay、域名和证书，
因此二者仍是明确的未完成门禁，不能用区域级 Provider fallback 代替独立 transport/对象存储
故障域的验收。

只有 NL/GB/US 至少两条正常 source 路径、L3 一条独立 transport、L4 预复制恢复都完成
1 GiB hash/续传/故障注入验收后，才可从配置移除香港，称为“完整链路替代完成”。

## 7. 完成与回滚定义

完成必须同时满足：

1. 荷兰、英国、美国 CC 逐台 `connected + identity + provider peer`；
2. 三台都有明确 storage/provider authority、健康 generation-bound inventory 和双端数据面；
3. C0、C1、R1 全通过；C2/C3 只按真实收益晋级；
4. GB→NL→US→HK 的逐级故障注入与恢复顺序完全匹配持久化计划；
5. 生产 preview、计划和 Consumer 报告均未出现香港初级 chunk；
6. route 保持禁用，审计链、数据库、Redis、Headscale 与 worker 保持健康；
7. 保存脱敏 hash、path、retry、resume、endpoint identity 和速率比较证据。

任一层出现身份漂移、hash/TLS/framing 错误、inventory generation 不一致或 read-back 不一致，
立即冻结新计划并恢复上一已验收配置。单纯吞吐下降先降并行和切换 source，不改写历史证据，
也不把备用节点提升为“已优化”。
