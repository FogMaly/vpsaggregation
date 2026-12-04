# 生产上线与节点固化结果

最近一次前端发布于 2026-11-30 14:42 UTC 执行。生产台账现有 18 条记录，17 台 Agent 心跳正常，群晖 SA6400 存储连接器健康。控制面运行于 `154.40.36.86`（`fs-us-sad-86`），公网入口为 `v.fogidc.com`。

公网入口于 2026-11-30 11:16 UTC 完成切流验收。`v.fogidc.com` 使用 Cloudflare DNS only `A` 记录及 Let's Encrypt 公开可信证书，由本机 `k` 脚本 `/home/web` 下的 Docker `nginx` 承载。旧 `vps.fogidc.com` vhost 和 Certbot lineage 已清理，原有 Agent 继续使用 `default.conf` 的专用 CA 入口。

## 控制面

- 后端、Worker 和前端已部署到 `/opt/vpsaggregation`。控制面与 Worker 的 systemd 服务均为 `active`、`enabled`。当前 Worker 启动了 8 个任务，复查未见错误。Overlay 停用期间已关闭依赖其节点清单的对账任务。
- 复用本机 `vpsaggregation-postgres` 和 `vpsaggregation-redis`。变更前的 PostgreSQL 备份位于 `/var/backups/vpsaggregation/pre-fs-us-sad-86-20261129T061940Z/postgres.dump`，`pg_restore --list` 与 SHA-256 校验通过。旧库 `control_plane` 保留。因旧监控记录与新台账有 IP 重叠，生产使用同一容器内的新库 `control_plane_finalshell`，迁移至 `20261016_0050`。
- Web 入口已无损切换至本机 `k` 脚本（Kejilion `v4.2.4`）管理的 `/home/web` Docker `nginx` 容器（`network_mode: host`，监听 TCP `80`/`443` 与 UDP `443` QUIC，宿主机 `nginx.service` 已停用并 `disabled`；切换前完整备份位于 `/var/backups/vpsaggregation/pre-k-cutover-20261129/`，离线与在线 `nginx -t` 均零告警通过）。`act.fogidc.com`、`cpa.fogidc.com`、`newapi`（`c.fogidc.com`）和 `tgms.fogidc.com` 已完整迁移至 `/home/web/conf.d/`，各站点 HTTP/HTTPS 响应码（`301/200` 与 `307/307`）及运行中业务容器与切换前一致。
- 公网 DNS（`1.1.1.1` / `8.8.8.8`）已将 `vps.fogidc.com`（`A` 记录，Cloudflare `proxied: false`）唯一解析至 `154.40.36.86`。已通过 Certbot Webroot（`/var/www/letsencrypt`）签发 `vps.fogidc.com` 公开证书（Subject `CN=vps.fogidc.com`，Issuer `Let's Encrypt YR1`，有效期 `2026-11-29` 至 `2027-02-27`），同步至 `/home/web/certs/vps.fogidc.com_{cert,key}.pem`，并由 `/usr/local/sbin/vpsaggregation-reload-k-nginx.sh` 统一在 `certbot.timer` 续期后热重载 Docker `nginx`。
- `/home/web/conf.d/` 按 SNI 拆分双入口：`vps.fogidc.com.conf` 使用 Let's Encrypt 证书对外提供浏览器可信 HTTPS（`https://vps.fogidc.com/`、`/health`、`/ready`、`/api/auth/status` 均返回 `200`）；`default.conf`（`154.40.36.86` 默认入口）保持专用 CA 证书 `/etc/vpsaggregation/tls/server.crt`（有效至 `2027-12-31`，无 SNI 直连 `/health` 与 `/ready` 均返回 `200`），切换后 13 台在线 Agent 全部刷新心跳并保持 `healthy`（零掉线）。
- 控制面 `/api/network-domain` 已启用受限自动化（`CP_NETWORK_DOMAIN_AUTOMATION_ENABLED=true`，`CP_NETWORK_DOMAIN_EXPECTED_TARGET_IPS=["154.40.36.86"]`），`vps.fogidc.com` 草稿（`revision: 2`，已同步非敏感状态至本地 `.local-dev.db`）的 `domain_syntax`、`dns_resolves`、`public_target`、`target_matches`、`tls_443` 预检项全部为 `pass`。
- 已于 `2026-11-30 03:50 UTC` 将正交 `traffic_mode`（`unlimited`/`metered`）× 节点分级（`L1–L4`）策略及 fail-closed 高优提级调度后端（`control-plane/app/core/node_tier_policy.py`、`provider_selection_service.py`、`transfer_service.py`）与新版前端构建产物（`frontend/dist`，入口 `index-PCA7VN5D.js`、`Nodes-DIvPMFBZ.js`、`Distributions-DsOrztph.js`、`nodeBenchmark-CPJuAUrh.js`）发布至生产 `/opt/vpsaggregation`。变更前备份位于 `/var/backups/vpsaggregation/pre-tier-policy-20261130/`（目录 `0700`、文件 `0600`）；前端采用目录内就地同步保持 `/opt/vpsaggregation/frontend/dist` 挂载 inode（`518429`，`0755`/`0644`）不变，未触碰 `/home/web/conf.d/*`、Docker `nginx` 配置、`/opt/vpsaggregation/.env`、群晖服务或任何既有节点 `tags`。3 个后端模块通过生产 venv `py_compile` 且与本地 SHA-256 一致；`vpsaggregation-control-plane.service` 与 `vpsaggregation-worker.service` 于 `2026-11-30 03:50:20 UTC` 平滑重启后均 `active (running)`（日志 0 错误）。公网 `https://vps.fogidc.com/`（`/`、`/health`、`/ready`、`/api/auth/status` 及新前端资源）全部返回 `200`，在线资源包确认包含 `traffic_mode` 与 `无限流量`；生产只读 Python 冒烟确认默认 `priority=0` 上限为 `L1` 并以 `tier_exceeds_task_level` 拒绝 `L3`、`priority=80` 放行 `L3`；只读数据库复核确认 `fs-cn-synology-sa6400` 数据面状态新鲜（`consumer_verified_up=true`）、`conn-fs-synology-sa6400` 保持 `enabled` + `healthy`、13/13 在线节点全部 `healthy`。
- 已于 `2026-11-30 08:03 UTC` 完成 macOS 锁屏风格登录页、控制面认证安全加固（防爆破 / 防侵入 / 防注入）及 Nginx 边缘防爆破加固的生产发布。变更前完整备份位于 `/var/backups/vpsaggregation/pre-macos-lockscreen-20261130/`（目录 `0700`、文件 `0600`、`root:root`，含 6 个既有后端文件、`frontend-dist.tar.gz` 及原 `vps.fogidc.com.conf`）；7 个后端模块（`core/admin_login_rate_limit.py`、`core/token_revocation.py`、`core/auth.py`、`models/admin.py`、`services/admin_auth_service.py`、`api/routes/auth.py`、`api/__init__.py`）远端与本地 SHA-256 全部一致并通过生产 venv `py_compile`；前端就地同步 53 个文件至 `/opt/vpsaggregation/frontend/dist`（入口 `index-DZoDoAqR.js`、`index-DnClzpPl.css`、`Login-DZWhDH94.js`、`Login-RPEDdTAm.css`），挂载目录 inode 保持 `518429`（`0755`/`0644`）不变。`/home/web/conf.d/vps.fogidc.com.conf` 新增 `vpsagg_auth` 限流区（`6r/m`、`burst=6 nodelay`、`429`）作用于 `^/api/auth/(login|login/password|initialize|change-password)$`、补齐 `X-Frame-Options: DENY`、CSP `frame-ancestors 'none'`、`location = /index.html` 的 `Cache-Control: no-store, no-cache, must-revalidate` 以及 `/docs` 与 `/openapi.json` 精确 `404`（未触碰邻站配置、`.env`、数据库行、节点 `tags` 或群晖服务）；`docker exec nginx nginx -t` 零错误零告警通过并热重载成功。`vpsaggregation-control-plane.service` 与 `vpsaggregation-worker.service` 于 `2026-11-30T08:03:16.960961Z` 平滑重启后均 `active (running)`（日志 0 `ERROR`/`Traceback`/`CRITICAL`）；公网 HTTPS 冒烟确认 `/health`、`/ready`、`/api/auth/status`（`initialized: true`、`username: null`）、`/`（引用 `index-DZoDoAqR.js` 且 `no-store`）及 `/assets/Login-DZWhDH94.js` 均返回 `200`，`/docs` 与 `/openapi.json` 返回 `404`。
- 已于 `2026-11-30 11:16 UTC` 完成公网域名由 `vps.fogidc.com` 向 `v.fogidc.com` 的生产切流与旧域名下线。变更前完整备份位于 `/var/backups/vpsaggregation/pre-v-fogidc-cutover-20261130/`（目录 `0700`、文件 `0600`、`root:root`，含原 `vps.fogidc.com.conf`、`vpsaggregation-reload-k-nginx.sh` 及加密归档的旧 Certbot 配置）。已通过 Certbot Webroot（`/var/www/letsencrypt`）签发 `v.fogidc.com` 公开可信证书（Subject/SAN `CN=v.fogidc.com`，Issuer `Let's Encrypt YR2`，有效期 `2026-11-30 10:11:26 UTC` 至 `2027-02-28 10:11:25 UTC`），同步至 `/home/web/certs/v.fogidc.com_{cert,key}.pem`，并更新 `/usr/local/sbin/vpsaggregation-reload-k-nginx.sh`（`bash -n` 与实测执行均通过）。`/home/web/conf.d/v.fogidc.com.conf` 完整继承所有安全加固规则（`vpsagg_auth` `6r/m` + `burst=6 nodelay` `429`、6 项安全响应头含 `X-Frame-Options: DENY` 与 CSP `frame-ancestors 'none'`、`location = /index.html` `no-store, no-cache, must-revalidate`、`/docs` 与 `/openapi.json` 精确 `404`），并对旧主机名 `vps.fogidc.com` 显式拒绝（HTTP `410` / 拒绝 TLS 握手，防止回落到 `default.conf`）；已移除 `/home/web/conf.d/vps.fogidc.com.conf`、旧 `/home/web/certs/vps.fogidc.com_*.pem` 并执行 `certbot delete --cert-name vps.fogidc.com --non-interactive` 清理旧续期 lineage，所有重载前 `docker exec nginx nginx -t` 均零错误零告警通过。`/opt/vpsaggregation/.env` 核查无 `vps.fogidc.com` 引用并保持原样；控制面 `/api/network-domain` 草稿已通过 `NetworkDomainService.save_draft` 更新为 `v.fogidc.com`（`cloudflare`，`revision: 3`），预检 `domain_syntax`、`dns_resolves`、`public_target`、`target_matches`、`tls_443` 五项全部 `pass`。公网实测 `https://v.fogidc.com/`（`200`、引用 `index-DZoDoAqR.js`、`no-store`、`X-Frame-Options: DENY`）、`/login`（`200`）、`/health`（`200`）、`/ready`（`200`）、`/api/auth/status`（`200`，`initialized: true`、`username: null`）、`/docs`（`404`）、`/openapi.json`（`404`）均符合预期；`default.conf`（`154.40.36.86` 专用 CA `/health` & `/ready` `200`）、12 个既有 Nginx 配置 mtime、前端目录 inode（`518429`，`0755`）、邻站（`act`/`cpa`/`c.fogidc.com` HTTPS `200`，`tgms` 源站 `307`）、systemd 服务（均 `active (running)`、0 错误）、13/13 在线 Agent（全部 `healthy`）及群晖 SA6400（`consumer_verified_up=true`、`conn-fs-synology-sa6400` `enabled` + `healthy`）均零回归。

