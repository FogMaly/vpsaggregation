# VPSAggregation

[中文](./README.zh-CN.md) | [English](./README.en.md)

VPSAggregation 是一个面向 NAS + OpenWrt/OMR + 多 VPS 的双向链路发现、路径调度、入口发布与传输执行系统。

更准确地说，它不是普通代理，也不是单纯中转，而是一个由控制面、数据面、管理面组成的三层系统：

- 控制面负责发现、调度、决策、发布入口
- 数据面负责真正承载上传和下载流量
- 管理面负责保底控制、配置分发、运维接入和告警

这个仓库当前承载的是 VPSAggregation 的单主控实现，其中：

- `control-plane/` 对应控制面核心服务
- `agent/` 对应常驻节点 Agent 和 systemd 安装器
- `frontend/` 对应前端中控台
- `deploy/` 提供 Nginx、systemd 和可选 Headscale 的部署起点

新的用户 / 路由 / 存储内网流量网络演进方案见：[ARCHITECTURE.md](./ARCHITECTURE.md)。当前英国 VeloxMedia 主发、香港显式回退的执行门禁见：[英国主发链路迭代方案](./GB_PRIMARY_LINK_ITERATION_20260726.zh-CN.md)。企业统一私网、Provider 对比和外部 Agent 交付见：[企业级完整方案](./ENTERPRISE_NETWORK_SOLUTION.zh-CN.md)、[系统完整性矩阵](./SYSTEM_COMPLETENESS.zh-CN.md)、[Provider 实租户验收](./control-plane/PROVIDER_CONFORMANCE.zh-CN.md) 与 [vpsaggregation-ops Skill](./skills/vpsaggregation-ops/SKILL.md)。

## 当前实现状态

- P0 代码基线已形成闭环，待生产 IdP、数据库审计、SIEM/WORM 和撤销传播验收。
- P1、P2、P3、P4 已完成代码实现；P1 已开始四台真实 VPS 的 Headscale canary 验收。
- P5 部署与阶段验收进行中，详见 [ROADMAP.zh-CN.md](./ROADMAP.zh-CN.md)。
- 各子系统是否形成真实闭环见 [SYSTEM_COMPLETENESS.zh-CN.md](./SYSTEM_COMPLETENESS.zh-CN.md)。

生产控制面、Headscale `v0.29.2` 和五个 canary provider node 已部署：控制 VPS、日本、香港、美国及域名 canary 均有 Overlay 地址；日本到美国已验证直连，日本到香港已验证 DERP，日本到美国还完成了 UDP 临时阻断下的 direct -> DERP -> direct 恢复。证据见 [实机 canary 报告](./deploy/network-validation/CANARY_RESULT_20260719.zh-CN.md)。这些节点目前仍是历史 canary，`network_identities` 还没有正式业务绑定；这只证明 Overlay 可达和自动回退，不表示正式设备接入、六个自建 Relay、真实 NAS/S3、双站点恢复或 10k 容量已经验收。

本地管理员账号参考 Gitea `v1.27.0` 的账号、密码哈希、TOTP、恢复凭据、持久会话和外部登录源边界，并针对控制平面增加锁定、会话撤销、RBAC、step-up 和独立审批。固定源码和差异说明见 [本地账号参考实现](./control-plane/LOCAL_ACCOUNT_REFERENCE.zh-CN.md)。

管理控制台的登录态参考 New API 的服务端 Session 边界，现由 `__Host-`、HttpOnly、Secure、SameSite Cookie 承载；Cookie 写请求必须来自精确的管理站点 Origin。前端不会把管理员 bearer 写入 `sessionStorage` 或 `localStorage`，显式 Bearer/API Key 仍只为非浏览器调用保留。

本地数据面验收已经跑通 3 个 Provider、32 个分块、11 个 fallback 分块、worker checkpoint 后重启续领、最终完整 hash 校验和 `completed` plan；本地 Playwright 也在 1440px 与 390px 的 10 个页面/视口组合中得到 0 失败。

此外，[完整隔离 E2E](./control-plane/tests/integration/full_chain_e2e/README.zh-CN.md) 已用真实 PostgreSQL、Redis、API、Headscale 和两个 Tailscale Linux 节点串起唯一 owner + TOTP、设备审批、PAK 入网、身份绑定、库存、文件授权、计划、租约、33,554,569 字节 WireGuard 正文、checkpoint 重启恢复、最终 SHA-256、报告和撤销。旧 capability 的 HMAC/作用域已验证，被拒绝后仍余 58 秒；底层抓包中 API/Headscale/PostgreSQL/Redis 均为 TLS，WireGuard UDP 为 14,033 包，TCP/18080、认证材料和正文哨兵明文均为 0。这仍是一次性隔离实链，不替代正式 VPS、DERP、NAS/S3 和生产恢复验收。

在一个已迁移、节点注册表为空的临时 PostgreSQL/API 环境中，可重复执行传输验收：

```bash
cd control-plane
VPSAGG_CONTROL_URL=http://127.0.0.1:34113 \
VPSAGG_ADMIN_KEY=admin-e2e \
VPSAGG_ENROLLMENT_KEY=node-e2e \
.venv/bin/python scripts/verify_live_transfer.py
```

脚本会拒绝非 loopback 控制面和非空节点注册表；调用方必须先启动并最终删除一次性数据库/API。脚本只清理自己创建的本地 Provider、Consumer 和临时文件，不负责创建、迁移或删除控制面数据库。

> 文档边界：下方从“一句话定义”到“仓库与目录建议”保留最初的产品目标与术语背景，其中 OMR/NAT/QoS、完整管理隧道和 `/v1/...` 接口示例不是当前部署清单。当前实现和真实 `/api/...` 接口以 [ARCHITECTURE.md](./ARCHITECTURE.md)、本页“仓库启动”之后的运行说明和代码为准。

## 一句话定义

VPSAggregation 是一个“控制面指挥、数据面直连、管理面保底”的双向多 VPS 传输系统。

## 项目本质

系统建立在 NAS、OpenWrt/OMR 和多台 VPS 之上，目标不是让一个入口承担所有流量，而是把控制和传输彻底分开。

最关键的设计边界是：

- 控制面只负责指挥，不负责搬运
- 数据面只负责传输，不负责思考
- 管理面独立存在，用于保底接入和修复

这意味着“入口”本质上是发现点、控制点和 rendezvous，而不是流量中转点。

## 核心设计

### 去程

不是：

`NAS -> 发现入口 -> 再中转`

而是：

`NAS / OMR -> 询问控制面 -> 获得当前真实数据链路 -> 直接发数据`

### 回程

不是：

`外部 -> 发现入口 -> 再中转回 NAS`

而是：

`外部客户端 -> 查询控制面 -> 获得当前真实入口 -> 直接连接真实入口 -> OMR / OpenWrt -> NAT -> NAS`

这个边界决定了系统不会让控制面成为吞吐瓶颈，也让故障切换、路径解释和人工接管更清晰。

## 项目目标

### 功能目标

- 多 VPS 节点接入
- 节点状态注册与心跳
- 去程路径调度
- 回程入口发布
- 聚合节点主备切换
- 任务池分发
- 回程服务映射
- NAT / SNAT / DNAT 管理
- 带宽限速与 QoS
- 独立管理通道
- 前端中控台可视化
- 手工 override 和审计

### 工程目标

- 控制面不成为流量瓶颈
- 节点与角色边界清晰
- 路径决策可解释
- 故障切换可追踪
- 前端可以直接定位问题位置
- 易于扩展新的 VPS、服务和入口

## 非目标

当前阶段不追求以下内容：

- 不追求所有 VPS 同时参与单连接的复杂拼接
- 不追求控制面承载业务流量
- 不追求一开始就做成复杂分布式集群
- 不追求把所有 OpenWrt/OMR 行为自动化到极致
- 不追求一开始就完全零人工干预

当前优先级是：能看、能选、能切、能解释、能维护。

## 总体架构

### 控制面

负责：

- 节点注册
- 状态采集
- 路径决策
- 入口发布
- 故障切换
- 人工干预

### 数据面

负责：

