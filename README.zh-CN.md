# FogLink

[中文](./README.zh-CN.md) | [English](./README.en.md)

FogLink 是一个面向 NAS + OpenWrt/OMR + 多 VPS 的双向链路发现、路径调度、入口发布与传输执行系统。

更准确地说，它不是普通代理，也不是单纯中转，而是一个由控制面、数据面、管理面组成的三层系统：

- 控制面负责发现、调度、决策、发布入口
- 数据面负责真正承载上传和下载流量
- 管理面负责保底控制、配置分发、运维接入和告警

这个仓库当前承载的是 FogLink 的早期原型，其中：

- `control-plane/` 对应控制面核心服务，工作命名可视为 `FogBroker`
- `frontend/` 对应前端中控台

## 一句话定义

FogLink 是一个“控制面指挥、数据面直连、管理面保底”的双向多 VPS 传输系统。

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

## 命名建议

- 总项目名：`FogLink`
- 控制面：`FogBroker`
- 边缘执行端：`FogEdge`
- VPS 节点端：`FogNode`
- 通用状态 / 控制代理：`FogAgent`

这些名称目前主要用于统一文档和架构语义，代码目录暂未整体重命名。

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

## FogBroker 设计

FogBroker 是整个系统的大脑，负责 6 件事：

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
foglink/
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

目前这个仓库还是原型阶段，实际目录与目标结构的对应关系大致如下：

- `control-plane/`：FogBroker 原型
- `frontend/`：中控台原型
- `docs/`：尚未补齐，适合后续放 PRD、技术方案和运维文档

## 开发顺序建议

### Phase 1：中控最小闭环

先做：

- Node Registry
- Heartbeat
- State Store
- Path Selector
- Ingress Publisher
- Control API

目标：

- 中控可以注册节点
- 可以看到节点状态
- 可以返回去程决策
- 可以返回回程入口

### Phase 2：去程闭环

再做：

- OMR Executor
- Egress Router
- Aggregation Connector
- Task Pool Connector

目标：

- NAS 去程可以根据控制面选择不同链路

### Phase 3：回程闭环

再做：

- Ingress Router
- NAT Manager
- 服务映射
- 回程入口直连逻辑

目标：

- 外部可以查入口并打进 NAS 服务

### Phase 4：QoS + Failover

再做：

- QoS / Rate Limiter
- Failover Selector
- Event Bus
- Alerting

目标：

- 支持限速
- 支持自动切换
- 支持清晰观测

### Phase 5：前端和运维完善

最后做：

- Dashboard
- Topology
- Audit
- 管理隧道完善
- 配置下发自动化

## MVP

最小可跑版本建议只包含：

### 中控

- 节点注册
- 心跳
- 去程解析
- 回程入口发布

### 数据面

- OMR 执行
- 去程路由
- 回程 NAT 映射

### 管理面

- WireGuard
- 简单日志

### 前端

- Dashboard
- Nodes
- Egress
- Ingress
- Events

这已经足够把系统跑起来、看起来并开始调试。

## 仓库启动

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Backend

```bash
cd control-plane
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## 配置

复制 `.env.example` 为 `.env`，然后按环境修改：

- `CP_DB_URL`
- `CP_REDIS_URL`
- `CP_REDIS_PASSWORD`
- `CP_API_SECRET_KEY`
- `CP_API_PORT`
- `CP_API_HOST`

## 当前最值得先做的部分

最自然的下一步是优先完善以下部分：

- 中控后端
- 节点状态采集
- 去程决策
- 回程入口发布
- Dashboard / Nodes / Egress / Ingress 前端页面

在这之后，再继续把这份 README 扩展成正式 PRD 或技术方案文档会更顺。