## 台账与验收

- 按本机 FinalShell 复测结果在 `control_plane_finalshell` 中移除 10 条失效记录。8 条无法建立 SSH 连接，新加坡 ISIF 和美国 CC 优质的已保存凭据被拒绝。两批删除前的数据库备份位于 `/var/backups/vpsaggregation/pre-finalshell-reconcile-20261130T142457Z/` 和 `/var/backups/vpsaggregation/pre-finalshell-reconcile-20261130T143131Z/`。
- 现有 18 条节点记录。原有 13 台继续上报心跳，新接入的 `fs-hk-big-sad-103`、`fs-hk-big-sad-79`、`fs-hk-lite-lv4`、`fs-hk-rfc-huajuan` 均为 `healthy`。花卷的 Agent 单独使用 Python 3.9。荷兰 Delux（`fs-nl-delux`）因 SSH 主机密钥与 FinalShell 记录不一致，保留为 `down` 待核验。
- 14:42 UTC 以 `--skip-nodes` 发布前端，入口为 `index-zx7LHgXM.js` 和 `index-CpiYSizl.css`。远端 1,183 个文件与本地构建的 SHA-256 全部一致，Docker `nginx` 的前端挂载目录 inode 为 `518429`。发布前后 18 条节点配置的只读校验值一致。上一版入口已从 `/var/backups/vpsaggregation/pre-ui-nodes-sync-20261130T144242Z/frontend-dist-backup.tar.gz` 读回校验。