- 去程数据承载
- 回程数据承载
- OMR 聚合执行
- 任务池分发
- NAT 和服务映射
- 限速与 QoS

### 管理面

负责：

- WireGuard 管理隧道
- SSH / Web 管理
- 配置分发
- 日志收集
- 事件和告警

## 核心角色

- NAS：数据源、数据目标和业务宿主
- OpenWrt / OMR：边缘执行网关、出站路由执行器、回程入口落地点、QoS / NAT 执行点
- 主聚合 VPS：高带宽主路径和主入口候选
- 备聚合 VPS：主路径故障切换和入口备用
- 任务池 VPS：普通多任务分发节点
- 控制面中控：只发布决策和入口，不承载大流量
- 管理节点：用于 WireGuard、SSH、修配置和保底进入系统

## 总体链路逻辑

### 去程

基础路径：

`NAS -> OpenWrt / OMR -> 根据控制面决策 -> 直接连接真实数据链路 -> 外部目标`

分两类：

- 聚合通道：适合大文件、长连接、高吞吐同步、持续推送
- 分发通道：适合多任务、多连接、中小流量和分散型业务

典型路径：

- 聚合通道：`NAS -> OMR -> 主聚合 VPS -> 目标`
- 分发通道：`NAS -> OMR -> 任务池 VPS -> 目标`

### 回程

基础路径：

`外部客户端 -> 控制面查询当前入口 -> 获取真实入口 -> 直接连接真实入口 -> OMR / OpenWrt -> NAT -> NAS`

回程的重点不是再经过控制面，而是由控制面只发布“当前该打哪个入口”。

## 控制面设计

控制面是整个系统的大脑，负责 6 件事：

1. 管理节点
2. 接收心跳
3. 判断健康
4. 为去程选路
5. 为回程发布入口
6. 故障时执行切换和人工 override

### 控制面模块

- `Control API`：统一对外接口
- `Node Registry`：维护节点身份、角色、能力、区域和标签
- `Heartbeat Hub`：收集 CPU、内存、RTT、丢包、带宽和隧道状态
- `State Store`：持久化节点资料、运行状态、决策结果、入口发布、服务映射和事件
- `Policy Engine`：把业务规则转成约束和筛选条件
- `Path Selector`：分为 `Egress Selector`、`Ingress Selector`、`Failover Selector`
- `Ingress Publisher`：对外发布当前可用入口
- `Event / Alert`：事件记录、告警推送、审计支撑

### 核心接口

节点管理：

- `POST /v1/nodes/register`
- `POST /v1/nodes/heartbeat`
- `GET /v1/nodes`
- `GET /v1/nodes/{node_id}`

去程决策：

- `POST /v1/resolve/egress`

回程入口：

- `GET /v1/ingress/{service_name}`

管理接口：

- `POST /v1/admin/node/disable`
- `POST /v1/admin/node/enable`
- `POST /v1/admin/failover`
- `POST /v1/admin/policy/reload`

## 数据面设计

数据面负责执行控制面的结果，主要模块包括：

- `OMR Executor`
- `Egress Router`
- `Ingress Router`
- `NAT Manager`
- `QoS / Rate Limiter`
- `Aggregation Connector`
- `Task Pool Connector`

职责重点：

- 去程按策略送上正确链路
- 回程正确落到 OMR / NAS
- 统一管理 DNAT、SNAT、MASQUERADE 和服务映射
- 实施总限速、分类限速和优先级调度

## 管理面设计

管理面是保底层，主要模块包括：

- `Config Distributor`
- `WG Management Tunnel`
- `Remote Admin Gateway`
- `Log Collector`
- `Alerting / Event Bus`

它的价值在于：即使主链路或自动调度异常，系统仍然保留独立接入和修复能力。

## 前端中控台

前端不是普通后台，而是系统操作台。建议的主要页面包括：

- `Dashboard`：控制面健康、节点总数、主聚合/备聚合、去程和回程摘要、最近事件
- `Topology`：展示控制面、OMR、主聚合、备聚合、任务池、NAS 和当前路径关系
- `Nodes`：查看健康、带宽、RTT、丢包、CPU/内存、当前角色、参与决策情况和手动操作
- `Egress`：查看每类流量当前走谁、候选节点评分、决策理由和手动 override
- `Ingress / Services`：查看服务名、主入口、备入口、映射目标、版本、切换次数和冻结/切换操作
- `Policy`：查看规则、匹配条件、执行行为和测试器
- `Events / Alerts`：查看 `node_down`、`path_changed`、`ingress_rotated`、`manual_override`
- `Audit / Ops`：审计谁做了什么、变更了哪些节点/入口/策略以及改前改后差异

## 数据模型重点

项目里最关键的对象包括：

- 节点对象：描述 VPS / OMR 的身份、角色、能力和状态
- 心跳对象：描述节点当前实时运行状态
- 路径决策对象：描述去程当前主选、备用和 TTL
- 入口发布对象：描述某服务当前主入口、备入口、版本和 TTL
- 服务映射对象：描述公网服务如何映射到 NAS 内部服务
- 事件对象：描述状态变化、切换、告警和人工操作

## 仓库与目录建议

目标结构建议如下：

```text
vpsaggregation/
  control-plane/
  data-plane/
  management-plane/
  shared/
  frontend/
  docs/
```

更细的拆分建议如下：

```text
control-plane/
  api/
  registry/
  heartbeat/
  selector/
  publisher/
  policy/
  events/

data-plane/
  omr-executor/
  egress-router/
  ingress-router/
  nat-manager/
  qos-manager/
  connectors/

management-plane/
  config-distributor/
  wg-manager/
  log-collector/
  alerting/

frontend/
  dashboard/
  topology/
  nodes/
  egress/
  ingress/
  policy/
  events/
  audit/

shared/
  schemas/
  enums/
  types/
  utils/
```

### 当前仓库对应关系

当前仓库已经从最初的链路控制原型演进为可运行的单主控实现，目录对应关系如下：

- `control-plane/`：FastAPI API、Alembic schema、节点/资源/存储/传输服务，以及 Provider/Consumer 数据面 helper。
- `agent/`：零第三方 Python 依赖的常驻节点 Agent。
- `frontend/`：节点、设备接入、资源池、存储和传输操作台。
- `deploy/`：反向代理、Agent systemd 和可选 Headscale 模板；模板存在不等于已经部署。
- `ARCHITECTURE.md` / `ROADMAP.zh-CN.md`：当前实现边界与后续验收计划。

## 当前实施阶段

最初的 Phase/MVP 草案已经被当前代码超过，实施状态以路线图为准：节点身份与资源池、存储连接器、大小感知传输、租约/checkpoint、Provider fallback 和新控制台已经进入代码完成状态。当前重点是 P5：把这些能力部署到真实设备，验证私网、真实 NAS/S3、跨区域传输、恢复和运维门禁；没有完成这些验收前，不把模板或本地闭环描述为生产部署。

## 仓库启动

推荐直接用仓库脚本管理开发环境服务：

```bash
cp .env.example .env
# 编辑 .env，至少设置生产环境数据库、管理 Key、节点注册 Key 和秘密。
scripts/vpsagg setup
VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://用户:密码@主机/数据库' scripts/vpsagg migrate
scripts/vpsagg start
scripts/vpsagg status
curl -fsS http://127.0.0.1:34011/ready
```

默认端口：

- 前端 Vite：`34010`
- 后端 API：`34011`

常用命令：

```bash
scripts/vpsagg stop
scripts/vpsagg restart
scripts/vpsagg logs
scripts/vpsagg test
scripts/check all
```

脚本会把运行态 PID 写入 `.run/`，日志写入 `logs/`。这两个目录只用于本机运行，不需要提交。
`scripts/vpsagg test` 和 `scripts/check` 会设置 `VPSAGG_DISABLE_ENV_FILES=1`，并使用仅限测试进程的临时签名密钥，因此不会读取
仓库根目录或控制面目录中的生产 `.env`。测试仍可通过显式环境变量配置；需要运行
PostgreSQL 专用测试时，必须提供数据库名包含 `test` 的 `VPSAGG_TEST_DATABASE_URL`。

### Nginx / 反代部署

