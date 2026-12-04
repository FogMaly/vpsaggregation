# 香港 Provider 到群晖的链路替代方案

本文针对 2026-07-26 的真实验收结果制定后续方案。当前 1 GiB 单流经 DERP
完成，速率为 1.6081 Mbps；2、4、8 路均失败，香港 `UDP=false`，路径、首包、RTT
和 relay 选择均有波动。因此当前状态只能表述为“Overlay 可用、并行不稳定”，不能
表述为已优化。

本目录提供的是待部署模板和迁移步骤，不代表 DNS、证书、Relay、SSH 隧道或新数据
路径已经上线。

## 1. 决策

按以下优先级推进，三条路径各自有清晰边界：

1. 恢复 WireGuard UDP 直连是首选。要求香港上游允许双向 UDP、NAT 映射可用，并以
   `tailscale ping` 的 `direct` 结果验收。仅放行本机防火墙而上游仍丢弃 UDP 不算完成。
2. 两台专用 DERP 是 Overlay 的受控回退。复用 `deploy/relay` 的双节点、mesh、
   `verify-client-url` 和监控模板；它改善公共 relay 的容量与故障域，但仍不是直连，
   也不是本方案所说的“完整链路替代”。
3. 双 Relay 的端到端 TLS 反向隧道是正文路径的完整替代。它只使用出站 SSH/TCP 和
   公网 TCP/443，不依赖香港 UDP、DERP 或 Consumer 到香港的公网入站可达性。

在第 1 或第 3 条通过完整验收前，生产继续使用 Overlay 单流 `parallelism=1`。
香港 Provider 当前的 Consumer 服务同时设置
`VPSAGG_LOCALAPI_REQUESTS_PER_PROVIDER=1`；代码默认值 2 只适合已经验证稳定的链路，
不能覆盖本次 DERP 实测结论。

## 2. TLS 反向隧道架构

```text
Consumer
  | HTTPS, system CA + hostname validation, short-lived transfer token
  v
Relay A or Relay B: HAProxy TCP/SNI allowlist
  | TLS is not terminated; relay sees only SNI, sizes and timing
  v
127.0.0.1:<remote-forward-port> on the selected Relay
  | restricted OpenSSH reverse-forward channel
  v
Provider 127.0.0.1:18443: Nginx TLS endpoint and certificate private key
  | cleartext HTTP, loopback only
  v
Provider 127.0.0.1:18080: token_tls_gateway Provider
```

TLS从 Consumer 一直终止在香港 Provider；Relay 不持有 TLS 私钥，不能解密 token 或
正文。SSH 在 Relay 到 Provider 之间再增加一层加密。最后一跳是同机 loopback，任何
外部地址都不能直接访问明文 Provider。

Headscale 仍负责机器身份、计划中的 peer 绑定和撤销。`token_tls_gateway` 不把代理
头当作 Consumer 身份；它依赖控制面签发的最长 60 秒 HMAC-SHA256 capability，并继续
校验 `provider_id`、`consumer_id`、`plan_id`、`content_hash`、允许字节范围和 Provider
peer。Provider 在启动时以及每个 HEAD/GET 请求前，都从显式托管的 tailscaled Unix
socket 读回自身 peer；身份消失或变化时请求返回 403。

这条 TLS 路径的报告只能声称：服务器 TLS 已验证、token scope 已验证、Provider
Headscale 自身身份已读回。它不能声称像 `tailscale_localapi` 一样对数据 socket 做了
Consumer `whois`。Consumer 的授权依据是短期 capability 的持有与 scope，不是代理
注入的地址或头。

## 3. 不可放宽的安全条件

- `token_tls_gateway` 默认关闭，并且代码只允许绑定显式 loopback。
- 必须使用动态节点 token、规范的 Provider Headscale peer ID 和显式托管 LocalAPI
  socket；静态 token、匿名模式、个人 Tailnet socket 都不能启用该模式。
- 外部 endpoint 必须为 `https://`。Consumer 使用系统信任链、TLS 1.2 以上、主机名
  校验、禁止环境代理、禁止重定向；不能增加远端明文 HTTP fallback。
