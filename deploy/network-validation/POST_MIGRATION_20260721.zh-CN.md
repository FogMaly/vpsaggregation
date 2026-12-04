# 生产迁移与 Overlay 复验记录（2026-07-21）

## 结论

控制面已从 Alembic `20260719_0030` 升级到 `20260721_0036`，API、审计 sink 和前端均已
恢复运行。迁移前后控制面节点数保持 24，Headscale 节点清单保持 5 台，没有重装或删除
任何现有节点。

## 数据库证据

- 迁移前备份：`/var/backups/vpsaggregation/control-plane-20260721T201903Z-pre-0034.dump`
- 备份权限：`0600`；`pg_restore --list` 可读，条目 830 个。
- 单所有者迁移前备份：`/var/backups/vpsaggregation/control-plane-20260721T211714Z-pre-0035.dump`，
  权限 `0600`；`pg_restore --list` 可读，条目 874 个。
- 登录状态迁移前备份：`/var/backups/vpsaggregation/control-plane-20260721T220007Z-pre-0036.dump`，
  权限 `0600`；`pg_restore --list` 可读，条目 874 个。
- 迁移后 revision：`20260721_0036`。
- `alembic check`：无新升级操作。
- ORM schema 检查：`schema_matches_metadata`。
- 迁移后节点行数：24；新设备接入表和 bootstrap outbox 均为空。
- 审计触发器：5 个 `ENABLE ALWAYS` 触发器存在。

## 服务验收

- `https://vps.fogidc.com/health`：HTTP 200。
- `/ready`：`ready`；数据库、审计投递、Redis 均为 up。
- 审计链：valid；迁移和重启产生的 outbox 已归零，dead-letter 为 0。
- API OpenAPI（本机监听端口）：285 个路径；设备接入、IAM、Agent v2 和网络路由路径均存在。
- 浏览器检查：访问接入页和账号协作页均通过。
- Headscale：v0.29.2；5 台节点清单和地址未变化。
- enrollment owner：已切换到专用 Headscale 用户 UID 2（`tag-admin`），旧节点仍归旧用户
  所有，未做批量迁移。

## Overlay 互联复验

| 源 | 目的 | 结果 |
| --- | --- | --- |
| 控制 `100.96.0.4` | 香港 `100.96.0.2` | ICMP 3/3，0% 丢包；Tailscale DERP(hkg)，约 6 ms |
| 控制 `100.96.0.4` | 美国 `100.96.0.5` | ICMP 3/3，0% 丢包；Tailscale DERP(lax)，约 152 ms |
| 控制 `100.96.0.4` | 域名 canary `100.96.0.3` | 本机 Overlay 路径直连，约 1 ms |

控制 VPS `tailscale netcheck` 仍显示 `UDP=false`，所以本轮不能声称公网 direct path 已证明；
当前 relay 选择稳定且数据面可达。下一步在各 VPS 云防火墙放行 UDP 41641，或部署自有 DERP
后再复测 direct/relay 切换和 MTU 时序。

## 唯一所有者审批模式

生产数据库只有一个启用的 `platform_admin`，且 MFA 已开启。生产通过显式配置启用
`single_owner`：只有这个本地浏览器账号能以 MFA + 最近 step-up 创建本人确认，随后再执行
精确绑定的高危操作。API Key 实测只能读取模式，创建设备票据返回 403；它不能冒充所有者。
每条新确认都会持久化 `approval_mode=single_owner`、认证 actor、payload hash、批准和执行时间；
历史 `independent` 审批继续按原四眼规则处理，不会随配置切换自动放行。

下一步可以直接做真实接入 canary（ticket、claim、本人确认、quarantine PAK、ACK、身份绑定、
tag 提升、撤销/read-back），不再等待第二管理员。

## 登录状态改造

已实际对照本机 New API 当前源码与 `https://c.fogidc.com/sign-in`。控制面采用其“服务端会话、
权威 self 资料、独立 2FA 步骤、账号菜单和敏感操作近期验证”的状态分层，但不复制其把用户
资料写入 localStorage 的实现。密码正确后只签发五分钟一次性挑战；MFA 成功前浏览器没有管理员
Token。挑战只在数据库保存 SHA-256 摘要，失败五次或消费后失效。顶栏账号菜单展示唯一所有者、
MFA、step-up 与会话到期时间，退出登录需要明确确认。
