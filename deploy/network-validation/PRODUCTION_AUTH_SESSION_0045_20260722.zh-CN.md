# 2026-07-22 管理员持久会话 0045 生产验收

## 上游参考与独立实现

- 会话行为核对 New API commit `1721144221ec5c94dd87891a7ae1bee228e7bb63`：15 分钟 Access、30 天绝对 Session、Refresh HMAC 轮换、30 秒上一代竞态窗口、数据库权威状态、跨标签页串行刷新和临时故障不误退出。
- New API 为 AGPL；VPSAggregation 只参考可复核的行为边界，代码为独立实现。
- VPSAggregation 保留更严格的约束：Access 与 Refresh 都只存在于 `__Host-`、Secure、HttpOnly、SameSite=Strict Cookie，浏览器 JavaScript 不接触 bearer。

## 已上线结果

- 控制面 release：`20260722.0045.1`。
- Alembic schema：`20260722_0045`。
- 生产 `/health` 为 healthy；`/ready` 的 PostgreSQL、Redis、Headscale、审计链、WORM delivery、数据库 mutation 和全部 Worker 为 ready/up。
- 生产只允许 `https://vps.fogidc.com` 作为带凭据管理 Origin；`https://n.fogidc.com` 的预检已实测不返回 allow-origin。

## 数据库迁移与备份

生产迁移前一致性备份：

`/var/backups/vpsaggregation/control-plane-pre-0045-20260722T214701Z/`

- `control-plane.dump`：318,369,858 bytes，权限 `0600`。
- `control-plane.dump.sha256`：权限 `0600`，`sha256sum -c` 通过。
- `pg_restore --list` 实际读取通过。
- 备份恢复到专用测试 PostgreSQL 后，从 0044 升到 0045；升级前后均为 1 个管理员、5 条历史 Session、2 条 Login Challenge，数量不变。
- 正式生产升级前后同样保持上述三类行数不变；重启后过期临时 Challenge 由 Cleanup Worker 正常清理，Session 安全证据保留。

## 自动化与并发验收

- 最终控制面全套：`781 passed, 44 skipped`，无失败；44 项均为未注入独立 PostgreSQL URL 时按安全门禁跳过的数据库测试。
- 新增持久会话端到端契约：`11 passed`，覆盖双 Cookie、秘密不回传、轮换、重放、随机伪造、版本撤销、旧 0044 Cookie 无感升级、绝对到期、设备列表和预算。
- 从空库完整迁移 0001→0045 后，独立 PostgreSQL 套件：`48 passed`。
- 真实 PostgreSQL 并发：10 个连接刷新只推进一次版本且得到同一确定性后继；16 个连接登录不突破 active/issuance 预算，无死锁。
- 生产副本升 0045 后再次执行 Session PostgreSQL 套件：`4 passed`。
- 前端 build 以及 login/access/domain/account/network-routes 浏览器契约均通过；额外验证并发 401 单飞、一次重放、403/503 不误退出和跨标签退出。

## 公网会话链实测

使用一条审计标记为 `release_probe` 的临时会话，经公网完成：

1. `/api/auth/session` 返回 200；
2. `/api/auth/refresh` 返回 200，并同时轮换 Access/Refresh；
3. 响应正文不含 Refresh 原文；
4. 两枚 Cookie 均为 Secure、HttpOnly、SameSite=Strict、Path=/；
5. `/api/auth/sessions` 返回当前设备、IP、UA、最后活动和绝对到期；
6. `/api/auth/logout` 返回 204；
7. Logout 后旧 Access 调用 `/api/auth/session` 返回 401；
8. 数据库状态为 revoked，原因 `logout`；
9. 合成 probe Session 已用带 principal/request ID 的审计事务清理，账号页面不残留测试设备。

真实账号安全页截图：

`/var/tmp/vpsaggregation-evidence/account-security-0045.png`

截图时 `document.cookie` 不含管理员 Cookie，localStorage/sessionStorage 没有管理员令牌键；“登录设备”与“当前设备”均实际可见。

## 审计异常与闭环

独立 release probe 进程最初没有加载 systemd 中的 WORM destinations，导致它自己的 6 条审计正文缺少 12 条 delivery outbox；审计链始终 valid，正文未修改、无 dead letter。系统按预期把 `/ready` 降为 503。

已对确认属于 `system:release_verifier` 的 6 条记录补齐 12 条唯一 delivery outbox，正常 Worker 完成投递；`missing_delivery_count` 回到 0，`/ready` 恢复 ready。这个过程证明断链/漏投递门禁真实生效，不是静态展示。

## 当前使用方式

- 唯一最高权限 Owner 保持为 `fogmaly`，没有创建第二管理员。
- 新登录默认建立最长 30 天的绝对设备会话；持续使用不会无限续期。
- 15 分钟 Access 到期后前端自动 Refresh；短暂断网、429、5xx 不清登录态。
- 旧 0044 Access Cookie 如仍有效，会在第一次 Refresh 时原子升级为 0045 双 Cookie；版本 2 Session 丢失 Refresh Cookie 后不会再次走升级桥。
- Owner 可在“账号安全 → 登录设备”逐台撤销或退出其他设备；当前设备不会在列表中提供误触撤销按钮。