- Relay 只做 TCP/SNI 透传。不要在 Relay 上终止数据 TLS，不要复制 Provider 证书
  私钥，不要发送 PROXY protocol 或可信 `X-Forwarded-*` 身份头。
- Provider Nginx 和 Python Provider 都仅监听 `127.0.0.1`。公网安全组不得开放
  `18080` 或 `18443`。
- SSH key 每个 Relay 唯一，只允许 remote forwarding 到指定的 Relay loopback 端口；
  禁止 shell、PTY、agent/X11 forwarding 和 GatewayPorts。
- Nginx 只接受严格的文件 hash 路径及 GET/HEAD，保留 Authorization、Range、plan 和
  consumer headers，关闭正文缓冲、压缩与重定向。
- token、节点凭据、SSH 私钥、TLS 私钥不得进入仓库、命令行历史、访问日志或验收包。

当前 Consumer 不提供数据路径的客户端证书，因此模板没有伪装成 mTLS。若后续增加
mTLS，必须先完成独立客户端证书签发、续期、撤销、私钥权限和 plan-to-certificate
绑定，不能仅在网关上打开 `verify required` 就宣称闭环。

## 4. 外部前置条件

以下条件需要 Owner/基础设施管理员完成，本仓库不能代替授权：

1. 准备两个不同云厂商或故障域的 Relay，分别验证群晖到其 TCP/443 和香港到其 SSH
   端口可达。两台 Relay 不得共享公网 IP、宿主机或上游账号故障域。
2. 准备两个 DNS-only 域名，例如 `data-hk-a.example.net` 和
   `data-hk-b.example.net`，分别指向 Relay A/B。不要把数据路径置于会终止 TLS、限制
   Range 或限制长响应的 CDN 代理后。
3. 使用 DNS-01 在 Provider 签发包含两个名称的公开证书。私钥只留在 Provider，权限
   必须为 `root:root 0600`，所在目录 root-owned 且不可由 data-plane/tunnel 用户写；续期
   成功后原子 reload Nginx。反向隧道 systemd 单元还用 `InaccessiblePaths` 对 SSH 进程
   隐藏该私钥，不能因为 Unix 权限已正确就删除这层隔离。
4. 在每台 Relay 创建独立无 shell 转发用户和唯一 Ed25519 key。目标 OpenSSH 8.9 已
   验证支持 `restrict`、`port-forwarding`、`permitlisten`，以及 sshd `PermitOpen none`。
   key 级只重新开放受 `permitlisten` 限制的 forwarding；sshd 的
   `AllowTcpForwarding remote` 和 `PermitOpen none` 再明确禁止本地 `-L` 转发。账号 shell
   必须为系统的 `nologin`，`MaxSessions 0` 禁止 shell、exec 和 subsystem session，同时
   保留纯 remote forward。把 `authorized_keys.example` 中的占位值替换后安装到模板指定的
   root-owned `/etc/ssh/authorized_keys/<user>`，目录不可由转发用户写，并合并
   `sshd-match.conf.template` 的受限 `Match User` 配置。先运行 `sshd -t` 再 reload；另用
   该 key 实测 shell、无 PTY exec 和 subsystem 都被拒绝；还要分别请求 local/remote
   Unix-domain socket forwarding，二者都必须失败。`AllowTcpForwarding` / `PermitOpen`
   只约束 TCP，模板另用 `AllowStreamLocalForwarding no` 关闭 StreamLocal 绕过。不能只
   依赖语法检查。
5. 预装 Provider 到每台 Relay 的固定 SSH host key；`StrictHostKeyChecking` 不能降级。
6. 确认所用外部 domain/certificate 已获得 Owner 批准。当前网络域工作流的 persisted
   revision 若仍是 `draft`，不得绕过 MFA/近期验证直接复用或修改生产域名。
7. Relay 防火墙对公网 443 设置连接/SYN 速率保护；若香港出口 IP 稳定，SSH 入口只允许
   该源地址。HAProxy 模板同时限制全局、frontend 和每源当前/新建连接，但阈值必须按真实
   NAT fan-in 压测，不能因放宽阈值而移除保护或把 SNI 当作鉴权。

