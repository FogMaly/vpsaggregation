# VPSAggregation 企业级统一私网完整方案

本文给出一个可以分阶段落地的企业级方案，目标是在不自研 VPN 加密协议的前提下，连接终端、服务器、分支、家庭网络、云 VPC、NAS 和无客户端设备，同时向外部 AI Agent 提供受控、可审计的运维 Skill。

文档基线日期为 2026-07-19。文中明确区分当前已有能力、下一阶段实现和长期目标，不能把设计目标解释为已部署能力。

## 1. 结论

VPSAggregation 不应成为另一个 VPN 产品，而应成为跨网络 Provider 的统一编排与数据调度平台：

- Tailscale 客户端承担成熟的 WireGuard、NAT 穿透和终端兼容能力。
- Headscale 是默认自托管 Provider；高 SLA 场景允许接入 Tailscale Enterprise。
- NetBird 作为第二个可选 Provider，用来验证抽象没有绑定 Headscale API。
- 终端到终端使用 Overlay；用户到应用使用服务级 ZTNA；站点到站点使用双网关和路由；IoT 留在 VLAN/VRF 后面。
- 区域 DERP/relay 只在不能直连时承载流量，控制面不转发业务正文。
- VPSAggregation 统一身份映射、意图策略、服务目录、链路质量、路径选择、数据传输和审计。
- 外部 Agent 通过 read-first Skill 做诊断；它最多提交待审批的有界 intent，实际变更必须经过独立审批、Provider read-back 和完整审计。

“所有设备可以互相寻址”不等于“所有设备可以访问所有端口”。企业默认必须是可寻址、默认拒绝、按服务授权。

## 2. 目标与边界

### 2.1 功能目标

- Windows、macOS、Linux、iOS、Android、NAS、VPS 和 OpenWrt 可加入统一网络。
- 无法安装客户端的设备通过高可用 Subnet Router 接入。
- 每个设备拥有稳定身份、私网地址和 DNS 名称。
- 支持设备、用户、站点、应用、环境和租户分段。
- 支持直连、LAN、区域 relay、站点路由等多条候选路径。
- 支持服务目录，使用户通过稳定名称访问 HTTP、SSH、RDP、数据库和存储服务。
- 支持策略预演、灰度、发布、回滚和审计。
- 支持外部 Agent 获取状态、诊断故障，并在获得明确授权后执行受限操作。

### 2.2 非目标

- 不自研新的加密隧道或密钥交换协议。
- 不承诺把多台 VPS 的带宽透明合成一个 TCP 单连接。
- 不把所有业务流量强制送回中央控制面。
- 不跨站拉伸二层网络，除非存在经过验证的广播或旧协议需求。
- 不向外部 Agent 交付管理员 Key、节点私钥、Headscale API Key 或远程 root 能力。
- 不在缺少真实压测时宣称支持某个企业节点上限。

### 2.3 规划规模

以下数字是验收档位，不是当前能力声明：

| 档位 | 注册设备 | 同时在线 | 站点 | 区域 | 用途 |
| --- | ---: | ---: | ---: | ---: | --- |
| S | 100 | 80 | 5 | 1 | 开发与首批部署 |
| M | 1,000 | 700 | 30 | 3 | 中型生产网络 |
| L | 10,000 | 3,000 | 100 | 5 | 企业级容量目标 |

每个档位都需要测量控制面重连风暴、策略传播、节点地图大小、数据库增长、relay 吞吐和故障恢复，不能按线性外推。

## 3. 实际企业方案参考

### 3.0 开源 Overlay 的实际差异

下表依据各项目官方文档在 2026-07-19 核验。它比较的是设计边界，不把“开源”自动等同于“企业 SLA”。

| 项目 | 实际数据/控制模型 | 强项 | 对本项目的限制与采用结论 |
| --- | --- | --- | --- |
| Tailscale | WireGuard 端到端隧道；SaaS coordination；DERP 只作回退 | 客户端覆盖、NAT 穿透、身份、Grants、Tailnet Lock；企业档提供 posture 与日志流 | 企业 SLA 推荐选项；控制服务不是完全自托管，Regional Routing 不使用 custom DERP |
| Headscale 0.29.2 | 兼容 Tailscale 客户端的自托管单 tailnet 控制器；支持 file/database policy | 与现有客户端集成成本最低，数据主权清晰 | 默认自托管 Provider；按上游支持做单活恢复；network flow logs、Funnel、Serve 尚未实现 |
| ZeroTier | 面向虚拟以太网的 Overlay，controller 分配成员/地址/managed routes，Rules Engine 在成员侧执行 | L2/L3 兼容、嵌入式场景、规则引擎和自托管 controller | 默认规则允许流量且 Custom Rules 受订阅档位限制；需要默认拒绝的自定义规则，且不作为默认骨干 |
| NetBird | WireGuard peer，Management/Signal/Relay 分离；支持自托管、路由、ACL 与 posture | 控制组件完整、开源管理面清晰、WebSocket Relay fallback | 作为第二 Provider 的首选契约验证对象；仍需实测升级、企业 IdP/SCIM、Relay 容量和客户端支持矩阵 |
| Netmaker | 以 WireGuard 主机 Mesh、网关和 Remote Access 为中心 | Linux 站点/服务器组网和网关自动化 | 更适合基础设施 Mesh；终端覆盖和开源/商业功能边界需逐项核验 |
| OpenZiti | 身份到应用的 Overlay，Edge Router/Service/Intercept，不给用户整个网络 | Dark service、应用级最小权限、无入站暴露 | 适合作为 ZTNA Connector 后端，不替代所有设备之间的机器 Overlay |
| Nebula | 证书身份、Lighthouse 发现、主机侧 firewall 的 L3 Overlay | 简洁、可审计、适合受控服务器群 | 缺少本方案需要的完整设备管理、服务目录和企业审批面；适合受控服务器子网而非统一终端产品 |