### 首次上线验收

- 去重后共 24 台、7 台 CN。厦门群晖 SA6400 是唯一存储节点（`storage,nas,consumer`），其余 23 台均为数据节点。四池成员数分别为欧美出口 6、亚太出口 5、境内中继 1、群晖存储 1。
- 管理员 `admin` 登录和会话验证均返回 `200`。7 台 CN 节点逐一尝试加入出口池，全部返回 `409`。数据库核对确认 CN 无已启用的出口能力，数据节点无已启用的存储或计算能力。
- 24 台节点中 13 台为 `healthy`（12 台 Linux 数据节点和 1 台群晖存储节点），其余 11 台为 `down`。在线 Agent 均直连控制面 IP 并校验 TLS。群晖已收到 15 次真实采样。
- 在线节点为 `fs-cn-ct-189`、`fs-cn-synology-sa6400`、`fs-jp-aki-1g`、`fs-jp-rfc-19`、`fs-jp-rfc-20`、`fs-kr-seoul-bgp`、`fs-uk-velox-amd`、`fs-uk-velox-unlim`、`fs-us-2c2g-15`、`fs-us-ccr-1111`、`fs-us-sad-33`、`fs-us-sad-86`、`fs-vn-200m`。

## 群晖存储

- 已创建 `/volume1/fognas` 及 `received`、`state`、`work` 子目录，业务目录权限为 `0700`。NAS Agent 使用 `/volume1` 采集磁盘状态，调用 DSM 套件内的 Tailscale 二进制，保持 `CN`、`storage,nas,consumer` 及 `verify_tls: true`。
- 群晖 Agent、接收 Worker、HTTPS WebDAV 和反向 SSH 隧道均为 `active`、`enabled`。运行链路由群晖直接发起，Windows 只用于运维接入。
- WebDAV 与 SSH 反向监听均绑定 `127.0.0.1:18443`。控制面的专用代理只允许本机回环入站。从群晖侧探测确认公网 IP 的两个存储端口均不可达。连接器凭据在控制面加密存储。
- `conn-fs-synology-sa6400` 为 `enabled`、`healthy`，`verify_tls` 为 `true`。实际 WebDAV 探测返回 `200`，64 KiB 测试对象通过写入、断点读回、SHA-256 核验及删除校验。