## 5. 部署顺序

### 5.1 保留回滚基线

先保存以下脱敏证据：当前 bundle digest、Provider/Consumer peer ID、现有 inventory、
单流 1 GiB report、完整 SHA-256、当前 DERP path/RTT，以及 Provider 的受保护
`data-plane.env` 备份。不得把节点 token 写入备份说明或验收包。

冻结新的大文件计划，但不要停止当前成功路径。

### 5.2 Provider TLS 入口

1. 渲染 `provider-nginx.conf.template`，安装公开证书和私钥。
2. 用 `nginx -t` 验证后 reload。
3. 仅从 Provider 本机使用正确 SNI 检查 TLS；确认错误 SNI、错误路径和非 GET/HEAD 被
   拒绝。
4. 此时不要修改 inventory；外部 Relay 尚未形成完整路径。

### 5.3 两条反向隧道

1. 每台 Relay 渲染并验证 `relay-haproxy.cfg.template`。监听地址应为该 Relay 的专用
   数据 IP，后端只指向 `127.0.0.1` 的 remote-forward 端口。预先创建非 world-writable
   的 `/run/haproxy` 和无登录 `haproxy` 账号；模板让 worker 降权为该账号，并把 Runtime
   API Unix socket 限制给 root/HAProxy 组读取。持久 socket 的 `level user` 只能安全采集
   table 总 `used` 和进程统计，不能 dump 每源 `conn_cur` / `conn_rate`。如故障注入确需每源
   内容，使用仅 root 可访问、变更单限时开启的 `level operator` socket，采集后立即删除并
   reload；operator 可以改变部分运行态，不能伪装成只读或长期开放。不要开放 TCP stats
   listener 或 Web stats 页面。部署后从进程状态回读 worker UID/GID，不能只因配置里写了
   `user/group` 就假定已经降权。
2. Provider 为 Relay A/B 各渲染一个 `ssh-client.conf.template`，安装已核验的
   `known_hosts` 和不同私钥。模板使用 10 秒 connect timeout 和一次 connection attempt，
   让 systemd 能在内核 TCP 超时前结束失败进程并按 `RestartSec` 重连。
3. 安装 `vpsaggregation-data-reverse-tunnel@.service`，分别启动实例 `relay-a` 和
   `relay-b`。systemd 的 `Restart=always` 负责重连，不在循环脚本中吞掉失败。
4. 在每台 Relay 确认 remote-forward 端口只监听 loopback；在 Provider 确认 18443 和
   18080 都只监听 loopback。
5. 从一台外部测试机分别访问两个域名，验证最终证书由 Provider 提供。没有真实 transfer
   token 的请求必须失败，不能用公开 health 200 代替正文链路验收。

### 5.4 Provider 灰度切换

正式 supervisor 支持以下受保护环境项：

```ini
VPSAGG_PROVIDER_TRANSPORT_MODE="token_tls_gateway"
VPSAGG_OVERLAY_HOST="127.0.0.1"
VPSAGG_PROVIDER_PORT="18080"
VPSAGG_PROVIDER_ENDPOINT="https://data-hk-a.example.net"
VPSAGG_REQUIRE_LOCALAPI_IDENTITY="true"
VPSAGG_TAILSCALE_SOCKET="/absolute/path/to/managed/tailscaled.sock"
```

先冻结会产生新计划的入口，确认 pending request 队列为 `0`，再 drain 或取消全部旧计划；
否则第一次单 endpoint sync 的默认 `plan_pending=true` 可能在 B endpoint 发布前签发只含
A 的不可变计划。之后原子替换权限为 `0600` 的环境文件并重启 data-plane。启动失败必须
保留旧服务和旧环境备份，不得自动启用匿名或远端 HTTP。先确认该 runtime 的 status ACK
成功且控制面显示 `provider_status=healthy`；此时 `provider_verified_up=false` 是新 generation
的正常状态。supervisor 会在 status ACK 后自动开始第一次 catalog/inventory sync；该声明
由控制面校验 generation 后才把 `provider_verified_up` 置为 `true`。因此顺序必须是
“status ACK → 首次 inventory sync 成功 → verified_up 回读”，不能反过来等待 verified_up
再允许 sync。