项目现在提供三套 Nginx 模板：

- `deploy/nginx/vpsaggregation.conf`：生产环境，直接服务 `frontend/dist`，并把 `/api/`、`/health`、`/install-node.sh` 转发到后端。
- `deploy/nginx/vpsaggregation-subpath.conf`：子路径部署，例如 `https://example.com/vpsagg/`。
- `deploy/nginx/vpsaggregation-dev.conf`：开发环境，把页面转发到 Vite，同时把 API 转发到后端。

生产部署示例：

```bash
cd frontend
npm run build
sudo cp deploy/nginx/vpsaggregation.conf /etc/nginx/conf.d/vpsaggregation.conf
sudo nginx -t && sudo systemctl reload nginx
```

生产模板是 `conf.d` 的 HTTP-context 后端片段，不是公网 TLS 配置。必须放在受控
的 TLS 终止 LB 后面，或复制到单独审核过的 `listen 443 ssl` server block 中；只允许
LB/私网安全组访问该 HTTP listener。若 LB 传递客户端地址，必须在主 Nginx 配置中用
`set_real_ip_from` 和 `real_ip_header` 明确限定可信 LB CIDR，不能直接信任公网发送的
`X-Forwarded-*`。模板已为普通 API、`/api/agent/v1/` 和安装脚本分别限速，并把控制面
请求体上限设为 `2m`；它不承载文件正文。

如果部署在子路径，需要同时设置前端 base 和 API 地址：

```bash
cd frontend
VITE_BASE=/vpsagg/ VITE_API_BASE_URL=/vpsagg/api npm run build
```

反代下建议保留这些后端配置，确保 FastAPI 正确识别 `X-Forwarded-*`：

- `CP_API_PROXY_HEADERS=true`
- `CP_API_FORWARDED_ALLOW_IPS=127.0.0.1`
- `CP_API_ROOT_PATH=`；子路径且后端需要感知 root path 时可设为 `/vpsagg`。

Vite 开发服务不再写死单一域名；如需限制 Host，可设置 `VITE_ALLOWED_HOSTS=example.com,dev.example.com`。前端构建会读取仓库根 `.env` 和 `frontend/.env`，`frontend/.env` 优先级更高。

### 管理员 OIDC 浏览器登录

启用 `CP_OIDC_ENABLED=true` 时，在身份提供方登记的 redirect URI 必须与
`CP_OIDC_REDIRECT_URI` 完全一致。根路径部署使用
`https://control.example.com/login/oidc/callback`；子路径部署例如使用
`https://control.example.com/vpsagg/login/oidc/callback`。不要把新部署指向
`/api/auth/oidc/callback`，该 GET 入口仅为旧客户端迁移兼容，并返回
`Deprecation: true`。旧入口现在也要求携带授权开始时签发的绑定 Cookie；不保留
Cookie 的调用方必须迁移到 SPA POST 流程。

浏览器登录使用 Authorization Code、PKCE、nonce 和一次性 state。授权开始时，
控制面还会设置 `Secure`、`HttpOnly`、`SameSite=Lax` 的 `__Host-` Cookie；SPA
回调通过 POST 交换 code，服务端在交换前校验 Cookie 与 state，并在成功、失败或
身份提供方取消后清除。该绑定用于阻断 login CSRF/session swapping，因此 OIDC
必须通过 HTTPS 使用，前端和 API 应保持同源反代（或至少为允许携带凭据的同站点
部署）。管理员仍须先配置与 IdP `sub` 完全一致的 `external_subject`，系统不会在
首次 OIDC 登录时自动创建高权限账号。

### 手动启动 Frontend

```bash
cd frontend
npm install
npm run dev
```

### 手动启动 Backend

```bash
cd control-plane
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://用户:密码@主机/数据库'
alembic upgrade head
python main.py
```

以上 `alembic upgrade head` 命令只可直接用于空数据库或已经由 Alembic 管理的数据库。已有原型数据库必须先做 PostgreSQL 备份，再用同一个显式 URL 运行 `python scripts/check_schema.py`；根据识别出的 schema 状态按 [迁移说明](./control-plane/alembic/README.md) 选择 stamp 起点，然后再升级到 `head`。不要对未知 schema 盲目执行基线 upgrade 或 stamp。

### 旧前端节点清单迁移

最初版本节点页展示的 6 台设备是前端静态清单，不在 PostgreSQL 备份中。数据库升级完成后，可使用显式数据库 URL 执行一次性、幂等的导入：

```bash
cd control-plane
export VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://用户:密码@主机/数据库'
.venv/bin/python scripts/import_legacy_frontend_nodes.py          # dry-run，事务回滚
.venv/bin/python scripts/import_legacy_frontend_nodes.py --apply  # 正式提交
```

导入器会保留名称、IPv4/IPv6、地区、历史硬件指标、备注、版本、带宽、账期和到期日期，并生成新的独立节点令牌。由于旧在线状态和负载只是静态快照，节点统一导入为 `draft`，结构化能力默认禁用；安装 Agent 并收到真实心跳后再参与调度。旧 Access 页的设备列表属于演示 mock，不会导入；浏览器 `localStorage` 中的内容也不在服务器备份范围内。

### Komari 节点迁移

Komari SQLite 可以只读导入节点身份、IP、区域、硬件、虚拟化、分组、标签、备注、账期、到期日期和流量限制。命令默认执行事务回滚式 dry-run，确认结果后才显式提交：

```bash
cd control-plane
.venv/bin/python scripts/import_komari.py --sqlite /path/to/komari.db --pretty
.venv/bin/python scripts/import_komari.py --sqlite /path/to/komari.db --apply --pretty
```

导入优先按 Komari UUID 和 IP 合并；只有源名称唯一、目标节点仍为无心跳 `draft` 时才使用名称处理 IP 变更。Komari 客户端 token、用户、密码、会话和站点配置不会迁移。没有历史 `records` 时节点保持 `draft` 且不生成虚假心跳；安装 VPSAggregation Agent 后才成为实时节点。

## 配置

复制 `.env.example` 为 `.env`，然后按环境修改：