- 群晖接收 Worker（`direct_https` 数据面）已于 `2026-11-29 19:10 UTC` 完成生产激活（控制面启用 `CP_DATA_PLANE_DIRECT_HTTPS_ENABLED=true`，变更前备份位于控制面 `/var/backups/vpsaggregation/pre-synology-dp-fix-20261130/` 及群晖 `/var/backups/vpsaggregation-nas/pre-synology-dp-fix-20261130/app/`）。重启仅限 `vpsaggregation-nas-consumer.service`，其余 3 项群晖服务、DSM Tailscale（`100.120.115.91`）、`consumer.env` 及 `/volume1/fognas/{received,state,work}`（`0700`）均保持原样无损。实测 `vpsaggregation-nas-consumer.service` 重启后日志零 `409`/`503` 错误，`control_plane_finalshell.node_data_plane_status` 中 `fs-cn-synology-sa6400` 实时记录为 `reported_up=true`、`consumer_status='healthy'`、`consumer_verified_up=true`，鉴权访问 `GET /api/transfers/plans?consumer_id=fs-cn-synology-sa6400&status=claimable` 返回 `HTTP 200 []`；已验证的 WebDAV 存储路径继续独立可用。

## 海外 Provider 与群晖多源传输

- 2026-11-30 为 15 台在线海外节点部署 `fognas-provider.service` 与 `fognas-provider-tls.service`。HTTP Range 服务监听 `127.0.0.1:18180`，TLS 入口使用 TCP `18444` 和各节点 IP SAN 证书。Provider 仅扫描 `/srv/fognas-provider`。15 台控制面状态均为 `provider_status=healthy`、`provider_verified_up=true`，群晖到 15 个 TLS 入口均通过证书校验，且无令牌访问返回 `401`。
- 四台香港节点加入 `pool-fs-asia-egress` 并取得数据发送资格，沿用各自优先级。控制面变更前备份为 `/var/backups/vpsaggregation/pre-provider-pools-20261130T151636Z/control_plane_finalshell.dump`。生产台账共 18 条，境内中继、群晖和离线的荷兰 Delux 不参与 Provider 上线。
- 本机 Tailscale 重新连接后恢复群晖 SSH，IPv4、IPv6 握手与管理员登录均通过。群晖 Consumer 使用原有系统 CA 和新增 Provider CA 组成的独立证书包。接收端配置备份位于 `/var/backups/vpsaggregation-nas/pre-provider-ca-20261130T153444Z/`。
- 首轮任务 `req_8a9622cb3bb84a28` / `plan_a1f911df9676407e` 按优先级 `0`、20 个 4 MiB 分块调度。日本 `fs-jp-rfc-19` 因时钟慢约 49 秒拒绝探测令牌，调度回退后由 `fs-hk-big-sad-103` 发送 14 块、`fs-hk-big-sad-79` 发送 6 块。群晖在 256.538 秒内接收并合并 83,886,080 字节，报告与群晖落盘文件的 SHA-256 均为 `c8bd429a7d767d2da9b430c8d3b41568fbcd14d855754cfd247d6708a97ec46c`。
- 日本 RFC .19 和 .20 启用 Chrony 并完成 NTP 同步。第二轮 `req_e1956afd99294ca7` / `plan_982a13c4a8da4894` 于 15:52:28 UTC 完成。三台 `L1`、`priority=0` 的普通节点分别直连发送 7 块（香港 `.103`）、6 块（香港 `.79`）和 7 块（日本 RFC `.19`），共 20 块。计划并发度为 3，经历一次重试，复用 15 个已校验分块并恢复 524,288 字节已校验区间。群晖重新落盘 83,886,080 字节，整文件 SHA-256 与首轮及三台源节点一致。

## 普通节点自动并发发布

- 2026-11-30 16:42 UTC 发布自动并发后端。生产 `CP_TRANSFER_MAX_PROVIDERS` 与 `CP_TRANSFER_MAX_PARALLELISM` 的有效值均为 `0`，按通过准入的节点、可校验分块和链路配额自动调度。新版协议边界为 256，生产群晖接收端本次沿用原版本。6 个模块的 SHA-256 和 `py_compile` 校验通过，控制面与 Worker 为 `active`，`/ready` 返回 `200`。回滚备份位于 `/var/backups/vpsaggregation/pre-unlimited-conc-20261130T164158Z/`。
- Linux 回归通过 154 项，覆盖规划、链路配额、Provider 调度、节点分级、Consumer 和直连 HTTPS。新增回归验证清单中的可校验分块数少于节点数时，每个入选 Provider 都获得分块。
- 2026-12-01 01:16:55 CST，`req_99047e76729e4676` / `plan_4711ffd1b75747c1` 完成。10 台 `L1`、`priority=0` 的在线海外普通 Provider 全部实际发送，计划并发度 10，TLS 会话日志中观测到 10 台同时传输。群晖校验并合并 32 个 8 MiB 分块，实收 268,435,456 字节。群晖报告耗时 650.586 秒、平均 3.3008 Mbit/s，计划领取一次。群晖落盘文件独立复算与原文件 SHA-256 一致，为 `0794782c69dcf79c52ad36adf920a3bcd028eb123b39224145f7a7b174bc2c5e`。群晖生产 Consumer 的并发和 Provider 数上限仍为 64。控制面分块进度集中在任务尾段更新，页面 LED 的逐块实时表现未验收。

## Provider 网络调优与 HTTPS 冷启动并发