第一个 endpoint 通过 `VPSAGG_PROVIDER_ENDPOINT` 发布。要获得显式双 endpoint
failover，可由 Provider 自己使用节点凭据 PATCH 每个 inventory 的 `metadata_json`。PATCH
路径必须包含第一次 sync 返回的 `inventory_id`，body 中的 `metadata_json` 必须是 JSON
字符串而不是嵌套对象。若该 inventory 已有 metadata，先通过获准的只读管理员接口读取并
合并所有既有 key；下面只适用于原 metadata 为空的行：

```json
{
  "metadata_json": "{\"endpoint_candidates\":[{\"url\":\"https://data-hk-a.example.net/agent/files/sha256:SHA256_HEX\"},{\"url\":\"https://data-hk-b.example.net/agent/files/sha256:SHA256_HEX\"}]}"
}
```

把上面的 body 渲染到 root-owned、`0600` 的
`/run/vpsaggregation/inventory-endpoints.json`；把 `X-Node-Token` 只写入 root-owned、
`0600` 的 `/run/credentials/vpsaggregation-provider.curl`，例如 curl config 中使用
`header = "X-Node-Token: ..."`。然后执行：

```bash
curl --fail-with-body --silent --show-error \
  --config /run/credentials/vpsaggregation-provider.curl \
  --noproxy '*' --proto '=https' --max-time 20 \
  --request PATCH --header 'Content-Type: application/json' \
  --data-binary @/run/vpsaggregation/inventory-endpoints.json \
  'https://control.example.com/api/providers/PROVIDER_ID/inventory/INVENTORY_ID'
```

不要把 token 直接放进 `--header`、URL、body 或 shell history。`PROVIDER_ID` 与
`INVENTORY_ID` 必须使用控制面返回的规范值并做 URL path 编码；响应中的
`metadata_json` 应能重新解析为包含两个 candidate 的对象，否则立即恢复原 metadata。

对 Provider 的每一条 available inventory 都完成 PATCH 并回读，确认 A/B 两个 HTTPS
candidate 全量覆盖后，才解除计划入口冻结。任一行 PATCH/回读失败都保持冻结并回滚已修改
metadata，不能让单 endpoint 与双 endpoint inventory 混合放量。长期应由 supervisor 在
第一次 inventory 声明中原子发布两个 endpoint，移除这一灰度竞态。

控制面会丢弃 metadata 中伪造的 LocalAPI/peer 声明，并用权威 Headscale binding 重建
identity snapshot。PATCH 必须走节点直连凭据 API，不能用管理员 key 或把 token 放在
URL。当前 supervisor 尚未自动为每个 inventory 生成第二 endpoint，因此该步骤在自动化
落地前是受审计的运维动作。

### 5.5 分阶段放量

1. 1 MiB canary：HEAD、Range、完整 hash、错误 token 和身份撤销。
2. 16 MiB resume canary：在同一个计划块内部至少完成一个 sub-range 后中断并恢复，
   要求 `resumed_range_bytes > 0`、`resumed_range_chunk_count > 0` 和完整 hash。只有
   `resumed_chunk_count > 0` 只能证明整块 checkpoint 复用，不能验收本轮新增的块内续传。
3. 1 GiB 单流连续三次：每次完整 SHA-256 相同，无静默短读。
4. 只在单流三次都通过后依次测试 2、4 路；任一级失败即回到上一级，不直接恢复 8 路。
5. 每个并行级别至少三次，比较中位数、p10、超时、重试和 relay failover，不以一次峰值
   作为调度参数。

TLS 替代路径的晋级门槛为：3/3 1 GiB 成功、hash 100% 一致、断点恢复通过、安全负向
测试全部通过，且中位吞吐至少比 1.6081 Mbps DERP 基线提高 25%。这是本次迁移门槛，
不是 QoS 或长期 SLA。