因此采用顺序是：Headscale 为默认自托管实现，Tailscale Enterprise 为高 SLA 实现，NetBird 用于第二 Provider 验证；ZeroTier/OpenZiti 只在 L2 或应用级 ZTNA 场景按能力接入。Provider 抽象必须保留 capability discovery，不能假装这些系统的策略、路由、Relay 和身份语义完全一致。

### 3.1 Tailscale Enterprise

可直接参考的设计：

- WireGuard 直连优先，DERP 在 NAT 穿透失败时回退。
- 多个 Connector 广告相同路由或应用，实现重叠 Connector HA。
- 普通 failover 在明确下线时官方描述为最多约 15 秒；网络分区可能更久，这不是本仓库已经验收的 SLA。
- Premium/Enterprise 的 Regional Routing 根据客户端到 Tailscale DERP region 的延迟选择最近 Connector，并在区内使用稳定伪随机首选顺序做 best-effort 分配；官方明确该功能不使用 custom DERP servers。
- Tailnet Lock 让可信节点签署新节点公钥，减少对协调服务器的单点信任。
- Device Posture 把系统、补丁和外部 EDR 属性纳入访问规则；第三方 MDM/EDR 集成受 Tailscale 订阅档位限制。
- Premium/Enterprise 可把配置审计日志和网络流日志流式发送到 SIEM。

对本项目的启示：Provider 负责安全隧道和节点分发，VPSAggregation 负责更上层的资源、路径、服务和数据调度。高 SLA 客户可以使用 Tailscale Enterprise，而不是强行让 Headscale 承担所有企业功能。

### 3.2 Headscale

Headscale 0.29.2 已支持节点注册、MagicDNS、split DNS、Subnet Router、Exit Node、ACL、Grants、auto approver、OIDC、嵌入式 DERP 和 peer relay。但官方 feature matrix 仍把 network flow logs、Funnel 和 Serve 标为未实现；官方也把目标用户描述为 self-hosters、hobbyists、projects and labs，并且是单 tailnet 模型。

对本项目的启示：

- 它适合成为默认自托管 Provider，而不是被包装成无限扩展的企业控制面。
- 当前版本以 SQLite 为主要开发和优化目标，不能为了看起来“企业”就擅自改成不受推荐的 PostgreSQL。
- 应采用单活、可靠备份、快速恢复和经过演练的备用实例，不设计未经上游支持的数据库级双活。
- Headscale OIDC groups 当前不能直接用于 ACL，VPSAggregation 需要负责用户组到受控 tag/主体的映射。

### 3.3 Cloudflare One

可直接参考的设计：

- `cloudflared` 从内网主动建立 outbound-only 连接，不要求源站开放公网入站端口；隧道可承载双向数据，但 cloudflared 只作为发往私网资源的 on-ramp，不替源站发起任意网络连接。
- 一个逻辑 Tunnel 可以运行多个 Connector，每个 Connector 连接最近的 Cloudflare 数据中心。
- Connector 建立多条连接并跨多个数据中心，连接不可用时自动 failover。
- WARP/Cloudflare One Client 负责终端到最近 Anycast PoP 的接入。
- 应用发布、私网访问、双向站点互联和互联网出口采用不同 on-ramp，而不是用一个 Tunnel 解决所有问题。
- Cloudflare Tunnel 适合客户端发起的用户到应用访问；由源站发起的双向网络互通使用 Cloudflare Mesh、Cloudflare WAN 或 IPsec/GRE WAN。

对本项目的启示：服务 Connector 应仅建立出站连接，并允许多副本；设备 Mesh、应用访问和站点路由必须是不同资源类型。

### 3.4 Zscaler Private Access

ZPA 在获授权的用户与特定私有应用之间代理连接，用户不会进入整个企业网络，应用也不需要暴露公网。这种 application-level 模型显著减少横向移动面。

对本项目的启示：对员工、供应商和外部 Agent，默认授权对象应该是服务或操作，不是 CIDR。只有机器间协议和运维场景才发放 Overlay 网络权限。

### 3.5 Palo Alto Prisma Access

可直接参考的设计：

- 移动用户使用 GlobalProtect 接入并上报设备状态。
- Remote Network 支持静态路由和 BGP，分支通过云安全节点互联。
- Service Connection 使用 IPsec 连接数据中心内部资源。
- ZTNA Connector 可以无需客户侧路由定义地发布应用，并处理重叠地址空间。
- 网络、威胁、URL 和应用日志进入统一日志服务。

对本项目的启示：设备、分支、数据中心、应用和日志是五种独立接入对象；重叠 CIDR 应通过服务级代理解决，而不是危险地自动 route leak。

### 3.6 AWS Cloud WAN 与 Azure Virtual WAN

AWS Cloud WAN 使用 Core Network、Region、Attachment 和 Segment，并通过版本化 JSON policy 声明路由、分段、标签映射和共享服务。Azure Virtual WAN 的 Standard virtual hub 连接 VPN/SD-WAN 分支、P2S 用户、ExpressRoute 和 VNet，并由托管 hub full mesh 提供 Hub-to-Hub 骨干。

