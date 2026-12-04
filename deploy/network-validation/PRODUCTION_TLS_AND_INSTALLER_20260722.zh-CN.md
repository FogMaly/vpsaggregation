# 2026-07-22 生产控制链、依赖 TLS 与正式安装器验收

## 线上结果

- 控制面运行版本：`20260722.0044.1`，schema `20260722_0044`。
- `https://vps.fogidc.com/health` 与 `/ready` 为 200；数据库、Redis、Headscale 和审计检查均为 `up`，后台 Worker 无错误。
- PostgreSQL 与 Redis 仍只发布到宿主 `127.0.0.1`。PostgreSQL 最低 TLS 1.2，现场观测 10 条 TLS 客户端、0 条明文客户端；HBA 显式拒绝 `hostnossl`。Redis `port=0`、`tls-port=6379`。
- 正确 CA 和主机名连接成功；PostgreSQL/Redis 明文连接、错误 CA 连接均已实际确认失败。
- PostgreSQL、Redis 使用固定镜像 digest、只读根文件系统；Redis 以 UID/GID `999:1000` 运行。
- Cloudflare DNS mutation 自动对账 Worker 已运行。它先权威读回，必要时才幂等重放，并保留唯一 Owner 本人确认的手动恢复入口。
- Headscale v0.29.2 已从 file policy mode 切换到 database mode。切换前用 SQLite online backup 保存一致性副本；克隆库通过 configtest、policy check、set、direct read-back、`quick_check` 和 5 节点一致性演练。生产按“停服务、导入当前 ACL、权威读回、启动”的顺序切换，启动后仍为 5 节点、2 个内部命名空间，Headscale 与控制面的 policy read/check 均通过。

生产切换证据位于：

`/var/backups/vpsaggregation/dependency-tls-20260722T172720Z/production-tls-evidence.json`

同目录保存逻辑 dump、PostgreSQL/Redis 停机卷 tar、固定源码、校验和及停止的旧容器名称。旧容器保留，未删除任何 named volume。

0044 发布前备份位于：

`/var/backups/vpsaggregation/control-plane-pre-0044-20260722T201819Z/`

Headscale database policy 切换前备份位于：

`/var/backups/vpsaggregation/headscale-pre-database-20260722T203030Z/`

两份备份均通过 SHA-256；控制面 dump 也已由 PostgreSQL 15 `pg_restore --list` 实际读取。

## 正式网页安装器

隔离实验直接从真实 API 下载 `INSTALL_SCRIPT`，没有用测试 enrollment helper 代替。两台节点完成：

1. ticket claim、Owner TOTP/step-up 和 6 个精确审批；
2. 两枚不可复用、已消费的 quarantine PAK；
3. 真实 Headscale/tailscaled 入网、身份绑定与 heartbeat；
4. 正式 data-plane bundle 校验、UID 999 运行和两节点服务重启；
5. 33,554,569 字节正文中断恢复及完整 SHA-256；
6. 1.776 秒撤销，旧 ticket、claim、node token 和未过期 capability 全部拒绝；
7. WireGuard UDP 14,339 包，TCP/18080、正文哨兵和控制头明文均为 0。

证据：

`/var/tmp/vpsaggregation-evidence/formal-installer-20260722T201805Z-3963217-20047/formal-installer-e2e.json`

容器没有完整 systemd PID 1，因此用受限 shim 读取安装器真实生成的 unit，并真实降权、停止和重启进程。首台生产 VPS 仍需验证真正的 systemd/journald。

## 完整控制链与数据链复跑

数据库 TLS 适配完成后又独立复跑一次完整链：33,554,569 字节、完整 hash、1.610 秒撤销、WireGuard UDP 16,734 包，全部明文计数为 0。

证据：

`/var/tmp/vpsaggregation-evidence/full-chain-20260722T180902Z-3622265-25529/full-chain-e2e.json`

回归结果：控制面 `766 passed, 40 skipped`；独立 PostgreSQL 套件 `44 passed`；Agent `39 passed`；Agent v2 + 外部 Skill 定向 `32 passed`；前端 build、访问门禁、路由审批浏览器契约均通过。0044 发布后公网源码指纹与磁盘一致，12/12 Worker 运行且无错误；审计链、触发器覆盖、delivery、数据库 mutation 和路由权威租约均为健康状态。

## 当前生产边界

- 域名 `n.fogmaly.top`、Cloudflare Zone 凭据、TLS 和 Headscale 都可用，但网站期望状态仍为 `draft` revision 4；没有 DNS mutation 或 activation。正式变为 `active` 必须由唯一 Owner 本人完成 MFA/近期验证，系统不会代替 Owner 绕过门禁。
- 生产数据库有 24 条历史节点状态，但 Provider inventory 为 0；正式 enrollment、网络身份均为 0。Headscale 的 5 个历史节点不是本系统正式 enrollment 的验收替代品。
- 生产 Headscale 的策略存储与控制面发布能力现已接通；当前 ACL 已迁移并完成权威读回。第一次通过网站执行的策略变更仍需唯一 Owner 的 MFA/近期验证和精确审批，本次运维切换没有绕过门禁伪造该操作。
- 外部 Agent Skill 和 v2 JWT+mTLS/allowlist 服务端已实现并通过测试，但生产 v2 保持关闭；启用仍需要真实 workload issuer、mTLS gateway 和 Owner 配置。

下一步是由唯一 Owner 登录 `https://vps.fogidc.com/access`，创建第一台 Linux VPS 接入并在目标机器私密执行一次性命令。只在这个实机步骤完成后，才能把“首台生产 VPS 已并入内网”标记为完成。
