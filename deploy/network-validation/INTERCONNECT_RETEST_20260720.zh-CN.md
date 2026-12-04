# 三地 Overlay 六向重新实测（2026-07-20）

## 结论

日本、香港、美国三台真实 VPS 已完成六个方向重新实测。六项任务全部执行成功，合计
`30/30` 个 ICMP 回包，所有方向均为 `0%` 丢包。路径选择符合各端 UDP/NAT 条件：

- 日本与美国两端 `UDP=true`，双向均自动建立 direct；
- 香港端 `UDP=false`，日本↔香港、香港↔美国四个方向均自动走公共 DERP；
- 没有修改路由、ACL、防火墙或 Headscale 配置，没有重启任何节点。

## 实测结果

| 源 | 目的 | 路径 | Tailscale 稳定 RTT | ICMP 5 包 | 任务 ID |
| --- | --- | --- | ---: | --- | --- |
| 日本 `100.96.0.1` | 香港 `100.96.0.2` | DERP(hkg) | 54–73 ms | 0% 丢包，平均 206.5 ms | `rex_32c6c878fbfa45d5` |
| 香港 `100.96.0.2` | 日本 `100.96.0.1` | DERP(tok) | 54–70 ms | 0% 丢包，平均 104.7 ms | `rex_eb44324e83204199` |
| 日本 `100.96.0.1` | 美国 `100.96.0.5` | direct | 109 ms | 0% 丢包，平均 109.1 ms | `rex_2be9895da89848b7` |
| 美国 `100.96.0.5` | 日本 `100.96.0.1` | direct | 109–111 ms | 0% 丢包，平均 131.6 ms | `rex_1e06a168ce4b47ab` |
| 香港 `100.96.0.2` | 美国 `100.96.0.5` | DERP(lax) | 149–154 ms | 0% 丢包，平均 189.4 ms | `rex_97e524ef8f554f24` |
| 美国 `100.96.0.5` | 香港 `100.96.0.2` | DERP(hkg) | 148–198 ms | 0% 丢包，平均 165.0 ms | `rex_11a95e765e974908` |

“稳定 RTT”排除了初次 DERP 建链或偶发排队的明显尖峰。香港→美国的 Tailscale 响应中出现
一次 `1.512s` 和一次 `588ms`，随后回落到 `149–154ms`；虽然没有丢包，但公共 Relay 抖动
明显，是部署自建 Relay 的直接依据。

## 端点状态

| 节点 | UDP | IPv4 | IPv6 | NAT 映射是否随目的变化 | 首选公共 DERP |
| --- | --- | --- | --- | --- | --- |
| 日本 | true | true | false | false | Tokyo |
| 香港 | false | true | false | 无可用映射 | Hong Kong |
| 美国 | true | true | false | false | Los Angeles |

报告不保存 direct 公网 endpoint、NodeKey、MachineKey、DiscoKey、Token 或其他凭据。完整原始
输出仅存在于控制面的受审计任务结果中，报告中的公网端点已脱敏。

## 测试通道

历史 canary 没有完成 `network_identities` 绑定，标准主动探针继续正确地拒绝按名称/IP猜测身份。
本轮使用新加入的 bootstrap 诊断端点：管理员只能指定已登记源节点和 Overlay 私网目标，服务端
生成固定的只读 `tailscale ping`、ICMP 和 `netcheck` 命令；接口不接受任意 shell，仍要求
`network:write`，每项任务和结果均进入现有审计链。

这个 bootstrap 通道用于重新实测和迁移过渡，不替代正式的一次性 enrollment/binding。正式
时序数据、MTU 和历史路径解释仍应在三台节点完成密码学身份绑定后由标准主动探针采集。