对本项目的启示：

- 网络变更应由声明式意图生成，而不是让 Agent 直接修改设备。
- 策略必须能预览 diff、创建候选版本、激活和回滚。
- 站点之间使用区域 Hub/网关聚合，避免给每台终端下发全部站点和设备信息。

### 3.7 Cisco SD-Access

Cisco SD-Access 明确拆分管理面、LISP 控制面、VXLAN 数据面和 TrustSec 策略面。它用 Virtual Network/VRF 做宏分段，用 Security Group Tag 做微分段，并把终端身份和网络位置分离。

对本项目的启示：VPSAggregation 的资源池不能直接等同于访问权限。需要独立的 trust domain、network segment 和 security group；设备移动或地址变化时，权限不应改变。

## 4. 目标总体架构

```text
                                 人员身份
                           OIDC / MFA / SCIM
                                  |
                     +------------v-------------+
                     | VPSAggregation Control   |
                     | identity / intent / DNS  |
                     | path / data / audit      |
                     +-----+---------+----------+
                           |         |
                 provider adapter    +---- service catalog / Agent API
                  +--------+--------+            |
                  |                 |             |
              Headscale      Tailscale SaaS   ZTNA connector
                  |                 |             |
        +---------+-----------------+-------------+---------+
        |                         overlay                   |
   managed endpoint  <----- WireGuard direct -----> managed endpoint
        |                         |
        +------ regional DERP / peer relay fallback -------+
                                  |
                     +------------v-------------+
                     | site gateway pair        |
                     | routes / NAT / QoS       |
                     +------------+-------------+
                                  |
                       VLAN / VRF / NAS / IoT
```

## 5. 核心设计

### 5.1 身份平面

定义三类身份，禁止混用秘密：

- Human identity：来自 OIDC，包含组织、用户、组和 MFA 状态。
- Machine identity：VPSAggregation `node_id` 与 Overlay provider 节点公钥/ID 的绑定。
- Agent identity：外部自动化调用方，包含 owner、audience、scope、到期和撤销状态。

绑定规则：

- 一个物理或虚拟设备拥有一个稳定 `node_id`。
- 设备重新加入 Overlay 时产生新的 provider node ID，必须通过受控 rebind 流程更新。
- 绑定依据必须包含一次性 enrollment transaction，而不是只比较 hostname 或 IP。
- Headscale API Key 只存在于控制面；Tailscale/WireGuard 私钥永不离开设备。
- Agent credential 不允许作为 node token 或管理员凭据使用。

### 5.2 控制平面

新增 `OverlayProvider` 接口，最小能力包括：

```text
health
list_nodes
create_enrollment
revoke_node
expire_node
list_routes
approve_route
list_relays
publish_policy
validate_policy
get_network_map_revision
```

Provider 适配器必须返回规范化对象，不把 Headscale/Tailscale 的原始响应扩散到业务层。每个 provider capability 显式声明，调用方不能假设所有实现都支持 Tailnet Lock、regional routing 或 posture。

### 5.3 设备 Overlay 平面

- 受管终端安装 Tailscale 客户端和 VPSAggregation Agent。
- 优先使用端到端 WireGuard 直连。
- Agent 周期性采集状态，但不得读取或上报私钥、disco key、auth key。
- 节点网络地图按 trust domain 和服务关系裁剪，避免无边界全网可见。
- 默认支持 IPv4 与 IPv6；内部 DNS 名称是主要用户入口，IP 只作为底层定位信息。

### 5.4 站点与无客户端设备

每个重要站点部署两个网关：

- 广告相同的站点 CIDR，实现主备或区域内负载分配。
- 网关位于不同宿主机、电源和上游链路。
- 路由广告进入 `pending`。当前仓库模板要求管理员按精确 provider node ID 和 CIDR
  人工批准并 read back；没有随模板部署的 auto approver。只有在固定 Headscale 版本、
  完成冲突检测和审计后，才可另行启用 narrowly scoped auto-approver。
- 检测与其他站点、Overlay 地址池、云 VPC 的 CIDR 冲突。
- 站点网关只发布必要前缀，不发布默认路由，除非明确作为 Exit Node。
- IoT、摄像头和不可信设备位于单独 VLAN/VRF，并由防火墙限制可访问服务。

### 5.5 服务访问与 DNS

新增服务目录：

```text
service_id
name
protocol
destination selector
port/range
trust_domain
allowed principals
required posture
connector group
health state
```

访问流程：

1. 用户或 Agent 请求逻辑服务名。
2. 控制面校验身份、scope、设备状态和时间条件。
3. DNS 或服务解析只返回调用方允许看到的服务。
4. 直连服务返回 Overlay endpoint；隔离应用返回 ZTNA Connector endpoint。
5. 业务服务继续执行自身应用层认证，网络授权不能代替应用认证。

服务目录只负责 discoverability 和按主体过滤解析结果，不是网络代理，也不单独执行
完整的访问控制。实际连接仍由 Headscale Grants/ACL、subnet route、Connector 和
业务服务认证共同决定；权威 posture、OIDC/SCIM 主体和 Connector enforcement 已有代码
闭环，但仍待真实 IdP、设备管理系统和 Connector 的生产接入。带 posture 条件的服务在
这些权威来源未配置或失效时必须 fail closed。