- `CP_DB_URL`
- `CP_ENVIRONMENT`：默认 `production`；只有明确设为 `development` / `test` 时才允许空 Key 兼容模式。
- `CP_DB_AUTO_CREATE_SCHEMA`：仅用于本地原型兼容；生产必须为 `false` 并预先运行 Alembic。
- `CP_REDIS_URL`
- `CP_REDIS_PASSWORD`
- `CP_API_SECRET_KEY`：旧 JWT、Refresh、TOTP 和恢复码的兼容根密钥；生产必须稳定保留，不能在轮换时直接删除。新部署应分别配置 `CP_API_JWT_SIGNING_KEYS`、`CP_API_REFRESH_HMAC_KEYS`、`CP_API_MFA_ENCRYPTION_KEYS` 和 `CP_API_RECOVERY_HMAC_KEYS`，并用各自的 `*_ACTIVE_KEY_ID` 选择写入密钥；旧 `legacy` Key 只负责读旧数据。
- `CP_API_ACCESS_TOKEN_MINUTES` / `CP_API_REFRESH_TOKEN_DAYS` / `CP_API_SESSION_IDLE_DAYS`：浏览器使用 15 分钟 HttpOnly Access Cookie；数据库设备会话默认 7 天无活动到期、30 天绝对到期。Refresh 会更新最后活动时间，但绝不会越过 30 天上限。
- `CP_API_REFRESH_REPLAY_WINDOW_SECONDS`：Refresh 每次使用即轮换；默认只给上一代 30 秒并发窗口，超窗重放会撤销整条设备会话。
- `CP_API_SESSION_ACTIVE_LIMIT` / `CP_API_SESSION_ISSUANCE_LIMIT` / `CP_API_SESSION_ISSUANCE_WINDOW_HOURS`：单账号默认最多 10 条活跃设备会话，24 小时最多签发 30 条，由数据库账号行锁在多副本间原子执行。
- `CP_API_LOGIN_RATE_LIMIT_REDIS_ENABLED`：生产应设为 `true`。密码失败预算由 Redis Lua 原子共享；Redis 不可用时登录入口拒绝请求，不会退回每进程无限重试。
- `CP_API_PASSWORD_ARGON2_*` / `CP_API_PASSWORD_HASH_CONCURRENCY`：新密码使用 Argon2id；旧 `scrypt` 仅在正确登录后透明升级。内存参数须在最小控制面 VPS 上压测，并限制并发哈希数。
- `CP_API_WEBAUTHN_RP_ID` / `CP_API_WEBAUTHN_ORIGINS`：绑定真实 HTTPS 管理控制台域名。当前管理站应使用 `vps.fogidc.com` / `https://vps.fogidc.com`，不能填写 Headscale 节点域名 `n.fogmaly.top`。Owner 登记并实测日常、离线备用两把密钥前，保持 `CP_API_WEBAUTHN_ENFORCE_FOR_STEP_UP=false`。
- `CP_API_API_KEYS`：管理接口 API Key，多个用英文逗号分隔。首次网页初始化时其中一枚作为一次性引导凭证；之后仍可用于脚本调用。
- `CP_API_NODE_API_KEYS`：仅用于旧注册兼容和明确绑定的 Provider Key。生产默认由 `CP_API_LEGACY_NODE_REGISTRATION_ENABLED=false` 禁止静态 Key 注册新节点；新设备必须使用网站签发的 10 分钟一次性票据。
- `CP_NODE_CREDENTIAL_HMAC_KEY` / `CP_NODE_CREDENTIAL_ACTIVE_VERSION`：节点 Token 查找/签名的独立 HMAC 密钥和轮换版本。数据库只保存 keyed digest，迁移期间的旧凭据以加密材料保存；Token 只在注册或 reset 响应中出现。密钥必须稳定并单独备份。重置 Provider Token 后必须同步更新 Provider 本地秘密，传输签名才会恢复。
- `CP_AGENT_API_CLIENTS`：生产环境的 digest-only 外部 Agent credential registry。每条记录绑定 `credential_id`、稳定 `agent_id`、owner、audience、scopes、状态和可选到期时间。`CP_AGENT_API_KEYS` 只用于本地兼容，生产启用 Agent API 时会被拒绝。
- `CP_AGENT_API_REQUESTS_PER_MINUTE` / `CP_AGENT_API_INTENTS_PER_HOUR`：v1 外部 Agent API 的进程内逐凭据预算，多 worker 时必须补网关共享限速；v2 使用独立的 `CP_AGENT_API_V2_*` 数据库原子共享预算。
- `CP_AGENT_API_V2_*`：推荐的 workload API。要求短期 RS256/ES256 JWT、公开 JWKS、受信 mTLS 反代注入的证书 SHA-256、trust domain/resource allowlist，以及数据库原子 request/intent 预算；`jti` 只以 hash 保存并可由管理员撤销。反代必须删除客户端自带的指纹头，只有 `CP_AGENT_API_V2_TRUSTED_PROXY_CIDRS` 可注入。
- `CP_ENTERPRISE_ACCESS_*`：SCIM bearer 摘要、权威姿态 issuer/HMAC、Connector grant 签名密钥和 Connector bearer 摘要。grant 最长 60 秒且只能消费一次。
- `CP_REMOTE_EXEC_ENABLED`：默认 `false`。只有显式开启时才暴露远程 root 命令接口。
- `CP_API_PORT`
- `CP_API_HOST`
- `CP_OVERLAY_PROVIDER` / `CP_OVERLAY_HEADSCALE_URL` / `CP_OVERLAY_HEADSCALE_API_KEY`：可选 Headscale 管理适配；默认 `disabled`，设置变量本身不负责部署 Headscale。
- `CP_OVERLAY_HEADSCALE_LOGIN_URL`：新设备实际访问的 Headscale TLS 地址；不能填写只对控制端可见的 `127.0.0.1` 管理地址。
- `CP_OVERLAY_ENROLLMENT_USER_ID` / `CP_OVERLAY_ENROLLMENT_EXPIRATION_SECONDS`：批准后签发 PAK 的 Headscale tag-owner user ID 和有效期；生产应指向受控 `tag-admin`，默认 PAK 有效期 900 秒，user ID 为 `0` 时禁用。
- `CP_TRANSFER_PLAN_TTL_SECONDS`：下载计划有效期，默认 300 秒。
- `CP_TRANSFER_TOKEN_TTL_SECONDS`：Provider 数据面短期令牌有效期，硬上限 60 秒（用于撤销传播窗口）。
- `CP_TRANSFER_DIRECT_MAX_BYTES` / `CP_TRANSFER_MULTI_SOURCE_MIN_BYTES`：完整直传和多源 Range 的默认阈值，默认 8 MiB / 64 MiB。
- `CP_TRANSFER_MIN_CHUNK_BYTES` / `CP_TRANSFER_MAX_CHUNK_BYTES` / `CP_TRANSFER_TARGET_CHUNK_COUNT`：块大小边界和目标块数。
- `CP_TRANSFER_MAX_PROVIDERS` / `CP_TRANSFER_MAX_PARALLELISM`：单计划 Provider 数和并发上限。
- `CP_TRANSFER_RATE_POLICY_ENABLED`：默认启用链路证据调度。请求中的 `max_parallelism` 只是上限；`relay` / `unknown` 默认单流，只有新鲜健康的直连/LAN 遥测和连续成功样本才逐级增加并行度。
- `CP_TRANSFER_LINK_HISTORY_DAYS` / `CP_TRANSFER_LINK_HISTORY_REPORT_LIMIT` / `CP_TRANSFER_LINK_OBSERVATION_MAX_AGE_SECONDS`：链路历史窗口、最多读取的终态报告数和点时网络遥测最大新鲜度，默认 30 天 / 500 条 / 900 秒。
- `CP_TRANSFER_LINK_BANDWIDTH_HEADROOM_RATIO` / `CP_TRANSFER_LINK_FAILURE_RATE_THRESHOLD` / `CP_TRANSFER_LINK_MIN_PARALLEL_SAMPLES`：有效速率预算余量、熔断失败率和并行晋级所需样本数，默认 0.85 / 0.25 / 2。速率预算只是调度 envelope，不是限速、容量预留或 QoS 保证。
- `CP_TRANSFER_LINK_TRANSPORT_HALF_OPEN_SECONDS`：HTTPS transport 熔断后等待多久才进入仅单流的 half-open 探测，默认 900 秒，范围 60–86400 秒；新的失败报告会重新开始计时，成功样本会继续以单流收集，直到历史画像关闭熔断。多控制面副本尚无数据库级探测租约，因此当前生产仍应保持单实例创建计划或接受同刻各副本各发单流探测的边界。
- `CP_TRANSFER_PRIMARY_PROVIDER_IDS` / `CP_TRANSFER_FALLBACK_PROVIDER_IDS`：可选的逗号分隔、保持顺序的 Provider 调度名单。前者只有在通过现有 identity / inventory / data-plane 硬门禁，并取得 15 分钟内至少 32 MiB、同一实际 transport 的成功吞吐证据后，才有资格成为初级发送者；后者只写入 `alternate_provider_ids`，不会因为 primary 不合格而自动晋升。同一 ID 同时出现在两份名单时计划失败关闭，避免误把应急发送者提升为首发。Consumer 会跨 transport 执行每个 Provider 持久化的并行 cap，多个 primary chunk 同时失败时也不会把 primary 的并发度转移给一个 fallback。
- `CP_TRANSFER_REQUIRE_CONFIGURED_PRIMARY`：默认 `false`，因此未配置时保留原有多 Provider 计划兼容性。设为 `true` 后，普通大文件找不到合格的配置 primary 时保持请求 `pending`，不会把 fallback 变成 sole primary。第一次取证必须显式提交 `constraints_json` 中的 `link_canary=true`，同时用 region 或 resource pool 把硬门禁后的候选收敛到一个 Provider；canary 必须显式指定不超过 32 MiB 的 `requested_length`，且 `max_parallelism` 必须显式为 1。Canary 只豁免“已有吞吐样本”，仍要求新鲜 Consumer 链路探测成功且丢包低于 2%、绑定 identity、健康且已验证的 Provider data-plane 及当前 inventory；高 RTT / jitter 和既往 transport 失败只会保持单流，不阻止这次有界重新取证。
- `CP_TRANSFER_LEASE_SECONDS` / `CP_TRANSFER_CHUNK_MAX_ATTEMPTS` / `CP_TRANSFER_PLAN_MAX_ATTEMPTS`：租约和重试预算。
- `CP_TRANSFER_PROVIDER_COOLDOWN_BASE_SECONDS` / `CP_TRANSFER_PROVIDER_COOLDOWN_MAX_SECONDS`：Provider 失败后的基础/最大冷却时间。
- `CP_TRANSFER_PROVIDER_COOLDOWN_EXPONENT_CAP`：失败次数指数退避封顶。
- `CP_TRANSFER_PROVIDER_REPUTATION_INITIAL_SCORE`、`CP_TRANSFER_PROVIDER_REPUTATION_SUCCESS_BOOST`、`CP_TRANSFER_PROVIDER_REPUTATION_FAILURE_PENALTY`：Provider 初始信誉分、成功加分和失败扣分。
- `CP_TRANSFER_PROVIDER_GLOBAL_REPUTATION_WEIGHT`：合成信誉中全局 Provider 画像的占比，默认 0.50。
- `CP_TRANSFER_PROVIDER_REPUTATION_RECOVERY_WINDOW_SECONDS`：低于初始值的信誉分按时间恢复到初始值的窗口，默认 86400 秒。
- `CP_TRANSFER_WEIGHT_HEALTH_SCORE`、`CP_TRANSFER_WEIGHT_FREE_BANDWIDTH`、`CP_TRANSFER_WEIGHT_LATENCY`、`CP_TRANSFER_WEIGHT_LOAD`、`CP_TRANSFER_WEIGHT_REPUTATION`、`CP_TRANSFER_WEIGHT_MANUAL_PRIORITY`：文件 Provider 调度评分权重。
- `CP_HEALTH_REDIS_REQUIRED`：是否把 Redis 作为 readiness 必需依赖；数据库始终是必需依赖。
- `CP_BACKGROUND_ENABLED`：是否启动后台 worker。节点超时、远程任务超时与清理 worker 在 `CP_API_WORKERS>1` 时会自动关闭；审计投递和设备 bootstrap reconciler 使用数据库租约，可在所有 API 副本运行。
- `CP_BACKGROUND_DEVICE_ENROLLMENT_RECONCILIATION_*`：设备 PAK 创建 outbox 与凭据交付回收的开关、15 秒轮询、60 秒 stale 判定、120 秒租约和单轮 10 条上限。默认会在 Provider POST 后进程退出的 2 分钟内发现遗留意图，也会回收已到期但仍未绑定的交付；不要把 stale 调低到 Headscale 请求超时以内。
- `CP_BACKGROUND_DEVICE_REVOCATION_RECONCILIATION_*`：设备撤销 Provider 失败后的独立 ticket outbox。默认 30 秒退避、120 秒 lease；先验证 PAK 及其派生节点是否都已失效，只有 read-back 成功才把本地 enrollment/identity 收敛为 revoked。
- `CP_BACKGROUND_LIFECYCLE_RECONCILIATION_*`：自动重试 identity/node 撤销 outbox。每条记录使用数据库 CAS lease，Provider 超时或进程崩溃后会在 stale 窗口过后由任一副本接管，并始终先 read-back 再决定是否调用 Provider。
- `CP_BACKGROUND_ROUTE_MUTATION_RECONCILIATION_*`：自动扫描 route mutation outbox（pending/provider_applied/failed/reconciliation_required），使用独立行 lease 防止重复发布；路由 Provider 结果必须 read-back 匹配，失败保持 fail-closed。
- `CP_BACKGROUND_NETWORK_IDENTITY_RECONCILIATION_*`：Headscale 节点 inventory 漂移扫描。多进程 PostgreSQL 使用 session advisory lease；SQLite 多进程会跳过该扫描而不会静默并发执行。
- `CP_STORAGE_CREDENTIAL_KEY`：连接器秘密的独立 Fernet key；生产保存凭据前必填。