- 2026-12-01 02:10 CST，15 台海外 Provider 已启用 `bbr`、`fq` 和 `tcp_slow_start_after_idle=0`，并确认 Provider 与 TLS 服务运行。复核时 15 台均通过控制面的数据面验证。生产台账 18 台、在线 17 台，群晖接收端验证通过，荷兰 Delux 离线。节点变更前的 TCP 参数和网卡队列保存在各自的 `/var/backups/fognas-provider-tcp.*`，种子节点 `fs-us-sad-33` 的备份为 `/var/backups/fognas-provider-tcp.wq7AbTq5/`。
- 控制面上线 `CP_TRANSFER_HTTPS_COLD_START_PARALLELISM`，实测冷启动 HTTPS 链路并发配额为 `4`。3 个后端模块通过 SHA-256 和 `py_compile` 校验，控制面与 Worker 为 `active`，`/ready` 返回 `200`。本地 106 项相关回归通过。生产代码备份位于 `/var/backups/vpsaggregation/pre-unlimited-conc-20261130T180631Z/`。
- 群晖从 `fs-us-sad-33` 的 `pikpak-10.zip` 顺序读取相同的 3 段 1 MiB HTTPS Range。变更前用时 6.364 秒，变更后用时 4.927 秒，对应约 3.95 和 5.11 Mbit/s，三段 SHA-256 一致。变更后的四路并发读取共 4 MiB，用时 2.576 秒，约 13.03 Mbit/s。此次小样本只覆盖群晖到种子节点的 HTTPS Range 读取，整包回传和多节点调度尚未用这份 ZIP 验收。

## Provider 长连接与动态分块调度

- 2026-12-01 14:06 CST，种子节点 `fs-us-sad-33` 上线 HTTP/1.1 长连接版 `provider_server.py`（SHA-256 `c0dc461e…5c77`）。`fognas-provider.service` 与 `fognas-provider-tls.service` 为 `active`，本机 `18180` 与公网 TLS `18444` 均以 `HTTP/1.1` 应答，无令牌访问仍返回 `401` 并关闭连接。重启后 Provider 先同步清单再监听，约 15 秒不可用。回滚备份为 `/var/backups/fognas-provider-keepalive-20261201T060613Z/provider_server.py`。
- 2026-12-01 14:49 CST，控制面完成 6 个模块的差异预览、SHA-256 校验、编译和发布。服务与 Worker 均为 `active`，`/ready` 和公开 `/health` 返回 `200`。控制面回滚备份为 `/var/backups/vpsaggregation/pre-dynamic-chunks-20261201T064721Z/`。
- 2026-12-01 14:51 CST，群晖在接收队列空闲时更新 `/volume1/fognas/app/app/agent/consumer_downloader.py`。线上服务的 Python `3.9.22` 完成编译和导入检查，Consumer 为 `active`，控制面复核 `consumer_verified_up=true`。回滚备份为 `/var/backups/vpsaggregation-nas/pre-dynamic-chunks-20261201T065118Z/`。
- 其余 14 台 Provider 逐台升级。每台重启后在公网 TLS 入口验证 `HTTP/1.1 401`，确认 `provider_verified_up=true` 后再升级下一台。种子节点复核已是新版。升级备份保存在各机的 `/var/backups/fognas-provider-keepalive-*/`，节点与具体目录对应关系见本次操作日志。
- 2026-12-01 14:57 CST，`v.fogidc.com` 前端通过 `--skip-nodes` 发布。`frontend/dist` 的 Docker 挂载 inode 为 `518429`，同步前后一致。首页、健康检查和认证状态均返回 `200`。公开 `/routes` 引用新版 JS，下载后的 SHA-256 与本地构建一致。前端备份为 `/var/backups/vpsaggregation/pre-ui-nodes-sync-20261201T065709Z/frontend-dist-backup.tar.gz`。
- 回归测试通过 52 项，包含 Linux 下的动态分块调度，以及控制面的 HTTPS 数据面、分块重新分配、SSE 节流、链路配额与进度更新。
- 群晖以同一条 TLS 连接从 `fs-us-sad-33` 顺序读取 `pikpak-10.zip` 的两个 1 MiB 区间，两次均返回 `HTTP/1.1 206`，内容 SHA-256 与此前测得的区间哈希一致。
- 整文件验收采用 `priority=0`。将 `pikpak-10.zip` 从 `fs-us-sad-33` 复制到 `fs-us-sad-86` 和 `fs-us-ccr-1111`，两台以 Provider 服务账号独立复算 SHA-256，并上报 3,101,530,620 字节的完整副本。三台均可调度后，结束了两个香港备选节点的副本复制，并清理未发布的暂存文件。
- 任务 `req_4aa5e028587c44b4` / `plan_2f51f11944f940c6` 由三台普通 Provider 各分配 4 路，计划总并发 `12`，共 93 个可独立校验的分块。群晖每秒统计公网 TLS 端口 `18444` 的已建立连接，60 次采样中有 58 次三台同时各 4 路。计划仍在运行时，控制面已收到多批分块完成记录。
- 2026-12-01 15:09:30 CST，计划完成。群晖接收并合并 **3,101,530,620 字节**，接收端报告耗时 **289.641 秒**、平均 **85.6655 Mbit/s**。实际完成分块数为 `fs-us-sad-86` 43 块、`fs-us-sad-33` 37 块、`fs-us-ccr-1111` 13 块。接收端报告动态重新分配 53 块、发起对冲 3 次并胜出 1 次。
- 群晖落盘文件为 `/volume1/fognas/received/sha256_ed4d2074fa6750e436ba41f847ec685e3e9e1b5df1ecca200f14f0a1bb915c09`，权限 `0600`。在群晖上独立运行 `sha256sum` 的结果与种子和两份海外副本一致，为 `ed4d2074fa6750e436ba41f847ec685e3e9e1b5df1ecca200f14f0a1bb915c09`。复核时生产台账 18 台、在线 17 台，15 台 Provider 和群晖 Consumer 均通过数据面验证。