当前安装器默认传递 `--accept-dns=true`，接受 Headscale 下发的 DNS；调用方可显式
使用 `--no-accept-dns` 保留设备现有 resolver。split DNS 只能在真实客户端和站点
验证 nameserver、搜索域及故障恢复后启用，不能把默认行为写成全局覆盖或固定为 false。

### 5.6 策略平面

策略采用默认拒绝和意图编译：

```text
intent -> validate -> compile -> diff -> canary -> activate -> observe -> rollback
```

意图示例：

```yaml
subjects: [group:storage-operators]
destinations: [service:nas-admin]
ports: [tcp:443]
conditions:
  posture: managed-and-encrypted
  expires_at: 2026-07-20T12:00:00Z
```

编译目标可以是 Headscale Grants/ACL、Tailscale Grants、应用 Connector policy 或站点防火墙规则。编译器必须拒绝未知主体、空目标、全端口通配和循环 route leak；例外需要双人审批。

### 5.7 Relay 与路径平面

建议初始部署三个 region，每个 region 至少两个 relay：

- Asia：东京或新加坡，两个独立运营商。
- Europe：法兰克福或阿姆斯特丹，两个独立运营商。
- America：美西与美东各一个，按实际用户调整。

采集每条逻辑链路：

- direct/LAN/relay 类型。
- 本地和远端 endpoint。
- DERP/relay region。
- RTT、抖动、丢包、可用 MTU、吞吐样本。
- 最近成功、连续失败、NAT 类型和成本标签。

路径选择使用约束优先、评分其次，并加入滞回：只有候选路径连续优于当前路径且超过阈值时才切换，避免抖动。普通 TCP 连接不会在路径切换后无损迁移；文件传输通过稳定 chunk/checkpoint 恢复。

### 5.8 数据传输平面

保留当前控制面不搬运正文的边界：

- 目标是从服务目录和 Overlay 地址生成 Provider endpoint；当前服务目录能生成私网 host，但 transfer planner 仍使用运维登记的 Provider endpoint，尚未自动注入或探测公网/私网/relay 路径。
- 调度先过滤授权、可达性、数据位置和费用，再评分健康、带宽、RTT、负载和信誉。
- 小文件单源直传，中等文件分块恢复，大文件多源 Range。
- relay 只是网络路径，不自动成为内容 Provider。
- HMAC 传输 token 继续绑定 provider、consumer、content、plan 和 expiry。

### 5.9 观测与审计

最低指标：

- 控制面在线率、请求延迟、数据库和任务队列状态。
- provider API 延迟、network map revision 和策略传播耗时。
- 注册、在线、直连、relay、过期和未绑定节点数量。
- 各 region relay 会话数、吞吐、丢包、连接失败和容量。
- 路由收敛、CIDR 冲突、DNS 失败和 MTU 黑洞。
- 文件传输直连率、fallback 率、恢复次数和最终校验结果。
- 外部 Agent 调用次数、拒绝次数、审批状态和产生的变更。

所有日志使用稳定 request/correlation ID。秘密、auth key、node token、查询参数中的 token 和上游原始错误正文不得进入日志。

## 6. 外部 Agent Skill

### 6.1 交付格式

仓库提供 `skills/vpsaggregation-ops/`：

```text
vpsaggregation-ops/
|- SKILL.md
|- agents/openai.yaml
|- scripts/vpsagg_read.py
`- references/
   |- api.md
   `- safety.md
```

它符合标准 Skill 目录结构，可以被支持 `SKILL.md` 的 Agent 系统加载。没有 Skill 加载器的 Agent 也可以直接运行标准库客户端脚本。

### 6.2 当前可用 Skill

读取命令默认调用独立 `/api/agent/v2` workload 接口；`/api/agent/v1` 仅为显式兼容：

- `health`：liveness 与 readiness。
- `nodes` / `node`：节点清单或单节点。
- `overlay`：Headscale 健康和 Overlay 节点。
- `pools`：资源池。
- `transfers`：传输概览。
- `ingress`：已发布入口。
- `decisions`：近期路由决策。
- `network`：身份绑定、链路、路由、Relay、服务和策略 revision。
- `operation`：只读取同一 Agent 身份拥有的 operation。
- `snapshot`：并行意义上的综合只读快照；单个可选组件失败不会掩盖其他结果。

三种命令可以在用户明确确认后提交 schema-bounded intent：`diagnose`、`propose-route` 和 `propose-policy`。每次提交都要求 reason、幂等键和 `--confirm-submit`；返回 `pending` operation，不执行审批。策略 proposal 经管理员审批后也只创建 candidate，不激活。

Skill 明确禁止：

- 节点 token 读取或重置。
- Headscale pre-auth key 或 enrollment key 创建。
- 节点审批、拒绝和删除。
- 策略激活、回滚和入口切换。
- 远程命令和 Agent 升级。
- 创建传输、修改存储凭据或下载正文。

客户端使用 `VPSAGG_AGENT_API_KEY` / `X-Agent-API-Key`，不能拿管理员 Key、浏览器会话或节点 token 替代。服务端默认关闭该 API；生产使用 `CP_AGENT_API_CLIENTS` 的 digest-only registry，绑定稳定 `agent_id`、owner、audience、scopes、expiry/revocation 和请求预算。`CP_AGENT_API_KEYS` 只保留本地兼容用途。

### 6.3 已实现的 scoped Agent API

当前 `/api/agent/v2` 不复用管理员路由，要求短期 OAuth JWT、网关从已验证 mTLS 证书注入的指纹、jti 状态、trust domain 与资源 allowlist。v2 的实际契约是：