### 外部 Agent 凭据配置

生产新接入优先使用 Agent API v2：workload issuer 签发最长 5 分钟、含唯一 `jti`、`scope`、`trust_domain` 和 `cnf.x5t#S256` 的 JWT；服务端 `CP_AGENT_API_V2_WORKLOADS` 将 subject 映射到证书指纹、scope 和每类资源 allowlist。Skill 默认 v2，要求 `VPSAGG_AGENT_V2_TOKEN`、`VPSAGG_AGENT_V2_CERT_FILE` 与 `VPSAGG_AGENT_V2_KEY_FILE`，可选 CA bundle 和仅在本地校验的 `VPSAGG_AGENT_V2_CERT_SHA256` pin。客户端真正建立 mTLS，绝不发送内部指纹 header；受信网关必须删除外部同名 header，并从已验证 leaf 证书注入 SHA-256。可直接采用 [`deploy/haproxy/agent-api-v2.cfg`](./deploy/haproxy/agent-api-v2.cfg) 的独立入口模板。认证失败绝不回退 v1。管理员撤销 jti 时还必须提供近期 MFA step-up 和独立审批；业务表只保存 jti SHA-256，审批表只保存 keyed HMAC 伪名。

下面的 digest-only Key 流程仅用于显式 `--api-version v1` 兼容：

生产环境不要把外部 Agent 明文 Key 写入服务端配置。下面的离线命令生成一枚高熵 Key、90 天到期时间和完整的 digest-only registry 条目；第一行只存入调用方的秘密管理器，第二行作为服务端 `CP_AGENT_API_CLIENTS`。不要把输出提交到仓库、工单或聊天记录。

```bash
python3 - <<'PY'
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets

key = "vpsa." + secrets.token_urlsafe(32)
entry = {
    "credential_id": "ops-2026q3",
    "agent_id": "network-ops",
    "owner": "platform-team",
    "audience": "vpsaggregation-agent-v1",
    "scopes": [
        "health:read", "network:read", "transfer:read", "operation:read",
        "diagnosis:propose", "intent:propose",
    ],
    "key_sha256": hashlib.sha256(key.encode()).hexdigest(),
    "expires_at": (datetime.now(timezone.utc) + timedelta(days=90))
        .replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    "status": "active",
}
print("VPSAGG_AGENT_API_KEY=" + key)
print("CP_AGENT_API_CLIENTS=" + json.dumps([entry], separators=(",", ":")))
PY
```

只读调用方应删除 `diagnosis:propose` 和 `intent:propose`。v1 服务端另设 `CP_AGENT_API_ENABLED=true`，客户端显式传 `--api-version v1` 并使用 `VPSAGG_AGENT_API_KEY`。轮换时保留同一个 `agent_id`，创建新的 `credential_id` 和 Key，短暂重叠验证后把旧条目的 `status` 改为 `revoked`；这样同一 Agent 仍能读取轮换前创建的 operation。

## 控制台初始化与登录

数据库升级到 Alembic `20260723_0046` 后，首次打开控制台会自动进入初始化页。填写唯一 Owner 用户名、至少 12 个字符的密码，以及 `CP_API_API_KEYS` 中的一枚引导密钥。服务端只保存 Argon2id 密码哈希；旧 `scrypt` 哈希会在正确登录后透明升级。初始化成功后会创建默认 7 天无活动、最长 30 天绝对有效的设备会话，并用 15 分钟 Access Cookie 自动轮换恢复。

初始化只能成功一次，当前部署只保留 `fogmaly` 一个最高权限 Owner，不提供第二管理员创建入口。之后访问任何控制台页面都会验证服务端 Session Cookie；没有会话、闲置/绝对到期或点击退出登录时都会回到独立登录页。浏览器脚本拿不到管理员 bearer，也不会把它写入任何 Web Storage。`CP_API_API_KEYS` 继续供自动化和故障恢复使用，不是日常网页密码；`CP_API_NODE_API_KEYS` 只用于节点注册，不能登录控制台。

相关接口：