## 6. 故障注入和验收

必须至少覆盖：

- 停 Relay A：既有 A 流可以中断，新计划必须通过 B 完成；记录实际收敛时间。
- 恢复 A 后停 Relay B，重复同一验证，避免只证明单向 failover。
- 停 Provider 到某一 Relay 的 SSH 服务：该 Relay 后端应 down，不能返回网关生成的
  200 或明文 fallback。
- 停 Provider 的托管 tailscaled：即使 TLS 和 SSH 都还在线，HEAD/GET 也必须 403；
  恢复相同 peer 后才可继续。
- 使用过期、错误 plan、错误 consumer、错误 hash、超出允许 Range 的 token：全部拒绝。
- 错误 CA、错误 hostname、缺失 SNI、明文 HTTP、重定向：Consumer 全部失败关闭。
- 使用正确 SNI 建立大量慢连接：HAProxy 的 per-source current/rate 门槛和 Relay 防火墙必须
  拒绝超限连接，同时合法 canary 仍能完成；通过持久 `level user` socket 记录总 table
  `used` 和进程统计，通过 HAProxy/防火墙日志记录拒绝数。若需要每源 table 内容，只能用
  上述限时、受审计的 operator socket，并在证据中记录启停时间。
- 使用转发 key 请求 shell、无 PTY exec、subsystem、local StreamLocal 和 remote
  StreamLocal forwarding：全部必须被拒绝；唯一允许的能力是精确 TCP remote forward。
- 抓取 Consumer 外网、Relay 外网、Provider 外网：必须观测到 TLS/SSH，正文 canary 和
  Authorization 明文计数为 0。Provider loopback 抓包不作为外部加密证据。

每次 1 GiB 报告至少保存：plan ID、候选 endpoint、最终 transport mode、bytes、duration、
Mbps、range/retry/failover 计数、checkpoint、expected/actual SHA-256、Provider peer read-back
状态和故障注入时间线。使用脱敏 JSON，不保存 capability。

## 7. 回滚

出现 hash 不一致、连续两个计划失败、Provider 身份读回失败、证书异常或双 Relay 同时
不可用时立即回滚：

1. 停止租赁新计划，等待或取消当前 TLS 计划，保留 checkpoint。
2. 恢复备份的环境项：`VPSAGG_PROVIDER_TRANSPORT_MODE=overlay`，
   `VPSAGG_OVERLAY_HOST=100.96.0.6`，移除 `VPSAGG_PROVIDER_ENDPOINT`，保持
   `parallelism=1`。
3. 重启 data-plane，确认 Provider listener 重新由托管 tailscaled 地址持有，并等待新
   runtime status ACK 显示 `provider_status=healthy`；随后让 supervisor 完成第一次 Overlay
   inventory sync，最后读取 `provider_verified_up=true`。
4. 用 1 MiB 和 16 MiB canary 验证旧路径后再恢复任务。不要在失败时启用公网 HTTP、
   静态 token 或匿名 Provider。
5. 保留 Relay、证书和隧道配置但停止服务，直至根因和证据完成；DNS 删除另开变更单。

旧计划持久化了创建时的 endpoint authority。切换和回滚前都应 drain 或取消旧计划，
不能假设修改 inventory 会改写已经签发的计划。

## 8. 后续迭代

- 控制面的受审计 path policy、HTTPS fallback 优先级和 circuit breaker 已在本轮实现；
  仍需随新 bundle 灰度并用真实链路报告证明，不能把代码完成写成生产已生效。
- supervisor 原生发布多个 TLS endpoint，取代逐 inventory PATCH。
- 将 endpoint 成功率、TLS/LocalAPI 握手、TTFB、吞吐 EWMA、超时和熔断状态按
  transport 分维度持久化并纳入自动双 endpoint 调度；禁止用小文件 RTT 推算 1 GiB
  速率。
- 只有在证书生命周期和客户端身份绑定闭环后再引入数据 mTLS。
- 直连恢复后保留 TLS 路径为独立故障域，而不是删除已经验收的替代链路。