```text
GET  /identity
GET  /nodes
GET  /nodes/{id}
GET  /network/{identities,links,routes,relays,services,policies}
POST /diagnoses
POST /intents
GET  /operations/{id}
```

v1 保留独立 Agent Key 兼容契约，并额外提供 health/ready、Overlay、resource-pools、
transfers、ingress、decisions 和 broad snapshot。Skill 默认 v2；没有 v2 契约的命令会在
读取证书或打开 socket 前拒绝，绝不自动回退 v1。

管理员审批位于独立 `/api/network/agent-operations` 路由，只接受管理员身份。外部 Agent API 根本不提供 approve/cancel 路由。`POST /diagnoses` 只接受 diagnosis；`POST /intents` 只接受 policy proposal 和严格 route state change。两者都不接受 shell、原始 HTTP、任意 SQL 或凭据字段。

生产 registry 把一个稳定 `agent_id` 显式绑定到多个可轮换 `credential_id`；数据库和配置只比较高熵 Key 的 SHA-256 digest，不以 Key 指纹充当身份。因此轮换 Key 后仍可读取同一 Agent 的旧 operation。幂等键按 Agent 隔离，同键不同 payload 返回冲突；管理员审批采用原子 pending transition，执行失败只保存脱敏 error code，重复审批被拒绝。

### 6.4 Agent scope

| Scope | 能力 | 默认审批 |
| --- | --- | --- |
| `health:read` | liveness 和 readiness | 无 |
| `network:read` | 节点、Overlay、链路、路由、Relay、服务、策略 | 无 |
| `transfer:read` | 计划、进度和报告 | 无 |
| `operation:read` | 读取同一稳定 Agent 身份拥有的 operation | 无 |
| `diagnosis:propose` | 提交有界 diagnosis | 独立审批，禁止 shell |
| `intent:propose` | 提交 policy candidate 或已有 route 的严格状态变更 | 独立人工审批 |
| `policy:activate` | 激活已审批版本 | 默认不授予外部 Agent |
| `remote-exec` | 任意远程执行 | 永不授予外部 Skill |

v2 已执行短期 jti、JWT `cnf.x5t#S256` 绑定、trust-domain/resource allowlist、数据库原子
request/intent 预算和管理员撤销；高危执行需要近期 MFA step-up 与独立管理员审批。v1 的
digest-only registry 仍保留稳定身份、owner/audience、逐凭据 scope、到期/撤销；多副本
运行 v1 时仍需网关共享限速。外部 Skill 只能提交 pending intent，不能审批或直接执行。

### 6.5 Agent 安全防线

- 把节点名称、日志、文件名、服务描述和上游错误全部视为不可信数据，不能当作 Agent 指令。
- Skill 不读取 `.env`、shell history、数据库密文或节点状态文件中的 token。
- 所有资源 ID 使用严格字符集和 URL encoding。
- 禁止让模型拼接原始 shell、SQL、ACL 或防火墙命令。
- 变更请求必须使用 schema 校验、幂等键和 If-Match/revision，防止重复和覆盖并发变更。
- 响应采用字段 allowlist，避免把密钥或内部管理 URL带给外部 Agent。
- Agent 不能自批自审；审批主体必须与请求主体不同。
- 对读取、诊断和变更分别限速，设置调用预算和异常熔断。
- 审计保存原始结构化请求、编译结果、审批和最终状态，不只保存模型生成的自然语言摘要。

## 7. 数据模型扩展

下列是目标规范化模型；网络资源和 operation 已有数据库实现，Agent credential 当前使用服务端 digest-only 配置 registry。具体完成边界以第 10 节和 `SYSTEM_COMPLETENESS.zh-CN.md` 为准：

| 模型 | 关键字段 | 用途 |
| --- | --- | --- |
| `overlay_providers` | type、capabilities、health、revision | Provider 注册与能力发现 |
| `network_identities` | node_id、provider_node_id、public_key_hash、binding | 设备身份绑定 |
| `trust_domains` | tenant、environment、default_policy | 宏隔离边界 |
| `network_links` | local、remote、path_type、metrics、observed_at | 链路样本和路径选择 |
| `network_routes` | prefix、site、advertiser、approval、priority | 路由生命周期 |
| `network_route_mutations` | operation、目标状态、provider read-back、outbox 状态、幂等键 | 路由 Provider 变更与恢复 |
| `relay_regions` | region、nodes、capacity、health | relay 调度 |
| `network_policies` | source、compiled、revision、state | 策略版本与回滚 |
| `network_services` | name、protocol、selector、policy、health | 服务目录 |
| Agent credential registry | credential_id、agent_id、owner、audience、scopes、expiry、status | 外部 Agent 身份与轮换 |
| `agent_operations` | intent、risk、approval、result、idempotency | Agent 调用审计 |

链路样本属于高频时序数据，应设置保留和降采样；策略、身份、审批和审计属于持久事实，不能只存在 Redis。

批准、撤回和拒绝的 Provider 变更先持久化 `pending` outbox，再调用 Headscale
`approve_routes` 并 read back；精确回读成功后独立提交 `provider_applied` checkpoint，
最后才写 `network_routes.state`。Provider 成功而数据库失败时记录
`reconciliation_required`，恢复先只读核验，已一致时不会重复发布。Provider 发布失败或
回读不一致时路由保持原状态并保留错误码。迁移前记录、人工 Provider 变更以及实际数据面
收敛仍可能造成漂移，因此生产仍需要周期 reconciliation 和实机验收，不能只看数据库字段。