- `GET /api/auth/status`：读取是否已初始化，不返回账号或秘密。
- `POST /api/auth/initialize`：使用引导密钥创建唯一管理员。
- `POST /api/auth/login`：使用管理员用户名和密码登录。
- `POST /api/auth/login/password`、`POST /api/auth/login/webauthn/*`：密码通过后使用 TOTP、恢复码或 WebAuthn 安全密钥完成第二阶段登录。
- `POST /api/auth/refresh`：轮换 HttpOnly Refresh Cookie 并恢复短期 Access Cookie。
- `GET /api/auth/session`：验证当前 HttpOnly Cookie 或兼容 Bearer 会话。
- `GET /api/auth/sessions`、`DELETE /api/auth/sessions/{id}`：查看和撤销本账号的登录设备。
- `POST /api/auth/sessions/revoke-others`：保留当前浏览器并退出其他设备。
- `GET /api/auth/webauthn/credentials`、`POST /api/auth/webauthn/register/*`、`POST /api/auth/webauthn/step-up/*`：登记、查看和使用安全密钥；服务器只保存公钥材料和签名计数。


### 存储后端状态配置

这些变量目前用于存储页展示后端状态和副本目标，不会自动创建连接器或把普通用户节点当成存储池。对象正文验收必须使用显式登记的 connector 和独立验收 CLI；它尚未自动接入传输 planner：

- `CP_STORAGE_BACKEND`：`internal`、`garage`、`seaweedfs`、`minio` 或 `s3`。
- `CP_STORAGE_ENDPOINT_URL`：对象存储内部访问地址。
- `CP_STORAGE_PUBLIC_ENDPOINT_URL`：前端或外部访问地址，可为空。
- `CP_STORAGE_BUCKET`：对象桶名，默认 `vpsagg-storage`。
- `CP_STORAGE_DEVICE_ID` / `CP_STORAGE_DEVICE_LABEL`：显式指定的一台存储设备；为空时存储页保持待指定空态。
- `CP_STORAGE_ACCESS_KEY` / `CP_STORAGE_SECRET_KEY`：S3 兼容凭据。
- `CP_STORAGE_MIN_REPLICAS`：目标副本数，默认 2。

### NAS / S3 存储连接器

控制面现在可以登记多组 `webdav`、`s3` 或 `http` 存储连接器。管理 API 只负责元数据、加密凭据和健康检查，不代理正文。独立 executor/CLI 已支持 WebDAV 与 S3 path-style 的流式 `PUT`、`GET`、Range 恢复、精确长度和 SHA-256 校验；`http` connector 仍只有 `HEAD` 探测。

生产 probe 要求 endpoint 使用 `https` 并启用证书校验。发起连接前，控制面只解析一次逻辑主机名；只要 DNS 返回集中有一个地址未授权就整体拒绝，并用一个已校验 IP 建立连接，同时保留逻辑 HTTP `Host` 和 TLS SNI。全局可路由地址默认允许。非全局地址必须同时匹配精确的 `egress_allow_hostnames` 和 `egress_allow_cidrs`；不接受主机名通配符。loopback、link-local、multicast、unspecified、映射到受阻 IPv4 的 IPv4-mapped IPv6 以及云 metadata 目标即使被宽泛 allowlist 覆盖也始终拒绝。

生产环境在保存连接器密码、Bearer Token 或 S3 Key 前，必须配置独立的 Fernet Key：

```bash
cd control-plane
.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

把输出写入 `CP_STORAGE_CREDENTIAL_KEY`。该 Key 不可使用 `CP_API_SECRET_KEY` 代替，必须长期保留并纳入秘密备份；丢失后已有连接器凭据无法解密，只能由管理员重新录入。无有效 Key 时，生产接口会拒绝保存秘密。`CP_STORAGE_CONNECTOR_TIMEOUT_SECONDS` 控制外部探测超时，默认 5 秒；所有探测禁用重定向和系统代理环境变量。

管理员接口接受脚本使用的 `X-API-Key`、显式兼容 Bearer 或网页 HttpOnly 会话；响应只返回 `has_credentials`，不会返回明文或密文凭据：

- `POST /api/storage/connectors/`、`GET /api/storage/connectors/`
- `GET/PATCH/DELETE /api/storage/connectors/{connector_id}`
- `POST /api/storage/connectors/{connector_id}/test`

WebDAV 探测会解析 `quota-available-bytes` 和 `quota-used-bytes`；S3 连接器需要 `bucket`、`access_key_id` 与 `secret_access_key`。探测失败只返回固定错误码，并在连接器状态中记录脱敏的 `last_error_code`。

真实正文验收必须显式选择证据模式。`--real` 强制使用证书校验开启的 HTTPS、真实网络栈和系统 DNS，拒绝 loopback、占位域名、注入 transport/resolver 以及 `--keep-object`。验收会 PUT 正文，从预置 `.part` 发起 Range GET，核对长度和 SHA-256，再要求 DELETE 成功并以 HEAD 回读确认对象消失。输出只包含 connector ID/kind、字节数、hash、耗时、结果和证据模式，不输出 endpoint、对象 key 或凭据；它只提供验收证据，不代表仓库已经连接了真实 NAS/S3：

```bash
cd control-plane
.venv/bin/python scripts/verify_storage_connector_data.py \
  --connector-id storage_xxxxxxxxxxxxxxxx \
  --real
```

隔离的非生产环境可改用 `--local`；两种模式都保留 DNS pinning、完整 answer-set 校验、禁重定向和 SSRF 拒绝规则。

## 一键安装与内网接入（Linux 初版）

完成 Headscale 配置后，进入控制台“设备接入”创建一张一次性票据，再把安装命令复制到目标 VPS。命令本身不含票据；目标终端会用隐藏输入读取票据。安装器会按顺序完成：认领票据、等待唯一管理员确认、领取加密 bootstrap、加入 Headscale、回读 quarantine 节点、晋升设备组标签、绑定控制面身份、安装心跳与数据面服务。只有控制面收到安装结果后才清除本机恢复记录；中途断电可以用同一票据在 30 分钟内恢复。Headscale 管理 API Key、PAK、binding token 和节点 Token 都不会写进命令或普通日志。

命令形态如下，实际 URL 和一次性票据只在控制台当前页面显示：

```bash
curl -fsSL https://control.example.com/install-node.sh | sudo bash -s -- \
  -e https://control.example.com/api \
  --enrollment-ticket-stdin
```

默认是 split tunnel：Tailscale 地址、MagicDNS 和 Headscale 发布的内网子网走私网，普通公网仍走设备原有默认路由。只有显式添加 `--exit-node '<节点或 IP>'` 时公网才经指定 VPS 出口，并保留本地 LAN 访问。Linux 安装器在任何 `tailscale up` 之前都会禁用代理并从本机 LocalAPI 读取 `status --json` 与 `debug prefs`；若已有登录身份的 `ControlURL` 与本次 Headscale 不同，或本机状态无法可靠判定，就在使用一次性 PAK 和修改网络设置之前 fail closed。同一目标控制服务器允许幂等安装和受保护恢复。已有节点走托管接入时默认传入 `--accept-dns=false`，保留服务器现有解析器；只有 Owner 明确采用 `--accept-dns` 才允许托管 Overlay 配置 DNS。预检文件为临时 `0600` 文件，内容和凭据不会进入普通输出。

完整的一键接入当前以 Linux/systemd 为生产路径；脚本仍保留 macOS launchd、Synology rc.d 和 cron 的心跳兼容分支，但这些平台不会自动安装数据面 systemd 服务。Windows、OpenWrt 仍应先使用官方 Tailscale 客户端，再按平台安装 Agent。

## 常驻节点 Agent

生产方向使用 `agent/` 下的常驻 Agent。它只依赖 Python 3.9+ 标准库，首次使用节点注册 Key 换取独立 `X-Node-Token`，之后用该 token 发送心跳和结构化能力；它也读取本机 `tailscale status --json`，但不会安装 Tailscale、加入 tailnet 或修改防火墙。

```bash
sudo ./agent/install.sh \
  --endpoint 'https://control.example.com/api' \
  --enrollment-key-stdin \
  --node-id 'uk-edge-01' \
  --node-name 'UK Edge 01' \
  --region GB \
  --roles worker,egress \
  --capabilities http_range,chunked_transfer