## 2026-12-02 桌面上传中转与群晖接收发布

- `v.fogidc.com` 上线桌面上传、公共 Provider CA 下载、计划文件名与送达后清理。Nginx 仅针对桌面上传和中转读取路径调整，完成 `nginx -t` 和热重载。上传路径单次请求上限 `32m`，上传与读取代理超时 `600s`。上传暂存使用 `/var/lib/vpsaggregation/desktop-uploads`，由 `vpsaggregation` 服务账号独占，配置总额度 20 GiB、磁盘保留 15 GiB。控制面与 Worker 为 `active`，公开 `/ready` 返回 `200`。
- 控制面与 Nginx 备份为 `/var/backups/vpsaggregation/pre-desktop-relay-20261201T165320Z/`，传输 API 模块备份为 `/var/backups/vpsaggregation/pre-desktop-transfer-api-20261201T165553Z/`。资源池 `pool-desktop-upload-relay` 为启用的 `storage` 池，中转服务节点 `fs-cp-upload-relay` 已通过自动纳管加入。
- 群晖在队列空闲时仅更新 `consumer_downloader.py`。Python 3.9.22 预演、导入与重启通过，接收端为 `active` 且控制面验证通过。`VPSAGG_PRESERVE_FILENAME` 默认关闭。备份为 `/var/backups/vpsaggregation-nas/pre-dynamic-chunks-20261201T165402Z/`。
- 15 台海外 VPS 逐台核验 Provider 文件 SHA-256、Provider 与 TLS 服务状态，以及 TLS 入口的 `HTTP/1.1 401`。均为现行 Provider 版本，本次未重启这些发送服务。境内节点 `fs-cn-ct-189` 心跳健康，荷兰 `fs-nl-delux` 离线。
- 生产任务 `req_49811d61c2254241` / `plan_4693c54be8914d55` 使用现有节点凭据通过公网提交两个分片（3 MiB 和 271 字节）。群晖收到 `Range 206` 并完成合并，SHA-256 独立复算为 `0c2eab629aa40939c00f18dcbbc9eae4b2c9266873de883365e24326635d3977`。结果按哈希命名落盘，权限 `0600`。中转数据已自动删除，库存标记为 `delivered_cleanup`。
- 干净环境相关测试 38 项通过，桌面端类型检查和 6 项测试通过。额外的转发权限测试中，1 个用例仍按旧的细粒度管理员权限模型断言；线上与本地既有 `rbac.py` 均为单管理员模型，本次未调整该模型。Windows 图形客户端未作为生产冒烟测试入口。

## 2026-12-02 桌面中转和群晖证书修复

- 控制面更新 `desktop.py`、`node_service.py` 与 `consumer_downloader.py`，更新前检查无待处理或运行中的传输。控制面和 Worker 重启后为 `active`，公网 `/ready` 返回 `200`，三个模块的线上 SHA-256 与发布包一致。Nginx 预演返回 `NGINX_ALREADY_CURRENT`。控制面回滚备份为 `/var/backups/vpsaggregation/pre-desktop-cp-20261201T174058Z/`。
- 群晖在空闲时更新 `consumer_downloader.py`，SHA-256 为 `fa2f458ed38ef901c526ba0bc40144b90312e2165e34501701507d0a6c6b1e13`。线上 Python 3.9.22 预演和导入检查通过，接收服务与控制面数据面验证均正常。回滚备份为 `/var/backups/vpsaggregation-nas/pre-dynamic-chunks-20261201T174148Z/`。
- 公网 API 冒烟任务 `req_7799846c38884f48` / `plan_1328a440ae924d09` 成功上传两个分片并经公网中转送达群晖，共 3,145,999 字节。群晖按哈希命名落盘，权限 `0600`，独立复算 SHA-256 为 `0de08e173e6fbccbaed5ebe9d9305fc19c3f6b9bfa032fe4fe09b5384f12aefd`，与上传源一致。中转文件自动清理，库存标记 `delivered_cleanup`。Windows 图形客户端本轮未做生产联调。

## 2026-12-02 桌面端三节点上传发布

- 控制面上线默认三节点直传调度。新版客户端声明协议支持后按资格选择三台海外 Provider，优先选同一区域，缺少足够节点时回退单中转。已开始的单中转会话可以续传。生产下载多源门槛为 16 MiB，桌面直传门槛为 1 MiB。控制面备份为 `/var/backups/vpsaggregation/pre-desktop-cp-20261201T183918Z/`。
- 15 台海外 Provider 逐台升级并核验最终模块 SHA-256、HTTPS 上传就绪与控制面库存验证。写入范围限制在 Provider 暂存和副本子目录。生产沙箱造成的跨挂载重命名失败已修复，组装临时文件与完整副本在同一目录执行原子发布。各 VPS 回滚备份在 `/var/backups/fognas-provider-uploads-*/`，控制面分发用 Provider 模块备份为 `/var/backups/vpsaggregation/pre-provider-upload-artifact-20261201T194922Z/`。
- 生产任务 `req_775d403437e1452b` / `plan_9b2387ea64174b8d` 上传 33,554,545 字节至 `fs-us-sad-33`、`fs-us-sad-86`、`fs-us-2c2g-15`。控制面未暂存文件正文，保留的原会话分片完成互拷与组装。接收计划并发为 9，三台各实际发送 3 块。群晖直接复算落盘 SHA-256 为 `a9968c19d4b1750e71a741a09b41c3ab658eb24470b75cdd52945280488434dd`。逐台 SSH 确认三个副本和三个分片目录已删除，库存为 `delivered_cleanup`。
- Windows 客户端重新打包，`buildHash=151c91910db0`。控制面和集成测试 36 项、Linux Provider 限制测试 19 项、桌面测试 8 项通过。生产链路使用同协议 API 驱动，Windows 图形操作未单独验收。