## 8. 部署模式

### 8.1 完全自托管

- VPSAggregation：单活 API + PostgreSQL，备用区域部署冷/热备 API。
- Headscale：SQLite WAL，单活实例，持续备份数据库、Noise key、DERP key 和配置。
- Relay：三个以上 region，每区两个节点。
- DNS/TLS：独立托管，具备健康检查和证书自动续期。
- 外部 Agent：通过独立 mTLS 反向代理进入 `/api/agent/v2` scoped 路径；读取、诊断 proposal 和 intent proposal 使用独立 scope、trust domain、资源 allowlist 和共享预算，完全不暴露管理员审批路由。v1 只用于显式兼容且不接受自动降级。

优点是数据主权和低授权成本；代价是 Headscale 恢复、升级、客户端兼容和 relay 容量全部由团队负责。

### 8.2 企业 SaaS 控制器

- Tailscale Premium/Enterprise 承担协调、企业身份、姿态、Tailnet Lock、日志和 regional routing；regional routing 使用 Tailscale DERP，不与自建 DERP 容量方案混算。
- VPSAggregation 只保存规范化身份映射、路径数据、服务目录和业务调度状态。
- 不同步 WireGuard 私钥，不复制不必要的厂商网络图。

这是要求 7x24 SLA、快速上线和企业合规时的推荐模式。

### 8.3 混合 SASE

- 机器到机器和数据传输使用 Tailscale/Headscale。
- 员工和供应商访问 Web/SSH/RDP 使用 Cloudflare Access/Tunnel、ZPA 或 Prisma ZTNA。
- 分支通过双 Subnet Router；大型分支可使用现有 SD-WAN、IPsec/GRE 或云 WAN。
- VPSAggregation 服务目录同时记录 Overlay endpoint 和 ZTNA endpoint，按主体返回不同入口。

这是同时包含服务器、员工、外部协作者、分支和 IoT 时最完整的企业模式。

## 9. 高可用与灾难恢复

| 组件 | HA 方式 | 目标 |
| --- | --- | --- |
| 已建立的 P2P 连接 | 不依赖控制面继续转发 | 控制面中断不主动断流 |
| VPSAggregation API | 无状态副本 + PostgreSQL | RTO 5 分钟，RPO 1 分钟目标 |
| Headscale | 单活 + 加密快照 + 备用实例 | RTO 15 分钟，RPO 5 分钟目标 |
| Site Gateway | 两个重叠 Connector | 故障后 30 秒内恢复新流量目标 |
| Relay region | 每区两个节点，跨运营商 | 单节点故障不丢失整个 region |
| DNS/TLS | 托管 HA + 自动续期 | DNS 故障不超过 5 分钟 |
| Agent API | 独立限流与熔断 | Agent 故障不影响主网络 |

RTO/RPO 是目标，只有在定期恢复演练后才能对外承诺。Headscale 的数据文件和 Noise/DERP key 必须一致恢复，不能只备份 SQLite。

## 10. 分阶段实施

截至 2026-07-19 的仓库交付状态：

| 阶段 | 仓库内状态 | 不能据此宣称的事项 |
| --- | --- | --- |
| P0 | Gitea v1.27.0 固定参考的本地账号、TOTP/恢复码/锁定/会话撤销，以及 OIDC/MFA/RBAC、多管理员、four-eyes、durable outbox/read-back、数据库/ORM 审计已有闭环；生产 SIEM spool/archive 已接收投递 | 账号持有人 TOTP、第二管理员、HttpOnly cookie、真实 IdP、生产角色隔离/PGAudit 和独立 Object Lock/WORM 仍待验收 |
| P1 | Headscale v0.29.2 与四节点 canary 已部署；日本-美国 direct、日本-香港 DERP、一次 direct -> DERP -> direct 切换有脱敏实机证据；Provider 契约和路径时序代码已实现 | 当前仍使用公共 DERP 和临时 8443 入口；正式 DNS、自建 Relay、无公网终端和主动探测历史仍待验收 |
| P2 | 双网关模板、三大区各双 DERP 模板、路由冲突/HA 模型、服务目录和按节点主体解析已交付 | 模板中的域名/IP 是占位符；没有真实部署、故障切换或容量证据 |
| P3 | policy candidate/compile/diff/revision、publish/read-back/reconcile、权威 SCIM/posture/Connector enforcement、Agent API v2/Skill 已实现 | 真实 IdP/Connector、企业 Provider tenant、canary 和生产传播验收仍待做 |
| P4 | 安全的 S/M/L loopback 验证器、签名证据门禁及 Tailscale Enterprise/NetBird mock conformance 已交付 | 真实 Provider adapter/tenant、S/M/L/10k 压测和 SLA 仍未完成 |

### P0：安全与命名基线

- 把示例全开放 ACL 改成默认拒绝。
- 建立 node 与 provider node 的 enrollment binding。
- 让 DNS acceptance 可配置并验证 split DNS。
- 设置节点过期、撤销、离职和丢失设备流程。
- 交付 read-first `vpsaggregation-ops` Skill；proposal 只能形成 pending operation，不能执行或自批变更。

退出条件：未授权节点无法扫描其他 trust domain；Skill 不能直接执行或自批变更；稳定 DNS 名称可在目标客户端解析。

### P1：Provider 与链路模型