systemctl status vpsaggregation-agent.service
/usr/local/lib/vpsaggregation-agent/vpsagg_agent.py \
  --config /etc/vpsaggregation-agent/config.json \
  --print-inventory
```

配置写入 `/etc/vpsaggregation-agent/config.json`，节点状态和换取的 token 写入权限为 `0600` 的 `/var/lib/vpsaggregation-agent/state.json`。新节点以 `draft` 出现，管理员审批后才可参与调度。凭据必须使用 `--*-stdin` 或 `--*-file`，禁止放在命令行参数；卸载命令为 `sudo ./agent/install.sh --uninstall`，默认保留配置与状态用于人工处置。第一次正式入网优先使用上面的票据安装器，独立脚本只用于已有节点兼容迁移。

控制台的 `/install-node.sh` 和兼容地址 `/api/install-agent.sh` 现在返回同一份票据感知安装器；不要再使用旧的 `-t '<NODE_TOKEN>'` 形式。Linux 的 `compute`/`storage` 设备会启用 `provider,consumer` 数据面，`controller`/`relay`/`site-gateway` 只启用 consumer。安装成功后会停用旧 timer，避免两套 Agent 同时心跳。

### 旧控制面节点身份接管

已有轻量 Agent 持续连接旧 VPSAggregation 域名时，可以先迁移每节点 token，再原域名切换反代或 DNS，避免逐台重新安装。脚本默认只做匹配和事务回滚，不打印 token，也不会复制旧心跳或把目标节点伪装成在线：

```bash
cd control-plane
.venv/bin/python scripts/import_live_control_tokens.py \
  --source-url https://old-control.example.com/api --pretty

# 先备份目标 PostgreSQL，再显式提交
.venv/bin/python scripts/import_live_control_tokens.py \
  --source-url https://old-control.example.com/api --apply
```

匹配顺序为唯一 `node_id`、唯一 IP、两侧均唯一的名称，且同一目标节点只可使用一次。提交后必须先在新主控准备与原域名匹配的有效 TLS 证书，再切换 DNS；只有新主控实际收到心跳后节点才会离开 `draft`。不要在证书无效时切换，否则 Agent 会按安全策略拒绝连接。

控制台设备接入页只需要填写节点自动发现密钥：

- 自动发现密钥：填 `CP_API_NODE_API_KEYS`，只用于首次注册；安装器会换取并保存每节点独立的 `X-Node-Token`，后续心跳不再使用全局密钥。
- 网页管理操作使用服务端 HttpOnly Cookie 会话，不再在业务页面重复输入管理 API Key；脚本仍可显式使用 Bearer。

设备 bootstrap 在创建 Headscale PAK 之前，会先把精确请求参数和 Provider inventory 基线写入 `device_enrollment_bootstrap_mutations`。这个 pre-POST outbox 不保存 PAK、claim token、binding token 或节点 token。API 若在 Provider POST 后、保存返回凭据前直接退出，租约 worker 会从基线做权威 diff：只出现一个精确候选时调用 verified revoke，并同时过期任何抢先消费该 PAK 的 Headscale 节点；没有候选时确认收尾。因为这时原始 PAK 已无法重建，两条路径都会把票据置为 `reconciliation_required` 并清除 claim token。

Provider 返回后，控制面先把 PAK 与 identity binding token 写成 `fernet:v1` 版本化密文，再提交 `delivery_pending`，最后才构造 HTTP 响应。Fernet key 由设备持有的高熵 claim token、enrollment ID 和不同用途域分离派生；数据库只保存 claim SHA-256 与密文 envelope，不保存 claim 明文或派生 key，ORM 审计和 PostgreSQL 触发器也会按 `key` / `token` / `cipher` 字段脱敏。同一 claim 遇到响应丢失时只能解出并重放同一组凭据，不会创建第二把 PAK。安装器完整收到响应后显式 ACK，状态变为 `delivery_acknowledged`；ACK 只证明已收件，只有 Provider 回读、quarantine 标签晋升和 identity bind 成功后才进入 `connected`，届时 claim 与两个 envelope 都会清除。

`delivery_pending` 或 `delivery_acknowledged` 到 PAK 期限仍未绑定时，带数据库租约的 worker 会 verified revoke 该 PAK 及其派生节点，并把对应 network enrollment 标为 `revoked`。若原 claim/审批期限仍有效，票据回到 `approved`，同一 claim 可以安全签发新的独立 mutation；否则进入 `expired` 并清除 claim。Provider 清理或本地状态不确定时保持 fail-closed，不会在未验证撤销前重发凭据。

多候选、Provider 回读失败或清理失败会保留 provider-wide guard，阻止继续签发 quarantine PAK，且不会盲删候选。`/ready` 的 `workers.device_enrollment_reconciliation.last_report` 会给出 `completed`、`reconciliation_required`、`failed` 和具体 `result_codes`，服务日志同时写入明确的 fail-closed 错误。也可以只读观察：

```sql
SELECT mutation_id, enrollment_id, state, provider_key_id,
       error_code, attempts, updated_at, lease_expires_at
FROM device_enrollment_bootstrap_mutations
WHERE state <> 'completed'
ORDER BY updated_at;
```

出现 `bootstrap_provider_candidates_ambiguous` 时，先用 `provider_observation_json` 中的 ID 对照 Headscale PAK 与节点 inventory，确认每个候选的 user、`tag:quarantine`、过期时间和关联节点。不要直接改 outbox 或 guard。经独立证据确认后，在 Headscale 管理面过期对应 PAK 及其节点；worker 只读验证所有候选都 inactive 后，才会以 `bootstrap_ambiguous_candidates_inactive` 完成并释放 guard。回读或清理暂时失败会按 stale 周期自动重试。所有 recovery 写入均以 `system:device-enrollment-bootstrap-reconciler` principal 进入 mutation audit。

## Provider 与 Consumer 数据面

以下命令从 `control-plane/` 目录执行，并假设已安装 `.venv` 依赖。

命令中的秘密都是占位符。生产服务应从权限为 `0600` 的 systemd `EnvironmentFile` 或秘密管理器注入 `VPSAGG_NODE_TOKEN` / `VPSAGG_NODE_API_KEY`，不要把真实值写入仓库、普通日志或 shell history；对应 CLI 参数省略时会读取这些环境变量。

Provider 使用自身的 `node_id` 和每节点 token 校验控制面签发的短期 HMAC token。服务端现在默认拒绝无鉴权启动；只有显式绑定 loopback 并添加 `--allow-unauthenticated-loopback` 才允许隔离实验。`--token` 静态 bearer 仍只供本地测试，生产节点不应持有管理员 Key。

```bash
cd control-plane
.venv/bin/python -m app.agent.provider_server \
  --root /srv/vpsagg/shared \
  --host "$(tailscale ip -4 | head -n 1)" \
  --port 18080 \
  --node-id provider-uk-01 \
  --node-token '<provider 的 X-Node-Token>' \
  --expected-self-peer-id '<tailscale status 中的 Headscale Self.ID>'
```

Provider 启动时扫描目录，并按文件 SHA-256 暴露 `/agent/files/{content_hash}`。明文 HTTP 监听只允许绑定 loopback 或字面量 Overlay IP；公网地址必须在 loopback Provider 前放置 HTTPS 反向代理。把 manifest/inventory 登记到控制面：

```bash
.venv/bin/python -m app.agent.provider_sync \
  --root /srv/vpsagg/shared \
  --control-url https://control.example.com/api \
  --provider-id provider-uk-01 \
  --endpoint-base http://100.64.0.10:18080 \
  --node-token '<provider 的 X-Node-Token>' \
  --max-bandwidth-mbps 500 \
  --pretty
