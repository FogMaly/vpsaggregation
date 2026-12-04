# Overlay 互联复验结果（2026-07-20）

## 结论

控制 VPS 与日本、香港、美国三台 canary 的真实 Overlay 数据面均可达，10 包 ICMP 测试均为
`0%` 丢包，三台的 Overlay TCP/22 均可建立连接。Headscale `v0.29.2` 和四台节点均在线。

本轮不能声称重新证明日本、香港、美国三端之间的双向 direct/DERP 自动选择：这些节点当初
通过临时 canary 流程入网，Headscale 有节点，但控制面 `network_identities` 表没有对应的
密码学绑定。预算探针因此按设计以 `409 both nodes require active Headscale identities` 拒绝，
没有根据主机名或 IP 猜测身份。2026-07-19 的 direct/relay/direct 故障注入证据仍有效，但不
冒充本轮新证据。

## 当前状态

- 控制面 `/ready`：ready；数据库、Redis、审计投递均为 up。
- Headscale 容器：healthy；版本 `v0.29.2`。
- Headscale 节点：日本 `100.96.0.1`、香港 `100.96.0.2`、控制 VPS `100.96.0.4`、
  美国 `100.96.0.5`，`4/4 online`。
- 控制 VPS `tailscale netcheck`：`UDP=false`，最近 DERP 为香港；因此本轮从控制 VPS
  发出的三条连接全部稳定走 DERP，这是当前 NAT 条件下的预期行为。
- 没有修改 ACL、路由、Headscale 配置或远端防火墙；没有重启日本节点。

## 实测数据

| 源 | 目的 | Tailscale 路径 | 稳定 RTT | ICMP 10 包 | Overlay TCP |
| --- | --- | --- | ---: | --- | --- |
| 控制 `100.96.0.4` | 日本 `100.96.0.1` | DERP(tok) | 50–54 ms | 0% 丢包，平均 81.2 ms | 22 open；443/18080 closed |
| 控制 `100.96.0.4` | 香港 `100.96.0.2` | DERP(hkg) | 11–13 ms | 0% 丢包，平均 34.7 ms | 22 open；443/18080 closed |
| 控制 `100.96.0.4` | 美国 `100.96.0.5` | DERP(lax) | 149–150 ms | 0% 丢包，平均 249.4 ms | 22/443 open；18080 closed |

平均 ICMP 被首包/偶发 DERP 抖动抬高；稳定 RTT 取连续 Tailscale disco ping 的后续响应。
TCP `closed` 只表示目标没有监听或防火墙拒绝该端口，不表示 Overlay 断开。

## 发现的问题

1. `network_identities` 为空，主动探针无法安全解析 Agent 节点与 Headscale provider node。
2. 三台远端 VPS 的 TCP/22 可达，但当前控制 VPS 没有可用的免密 SSH 身份；普通 SSH
   返回 permission denied，不能用 SSH 代替 Agent 双向探针。
3. 控制 VPS 自身没有 UDP 出口，所有对端都必须经公共 DERP；这不影响可达性，但增加延迟，
   也还没有使用规划中的六个自建 Relay。

## 正确的后续动作

使用一次性 enrollment/binding 流程重新证明三台 canary 的 provider node 身份，不能直接按
主机名或现有 Overlay IP 回填数据库。绑定完成后立即运行六个方向的 `ping_netcheck`：

- 日本 ↔ 香港
- 日本 ↔ 美国
- 香港 ↔ 美国

每个方向采集 5 次 ping、`netcheck`、1200/1280/1360 MTU、路径序列、丢包和 RTT，再与
2026-07-19 的 direct/relay 基线比较。