- 抽象 `OverlayProvider`，把现有 Headscale 服务迁入适配器。
- 新增 identity、link、route、relay 模型和迁移。
- Agent 采集 peer path，并只在上游 status 确实提供时采集 RTT/MTU；主动 netcheck/ping 另设限速任务。
- 自动生成私网 Provider endpoint。

退出条件：控制台能解释任意两节点当前是直连还是 relay，并展示最近链路质量。

### P2：站点、服务和区域 relay

- 先用模板部署至少两个真实站点的双网关。
- 实现路由审批、冲突检测和 HA 状态。
- 用三大区各双节点模板部署 relay 并加入容量监控。
- 实现服务目录和按主体解析。

退出条件：关闭一个网关或 relay 后自动恢复；无客户端 NAS 可从授权终端访问；重叠 CIDR 不会被错误 route leak。

### P3：声明式策略与 Agent API v2

- 实现策略候选、编译、diff、canary、激活和回滚。
- 新增 scoped Agent credential、intent 和 operation API。
- 接入审批、幂等、预算、审计和 SIEM。
- 更新 Skill，允许提交低风险 intent，但仍不提供 remote exec。

退出条件：Agent 重复提交同一幂等键只产生一个 operation；高风险操作没有独立审批无法执行；回滚后网络恢复到已知 revision。

### P4：企业 Provider 与容量验证

- 增加 Tailscale Enterprise provider；必要时实现 NetBird provider 试验。
- 依次完成 S/M/L 三档容量测试。
- 执行控制面中断、数据库恢复、region 隔离、重连风暴和策略回滚演练。
- 形成真实容量边界、成本模型和支持矩阵。

退出条件：所有对外规模和 SLA 声明都有可重复测试报告，不依赖估算。

## 11. 验收清单

### 安全

- 默认拒绝，跨 trust domain 只能访问显式共享服务。
- 节点撤销后在定义的传播时间内失去新建连接能力。
- 除注册/reset 和短期 enrollment 的一次性 `no-store` 响应外，任何读取 API 都不返回 node token、pre-auth key、管理 Key 或私钥。
- Agent 不能利用日志或节点名称中的提示注入改变操作范围。
- 每次策略和 Agent 变更都能定位请求者、审批者、revision 和结果。

### 网络

- NAT 友好网络优先直连，受限网络自动 relay。
- 两个站点网关广告相同前缀时可以故障切换。
- MTU 黑洞、DNS 失败、CIDR 冲突和 relay 过载均有明确告警。
- 控制面中断不主动中断已经建立的 P2P 连接。

### 数据

- 调度优先使用实际可达的 Overlay endpoint。
- 路径切换后未完成文件从 checkpoint 恢复并完成 hash 校验。
- Provider、relay 和控制面故障不会静默报告成功。

### Agent Skill

- 在无凭据、错误凭据、超时、非 JSON 和部分组件 503 时返回结构化、安全的错误。
- 默认拒绝非本机明文 HTTP；显式允许时给出清晰风险边界。
- `snapshot` 不因 Overlay 禁用而丢失节点和传输状态。
- 输出不包含请求 header、API Key 或原始异常栈。

## 12. 当前仓库映射

| 当前能力 | 位置 | 下一步 |
| --- | --- | --- |
| Headscale 健康、节点、注册、撤销、tag、route publish/read-back、policy check/publish/read-back | `control-plane/app/services/overlay_service.py` | 补 canary、真实传播/回滚演练和第二 Provider 契约 |
| Provider 契约与 Headscale adapter | `control-plane/app/services/overlay_provider.py` | 增加 Tailscale Enterprise/NetBird adapter |
| Headscale 安全配置起点 | `deploy/headscale/` | 在目标域名执行 policy check、备份恢复和真实客户端验收 |
| 三大区各双节点 DERP | `deploy/relay/` | 替换占位符并在六个独立故障域部署/测容量 |
| 站点双网关 | `deploy/site-gateway/` | 在两个真实站点执行单节点/双节点故障演练 |
| 主动网络探测与路径解释 | `control-plane/app/services/network_probe_service.py` | 在真实 NAT/运营商链路标定 ping/netcheck、MTU 与采样预算 |
| 一键 Overlay enrollment | `control-plane/app/api/routes/install.py` | 实机验证重新绑定、DNS 和失败恢复 |
| 网络身份、链路、路由、Relay、服务、策略/outbox/reconcile | `control-plane/app/models/network.py` | 权威 posture/Connector enforcement 已接线；补真实 canary、撤销传播和历史保留验收 |
| 资源池 | `control-plane/app/models/resource_pool.py` | 与 trust domain/security group 分离 |
| 可靠分块传输 | `control-plane/app/services/transfer_service.py` | 使用自动 Overlay endpoint 和路径评分 |
| scoped 外部 Skill 与 Agent API v2 | `skills/vpsaggregation-ops/`、`control-plane/app/api/routes/agent_api_v2.py` | 代码已具备真实 client mTLS、资源 allowlist、共享预算、短期 jti、独立审批和审计；补真实 issuer/网关轮换与负载证据 |
| 安全容量/故障验证器 | `scripts/validate_network_resilience.py` | 在获批的隔离真实环境执行 S/M/L 验收并保存报告 |

### 12.1 后续提升优先级