## 分块内区间切分（IDM 式）

- 2026-12-01 19:50 CST，群晖在接收队列空闲时更新 `consumer_downloader.py`（SHA-256 `5e3ec9e6…528f`）。发布文件为线上动态调度版 `cf7a4f9c…5339` 加上区间切分，不含工作副本中尚未发布的桌面接收端改动（按原文件名落盘等），源文件为 `scripts/releases/nas-consumer-split-20261201/consumer_downloader.py`。发布前在 Linux 下通过 162 项相关测试与 Python 3.8 语法检查，预演与正式安装均在群晖 Python `3.9.22` 上通过编译和导入检查。服务为 `active`，控制面复核 `consumer_verified_up=true`。回滚备份为 `/var/backups/vpsaggregation-nas/pre-dynamic-chunks-20261201T115000Z/`。
- 2026-12-01 21:03 CST，以相同条件（三台 Provider 各 4 路、93 块）复测 `req_0c66077deeca47b7` / `plan_3e5ea783c3194513`。接收 **3,101,530,620 字节**，整文件 SHA-256 校验通过，耗时 **346.010 秒**、平均 **71.71 Mbit/s**。完成分块数为 `fs-us-sad-86` 57 块、`fs-us-sad-33` 25 块、`fs-us-ccr-1111` 11 块；切分 8 次、共 76,349,440 字节，切分后哈希重试 0 次，未发起对冲。
- 与 15:09 一次相比，前 88.7% 进度用时相同（约 230 秒），差别全部在尾部：最后一块（主路 `fs-us-ccr-1111`，自留前 14 MiB，切分 2 次）在其余分块结束后仍持续约 45 秒。本地按相同速度比例模拟时总时长为理想值的 1.09 倍，未能复现，群晖日志也无逐块记录，原因尚未确定。区间切分功能正确，但这次验收未体现提速。

## 2026-12-02 群晖独立访问入口

- 国内宁波 4H8G `fs-cn-ct-189` 和美国 2H2G `fs-us-2c2g-15` 各自接入群晖出站 OpenSSH 隧道。两台中转的回环转发均返回真实 DSM 登录页。两条 SSH 路径均复核群晖主机公钥并以原有账号完成认证。跳板账号无法打开 shell 或连接 DSM 私有端口。
- 国内机部署独立的 SafeLine 9.4.7 与 Nginx 源站。经雷池访问 `/_access/`、`/_access/ssh/` 和 DSM 首页时，未认证均返回 401，认证后均返回 200。外部探测无法连接雷池内部站点端口。管理端口仅监听回环。
- `nas.fogidc.com` 暂未解析，公网证书和端到端浏览器验收待完成。网页 HTTPS 配置保存在 [nas-access](deploy/data-path/nas-access/README.zh-CN.md)。原管理域名 `v.fogidc.com` 的 `/ready` 返回 200，密码登录状态仍启用。

### 19:12 CST 公网网关预演

- 初始 A 记录解析到国内机。Let’s Encrypt 和美国 2H2G 访问国内机的 HTTP 验证路径时收到上游 403。美国机已新增独立 HTTP 站点，指定解析到美国机可读到验证文件。国内雷池通过专用出站隧道连接美国机的回环端口 `34280`，美国机经该路径复核三个网页入口的 401 和认证后 200，原有美国机至群晖的直连隧道也通过 HTTP 200 检查。
- 本机 Windows 使用独立 Ed25519 密钥和受限远程转发。以测试文件验证美国中转与雷池两条调用路径，无令牌返回 401，带短期签名返回 206，64 KiB 响应 SHA-256 一致。控制面候选版本的运行时导入和路由预演通过。
- 当时权威 DNS 仍指向国内机。公网证书、控制面反向节点注册和群晖实际接收待验收。

### 两台中转独立直连群晖

- 依照最终接入要求，已关闭国内雷池经 SSH 转发到美国公网网关的串联预演通道。国内 4H8G 与美国 2H2G 各自运行 SafeLine 9.4.7 并回源到各自的群晖隧道。两处均设为审查模式。
- 两条链路分别验证 `/_access/`、`/_access/ssh/` 和 DSM 登录页未验证为 401、验证后为 200。负载均衡的 `/_access/healthz` 已通过各站雷池核验，检查各自的 DSM 隧道后返回标记 `fognas-nas-ready`。美国机测试时群晖 Provider 与 TLS 服务均为 active，SafeLine 专用 cgroup 未出现 OOM。
- 从控制面和美国 VPS 复测国内公网 443，TLS 握手均被重置。两台到 Cloudflare Tunnel 的出站端口 7844 都已收到 TLS 证书，隧道注册和域名负载均衡仍需 Cloudflare 管理权限。详见 [双入口配置](deploy/data-path/nas-access/README.zh-CN.md)。

