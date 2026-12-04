# n.fogmaly.top 域名 Canary 实测

时间：2026-07-21 UTC

## 结论

`n.fogmaly.top` 已成为 Headscale 新公开地址，并保留旧
`https://n.fogidc.com:8443` 作为迁移期回退入口。新旧入口同时可用，
现有节点没有因 Headscale 重启掉线。

## DNS 与 TLS

- Cloudflare Zone：`fogmaly.top`
- A 记录：`n.fogmaly.top -> 154.219.110.115`
- Cloudflare 代理：关闭，DNS only
- DNS 读回计划：`action=none`、`ready=true`
- 证书：Let's Encrypt ECDSA，SAN 为 `n.fogmaly.top`
- 证书有效期：2026-07-21 至 2026-10-19
- TLS 实测：TLS 1.3，证书与域名匹配

三个临时放行的公网探针均完成真实 SNI/TLS 请求，验证后已删除临时规则：

| 探针 | `/generate_204` | `/key?v=138` |
| --- | --- | --- |
| Frankfurt | 204 | 200 |
| Shiraz | 204 | 200 |
| Khmelnytskyi | 204 | 200 |

Check-Host 证据编号：

- `44ff1db4k1a1`：三地 `/generate_204`
- `44ff226ck745`：三地 Headscale `/key?v=138`

## Overlay Canary

使用独立 userspace Tailscale 状态和一次性 15 分钟注册密钥创建隔离节点，
没有修改原控制面节点的现有会话：

- 节点：`vpsagg-domain-canary`
- ControlURL：`https://n.fogmaly.top`
- Overlay 地址：`100.96.0.3`
- Headscale 状态：online
- 到美国节点 `100.96.0.5`：经 DERP(lax) 成功
- 到香港节点 `100.96.0.2`：经 DERP(hkg) 成功

Headscale 的 `server_url` 和控制面下发的登录地址随后切换为
`https://n.fogmaly.top`。重启后以下节点恢复在线：

- `vpsagg-control-canary`，仍使用旧入口
- `vpsagg-hk-canary`，仍使用旧入口
- `vpsagg-us-canary`，仍使用旧入口
- `vpsagg-domain-canary`，使用新入口

日本节点当时离线，且存在已知内核包风险，本次未触碰。

## 防火墙与续签

- 80 只在首次签发时临时开放，签发后已关闭。
- 443 仍执行来源白名单，没有向全公网开放旧控制台虚拟主机。
- 控制面公网出口 `154.219.110.115` 已加入运行规则和
  `/etc/iptables/rules.v4`。
- `/root/auto_cert_renewal.sh` 仅在新域名进入 15 天续签窗口时临时开放
  80，并通过退出清理删除临时规则。

## 尚未完成

- 数据库状态仍为 `draft`。在状态迁移接口和独立审批完成前，不伪报为
  `active`。
- 美国、香港和控制面原节点尚未重认证到新 ControlURL；旧入口继续保留。
- 未知公网来源仍不能连接 443。增加普通移动设备前，需要完成按 SNI 隔离旧
  Web 虚拟主机，之后才能安全开放 Headscale 443。