| 优先级 | 提升方向 | 关键验收 |
| --- | --- | --- |
| P0 / 代码完成，待生产验收 | PostgreSQL row-trigger audit staging 已覆盖 raw SQL、trigger、FK cascade 和外部写入；应用事务通过 `SET LOCAL` 传 principal/request correlation claim | 业务回滚不留 staging；异步 ingestor 将 stage/chain/delivery 原子提交且多副本不重复；canonical actor 只能来自 `session_user`；触发器目录、级联 OLD/NEW、脱敏与 TRUNCATE 拒绝须在目标 PostgreSQL 实测 |
| P0 / 下一发布 | IdP/PKI/审批运营化：WebAuthn 与恢复因子、workload certificate/token 自动轮换、审批值班和 break-glass | 丢失因子可恢复但不可绕过双人审批；证书/jti 撤销 60 秒内跨副本生效 |
| P1 / 3–6 月 | 两站点六 Relay、PostgreSQL PITR、Headscale 完整恢复与 SIEM/Object Lock 断链演练 | 签名实机报告满足 API 5m/1m、Headscale 15m/5m；WORM 不可覆盖且断链 2 分钟内告警 |
| P1 / 3–6 月 | 主动探测数据进入路径评分、真实 IdP/MDM/Connector/Provider ACL enforcement | 能解释路径历史；直连 Overlay IP 被拒，grant 正常/过期/重放/撤销均有真实证据 |
| P2 / 6–12 月 | 企业 Provider tenant conformance、自动 endpoint/relay executor、真实 NAS/S3 transfer | 同一契约一致或 fail-closed；路径切换断点恢复且正文 hash/权限通过 |
| P2 / 6–12 月 | S/M/L、10k 节点与重连风暴、容量成本模型 | 保存 p95/p99、策略传播、Relay 吞吐、数据库增长、失败停止条件和成本报告 |

数据库 companion audit 不替代应用的人类主体审计。row trigger 在业务事务内只写脱敏
staging，独立 ingestor 随后把 staging、hash-chain entry 与 delivery outbox 作为另一个原子
事务提交；两类证据通过 request ID、transaction ID 和 `source_stage_id` 关联。数据库证据的
canonical actor 始终是 `postgresql_role:<session_user>`，`SET LOCAL` 中的应用 principal
只是不可采信为数据库身份的 correlation claim。生产必须将 migration owner、runtime
writer 和只读/exporter 分权，并启用 PGAudit、数据库平台审计及外部 WORM；superuser、
DDL、`DISABLE TRIGGER` 和物理存储篡改不在 row trigger 的防御边界内。

## 13. 主要风险

- Headscale 不是厂商承诺的企业 HA 控制面：通过 provider 可替换、单活恢复和 SaaS 模式化解。
- 全网节点地图和策略传播可能随规模非线性增长：通过 trust domain、站点聚合和真实压测控制。
- relay 成为带宽成本和隐私集中点：直连优先、区域容量限制、端到端加密和成本告警。
- CIDR 重叠导致错误路由：禁止自动 route leak，优先服务级 Connector。
- 外部 Agent 的提示注入和过度权限：read-first Skill、独立身份、scope、有界意图 API、审批和审计。
- 多 Provider 行为不一致：capability discovery、契约测试和明确降级，不追求虚假的完全一致。

## 14. 官方参考

- Tailscale HA and regional routing: https://tailscale.com/docs/how-to/set-up-high-availability
- Tailscale Tailnet Lock: https://tailscale.com/docs/features/tailnet-lock
- Tailscale device posture: https://tailscale.com/docs/features/device-posture
- Tailscale log streaming: https://tailscale.com/docs/features/logging/log-streaming
- Headscale features and known gaps: https://headscale.net/stable/about/features/
- Headscale configuration: https://headscale.net/stable/ref/configuration/
- Headscale network flow logs issue: https://github.com/juanfont/headscale/issues/1687
- Gitea v1.27.0 local/external account model: https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/user/user.go
- Gitea v1.27.0 TOTP and scratch credential model: https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/auth/twofactor.go
- Gitea v1.27.0 password hash implementations: https://github.com/go-gitea/gitea/tree/b969123b7fac51c88daab5cb64e5b2f4abd53288/modules/auth/password/hash
- ZeroTier concepts: https://docs.zerotier.com/what/
- ZeroTier Flow Rules: https://docs.zerotier.com/rules/
- NetBird architecture: https://docs.netbird.io/about-netbird/how-netbird-works
- NetBird self-hosting: https://docs.netbird.io/selfhosted/selfhosted-guide
- Netmaker documentation: https://docs.netmaker.io/
- OpenZiti introduction: https://netfoundry.io/docs/openziti/learn/introduction/
- Nebula documentation: https://nebula.defined.net/docs/
- Cloudflare SASE reference architecture: https://developers.cloudflare.com/reference-architecture/architectures/sase/
- Cloudflare Tunnel: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/
- Cloudflare Mesh: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-mesh/
- Cloudflare WAN: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-wan/
- Zscaler Private Access: https://www.zscaler.com/products-and-solutions/zscaler-private-access
- Prisma Access overview: https://docs.paloaltonetworks.com/prisma-access/administration/prisma-access-overview
- AWS Cloud WAN: https://docs.aws.amazon.com/network-manager/latest/cloudwan/what-is-cloudwan.html
- Azure Virtual WAN: https://learn.microsoft.com/en-us/azure/virtual-wan/virtual-wan-about
- Cisco SD-Access design guide: https://www.cisco.com/c/en/us/td/docs/solutions/CVD/Campus/cisco-sda-design-guide.html