### 19:59 CST 双免费 Cloudflare Tunnel 与零费用主备自动切换上线验收

- 核查 `fogidc.com`（Free 套餐）的「流量 → 负载平衡」未开通（基础版需 $5/月），按用户确认采用零费用方案 B：在 Cloudflare 免费创建两条独立 Tunnel `fognas-nas-cn`（`f3c0a479-361e-4c4b-91bb-d2c96ea58b83`）与 `fognas-nas-us`（`264a470a-ed6d-4d37-96ee-f30fee266f3b`），分别部署到国内 4H8G 与美国 2H2G 的 `cloudflared-nas.service`（`--protocol http2`，各保持 4 条边缘健康连接）。
- 两条 Tunnel 均配置 `nas.fogidc.com` 全路径转发至各自本地雷池 `http://127.0.0.1:34180`（`httpHostHeader: nas.fogidc.com`），并各自单独暴露仅匹配 `^/_access/healthz$` 的探活域名 `nas-cn.fogidc.com` 与 `nas-us.fogidc.com`（其他路径直接返回 404）；同步为 `nas*.fogidc.com` 配置 Cloudflare 边缘 Cache Bypass 规则。
- 在控制面 `154.40.36.86` 部署 `nas-failover-monitor.service`（`deploy/data-path/nas-access/nas_failover_monitor.py`，使用 `DynamicUser=yes` 与 `LoadCredential=` 挂载仅限 `fogidc.com` `Zone:DNS:Edit` 的最小权限令牌 `fognas-nas-dns-failover`，临时建隧道令牌 `fognas-nas-setup-temp` 已在上线后立即删除）。
- 公网实测：`nas-cn.fogidc.com/_access/healthz` 与 `nas-us.fogidc.com/_access/healthz` 均返回 `200 fognas-nas-ready`，根路径 `/` 均返回 `404`；`https://nas.fogidc.com/_access/`、`/_access/ssh/` 与 `/` 均实现未认证返回 `401`、前置认证后返回 `200`（真实群晖 SA6400 DSM 页面）。
- 真实故障演练通过：手动停止国内 `cloudflared-nas.service` 后，控制面按连续 3 次失败阈值与冷却门禁自动将 `nas.fogidc.com` 代理 CNAME 切换至美国备路（常态 ~40s，含上次冷却实测 55s，边缘生效 0s），在国内保持停机状态下实测三条公网路径全部返回 `401`/`200`；重新拉起国内 `cloudflared-nas.service` 后，连续 6 次探活通过（91s）自动回切国内主路并再次验证 `401`/`200` 正常。

### 群晖入口毛玻璃登录页

- 国内与美国的雷池后均部署 macOS 风格的独立网页登录。未登录请求跳至 `/_access/login`，通过后进入群晖入口并可打开 DSM 原生登录。两台共用签名会话，前置登录有效期 8 小时。
- 公网 HTTPS 已验证错误密码拒绝、正确密码放行、DSM 首页、退出登录和健康检查。另用美国入口签发的会话验证国内入口可直接识别，两条 Cloudflare 探活线路均正常。
- 修复浏览器正常提交时的 HTTP 403。登录页使用同源引用策略，表单由短期签名票据和同源 Cookie 共同校验，兼容浏览器发送空来源的请求。两边保留原会话密钥，公网 HTTP 访问自动跳 HTTPS。

### 23:05 CST 群晖入口黑曜石玻璃（Obsidian Glass）前端重构上线

- 彻底替换原「山水 / 昆仑」线框风前端为与 `v.fogidc.com` 及桌面端风格统一的深空黑曜石毛玻璃界面（零 JS、零外部资源、完整保留 `CSP: default-src 'none'` 与所有安全校验逻辑），覆盖登录页、`/_access/` 三列 Bento 门户、SSH 运维页、信任设备管理页及 429 临时锁定页，并为 `login.css` 与 `seal.svg` 统一启用 SHA-256 版本号防缓存（`v=c1d0bd7aea`）。
- 单元测试 `deploy/data-path/nas-access/tests/test_login_server.py` 全部通过（21/21）；本地全状态浏览器预览验收修复了门户底栏按钮堆叠与说明文字对比度问题。
- 按「先美国 `104.224.159.15`、再国内 `140.210.12.189`」顺序仅更新 `/opt/fognas-nas-login/{login_server.py,login.html,login.css,seal.svg}` 并重启 `fognas-nas-login.service`（未改动 Nginx 配置、`login.json`、会话密钥及 SSH 防火墙同步状态）；两节点原版备份路径分别为 `/opt/fognas-nas-access/pre-obsidian-1acfee1b`（美国）与 `/opt/fognas-nas-access/pre-obsidian-23b666a8`（国内）。
- 公网浏览器实测 `https://nas.fogidc.com/` 与 `/_access/ssh/` 未登录自动跳回登录页并携带 `next` 参数，`login.css` / `seal.svg` 均 200 正常加载，真实客户端 IP 正常回显，控制面 `nas-failover-monitor` 双链路探活均保持 `200 ok`。