```

生产安装器会把标准库 data-plane bundle 放进受保护的 release 目录，并由独立的无登录 `vpsaggregation-data` 用户运行 `vpsaggregation-data-plane.service`；共享 Provider 目录在 systemd 沙箱中只读，只有状态与下载目录可写。安装完成前还会等待 Consumer 使用节点 token 成功访问一次控制面，不能再用“进程活着”冒充控制链路已通。`compute`/`storage` 节点自动扫描共享目录、同步 manifest/inventory、撤回已删除文件，同时轮询 consumer 计划；`controller`/`relay`/`site-gateway` 只运行 consumer。同步请求优先使用绑定该节点的 `X-Node-Token`，旧的 `X-API-Key` 仅保留兼容 CLI。所有带节点凭据的控制面请求都拒绝代理和重定向，远端明文 HTTP 直接失败。默认 `overlay` 模式绑定本机 Overlay 地址，明文 HTTP hop 由 WireGuard 加密。新增的 `token_tls_gateway` 模式默认关闭且只允许绑定 loopback，用于 Provider 端 TLS 终止和双 Relay 反向隧道；它仍要求动态节点 token、受管 tailscaled socket 和每次请求的 Provider peer 回读。该替代路径目前只有代码与部署模板，尚未部署或通过新的 1 GiB 实链验收，详见 [英国主发链路迭代方案](./GB_PRIMARY_LINK_ITERATION_20260726.zh-CN.md)、[香港历史基线](./TRANSFER_LINK_ITERATION_20260726.zh-CN.md) 和 [TLS 反向隧道部署方案](./deploy/data-path/README.zh-CN.md)。

`provider_server` 本身只提供 HTTP。若 endpoint 经过公网，必须在它前面配置 TLS 反向代理；在已验收的加密私网内也可以登记私网 HTTP 地址。

`/agent/health` 只返回不含文件数量的最小活性状态；`/agent/manifest` 与文件 `HEAD/GET` 都要求鉴权。动态传输 token 只授权指定内容，manifest 管理读取必须使用 Provider 自身凭据，并且仍应位于已验收私网或 TLS 反向代理 ACL 后。

若确实需要从远程 `/agent/manifest` 同步，使用独立的 `--manifest-token`（或 `VPSAGG_PROVIDER_MANIFEST_TOKEN`），不要复用控制面管理员凭据；客户端禁用代理/重定向并把响应限制为 16 MiB。

Consumer 常驻轮询使用自身 `X-Node-Token`。`--worker-id` 必须在服务重启后保持不变，`--output-dir` 也必须指向同一持久目录：

```bash
cd control-plane
.venv/bin/python -m app.agent.consumer_worker \
  --control-url https://control.example.com \
  --consumer-id consumer-uk-01 \
  --node-token '<consumer 的 X-Node-Token>' \
  --worker-id 'consumer-uk-01:primary' \
  --output-dir /var/lib/vpsaggregation/downloads \
  --lease-seconds 60 \
  --interval 5 \
  --pretty
```

稳定 worker ID 会让崩溃后重启的同一 worker 立即看到并续领自己仍持有的 `running` plan，不增加 attempt；换用另一个 worker ID 时必须等旧租约过期。Worker 会续租并刷新 Provider token，每 0.5–2 秒探测暂停/取消；暂停保留 `.part` 和原子 checkpoint，控制面执行 resume 后只补缺失块。取消会停止继续调度块，但不会自动删除本地临时文件。

传输的当前完整性和兼容边界：

- `<= 8 MiB` 的完整小文件使用单 Provider 普通 GET；中大文件或部分范围使用严格 HTTP Range，多源计划按块并发。
- Range 必须返回 `206`、匹配的 `Content-Range`、精确 `Content-Length`，且不允许内容编码；每块会依次尝试主 Provider 和备选 Provider。
- 标准 Provider 在扫描整文件 SHA-256 的同一遍 I/O 中发布自适应 `4–32 MiB` chunk hash（最多 4096 块），计划优先沿这些边界切块；因此常规文件的 checkpoint 在重启后可以先重读并校验再跳过。没有 chunk hash 的旧清单仍可依靠最终整文件 hash 完成全量传输，但 checkpoint 块会重下，不能把“长度没变”冒充安全续传。
- Provider 每次发送前都会用 `O_NOFOLLOW`、设备号、inode、大小和 ctime 回读目录项；扫描后被换成符号链接或另一文件会返回冲突，不会在旧 content hash 下泄漏新内容。Consumer 的 `.part` 与 checkpoint 同样拒绝符号链接并按 plan 隔离临时文件。
- 每个 Provider plan 最多携带 8 个不含凭据/查询串的 endpoint candidate。Consumer 先用 `HEAD`（Range 计划带 Range）验证公网、Overlay、relay/运维登记候选，再下载并在同 Provider 候选或备选 Provider 间切换；报告证据只保存 path type、候选序号、延迟和错误类，不保存 URL/token。
- 短期 HMAC token 绑定 provider、consumer、content hash、plan ID 和过期时间；Provider 同时要求 plan/consumer scope header。这里的 fallback 是已选 Provider 之间的块级 fallback，不表示 relay 数据面已部署。
- 完整文件组装后始终校验 SHA-256。部分范围只有在每个计划块都有 chunk hash 时才能达到 `chunk_hashes` 校验；缺少任一 chunk hash 时只能报告 `length_only`，不能把整文件 hash 当成部分范围 hash。
- 当前 chunked plan 使用 `.part` + 原子 checkpoint；带 hash 的已完成块在恢复时会重新验证。兼容的 legacy `whole_file` plan 走普通 GET，没有块级 checkpoint，进程中断后会从头下载。

0043 数据面门禁的上线顺序是硬约束：先摘流并停止全部 0042 API，执行
`alembic upgrade 20260722_0043`，确认 schema/readiness 后只启动 0043 API，最后才逐台滚动
Agent。0042 与 0043 控制面不能混跑；上面的兼容截止时间只用于 Agent 滚动，不能用来放宽
旧 API。迁移会先把旧 `available` 库存统一下架，当前进程必须带完整 runtime generation
重新声明后才会恢复调度。

## 当前下一步

当前生产进程报告 `20260729.0048.14` / `20260727_0048 (head)`。数据库、Redis和 Headscale 控制检查均为 `up`，后台协调 worker 正常运行；当前部署关闭了外部安全审计投递，因此 readiness 不包含 SIEM/WORM 检查。唯一 Owner 是 `fogmaly`，已有 TOTP，6 条旧设备会话已无损回填，JWT、Refresh、TOTP、恢复码已启用四套独立 v2 密钥，WebAuthn 已严格绑定 `https://vps.fogidc.com`。旧密码仍是 scrypt，下一次正确登录会自动升级为 Argon2id；当前尚未登记安全密钥，因此抗钓鱼高危操作强制开关仍保持关闭。0046 账号安全发布时的备份与同数据 PostgreSQL 副本迁移演练证据见 [0046 账号安全生产发布报告](./control-plane/AUTH_HARDENING_RELEASE_20260724.zh-CN.md)。

正式 device ticket、network enrollment、托管 network identity 和 5 分钟内 fresh data-plane 当前仍都是 `0`。`n.fogmaly.top` 的 DNS/TLS/Headscale 读回正常，但持久域名状态仍是 `draft`。Owner 下一步先在“账号安全”登记并实测日常、离线备用两把安全密钥，再开启 WebAuthn 高危操作强制；随后到“设备接入”签发第一张票据，在一台可操作的 Linux VPS 执行页面生成的命令。

接下来按这个顺序做 P5 实机验收：

- 先完成一台正式 VPS 的 `issued → claimed → approved → delivery_acknowledged → connected`，确认控制台显示 Overlay IP、Headscale provider ID、PAK/标签证据和数据面服务；再接第二台做真实文件传输。
- 在至少两个真实 Provider 和一个 Consumer 上验证大文件、fallback、worker 重启恢复和最终 hash，包括跨区域链路；随后再接入无公网设备并部署六个自建 Relay，验证 ACL、DNS 和撤销传播。
- 用上述 `--real` CLI 分别对真实 NAS WebDAV 和真实 S3 兼容后端验证最小权限、PUT/GET、Range 恢复、完整 hash、容量和错误语义；当前代码完成不代表这些后端已经接入。
- 完成备份、迁移门禁、告警、Agent 升降级和桌面/移动端验收。

长期计算调度、公共代码、真正 relay/NAT fallback、多主控和高级存储仍按路线图推进。
