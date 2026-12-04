# 首批 VPS 真实组网结果（2026-07-19）

## 结论

首批真实 VPS 已经组成可用的 Headscale/Tailscale Overlay。实机证明了三种行为：

1. 日本与美国两端 UDP 可用时，自动建立公网点对点连接；
2. 香港或控制 VPS 的 UDP 被上游 NAT 阻断时，自动使用公共 DERP；
3. 对同一组美国、日本节点临时阻断 UDP 后，路径从 direct 切到东京 DERP；移除规则后自动回到 direct。

这证明基础数据面会根据实际连通性选择路径。它还不是最终企业网络：正式域名、自建六 Relay、
双站点恢复、PITR 和 10k 容量门禁仍需后续实机完成。

## 实测数据

| 源 | 目的 | 条件 | 路径 | 典型 RTT |
| --- | --- | --- | --- | --- |
| 日本 `100.96.0.1` | 美国 `100.96.0.5` | UDP 正常 | direct（公网 endpoint 已脱敏） | 114 ms |
| 美国 `100.96.0.5` | 日本 `100.96.0.1` | UDP 正常 | direct（公网 endpoint 已脱敏） | 109 ms |
| 日本 `100.96.0.1` | 香港 `100.96.0.2` | 香港 UDP 不可用 | DERP(hkg) | 53 ms |
| 香港 `100.96.0.2` | 日本 `100.96.0.1` | 香港 UDP 不可用 | DERP(tok) | 53 ms |
| 美国 `100.96.0.5` | 日本 `100.96.0.1` | 临时只阻断两端 UDP | DERP(tok) | 105 ms |
| 美国 `100.96.0.5` | 日本 `100.96.0.1` | 删除临时规则 | direct | 109 ms |

故障注入任务为 `rex_6938044b13644782`。任务结束后的 `INPUT`、`OUTPUT` 临时规则检查均为
不存在。完整脱敏数据在 `canary-20260719.json`。

## 当前部署

- Headscale `v0.29.2`，镜像固定到 OCI digest，容器只以只读根文件系统运行；数据单独落在 volume。
- 四个节点均运行 Tailscale `1.98.9`：控制 VPS、日本、香港和美国。
- ACL 默认拒绝；canary 节点仍归 `operator@`，只开放 ICMP 和 22/443/18080。
- 控制入口暂为 `n.fogidc.com:8443`。目标节点通过 hosts 直达源站，未经过 Cloudflare。
- `8443` 的 Nginx vhost 只允许本机和三台远端 VPS 的固定公网地址。

## 已知问题

- 正式入口必须改为 DNS-only 的 `mesh.fogidc.com:443`。Cloudflare Proxy/Tunnel 不支持
  Headscale 所需的 POST 协议升级，临时 `8443 + hosts` 方案不能扩大到普通设备。
- 当前 Relay 是 Tailscale 公共 DERP，不是规划中的三个区域、每区两个自建 Relay。
- 日本 VPS 原有 `linux-image-5.15.0-185-generic` 半配置状态，`depmod` 读取若干模块时出现
  I/O 错误。当前运行内核为 `5.15.0-164-generic`，Tailscale、`/dev/net/tun` 和 Overlay
  均正常，但必须在重启或内核升级前单独修复磁盘/包状态。
- 本报告是小规模 canary 事实记录，不冒充企业验收签名报告。
