# Headscale 私网控制（第一阶段）

生产网络、子网路由、Exit Node 和实机验收项见
[PRODUCTION_CHECKLIST.zh-CN.md](./PRODUCTION_CHECKLIST.zh-CN.md)。

控制面可以安全地读取 Headscale 健康状态和节点，并创建短期注册 Key；完整
Linux Agent 安装器会按管理员生成的命令安装 Tailscale 并注册节点。仓库不会
自动部署 Headscale、替管理员修改服务端防火墙或生成管理 API Key。

截至 2026-07-19，生产控制 VPS 已实际运行固定 digest 的 Headscale `v0.29.2`，
控制 VPS、日本、香港和美国四个 canary 节点在线。direct、公共 DERP 和一次
direct -> DERP -> direct 路径切换见
[`CANARY_RESULT_20260719.zh-CN.md`](../network-validation/CANARY_RESULT_20260719.zh-CN.md)；
一致性备份见 [`BACKUP_RESULT_20260719.zh-CN.md`](./BACKUP_RESULT_20260719.zh-CN.md)。
下方仍是通用部署说明，不能把这次 canary 外推为正式 DNS、六 Relay、恢复或容量验收。

## 边界

- Tailscale 客户端与 Headscale 建立数据平面；VPS Aggregation 只调用管理 API。
- 管理 API Key 只保存在控制面的密钥存储中，永远不要下发给节点。
- Headscale 管理 API Key 及可执行同等写操作的 CLI/数据库凭据必须由本控制面
  独占。不要让另一套自动化或日常人工操作同时创建 PAK、注册节点或改标签；这会
  破坏控制面的串行基线和权威回读。应急 break-glass 后必须轮换凭据并执行全量对账。
- 创建接口返回的是节点注册用 pre-auth Key，不是 Headscale 管理 API Key。
- 节点响应会过滤 `machineKey`、`nodeKey` 和 `discoKey` 等敏感字段。

## 可选的 Compose 起点

先选择并固定一个经过验证的 Headscale 镜像版本。Headscale 不同版本的配置
字段可能变化。当前样例按 2026-07-14 时的稳定版 `v0.29.2` 检查过；使用其他
版本时，上线前应依据该版本文档重新检查 `config.example.yaml`。

```bash
cd deploy/headscale
cp config.example.yaml config.yaml
# 编辑 server_url、base_domain、DNS 与 ACL；不要提交 config.yaml。
export HEADSCALE_IMAGE=headscale/headscale:0.29.2
docker compose config
docker compose up -d
```

示例只把 `8080` 绑定到 `127.0.0.1`。远端客户端需要访问时，应通过已有
TLS 反向代理发布 `server_url`，并限制管理面暴露范围。数据保存在命名卷
`headscale-data` 中。

配置中的 `node.expiry: 180d` 只是新节点的审查基线，不是离职或丢失设备的撤销
机制；固定版本后请核对 tagged node 的 expiry 语义，定期盘点并显式 expire/revoke
不再受信任的 provider node。

Headscale 初始化命令需由管理员手动执行；命令参数以固定版本的帮助信息为准。请创建
`operator` 和 `tag-admin` 两个身份：`operator` 只保留给无生产标签的 canary，
`tag-admin` 是 `acl.hujson` 中的 tag owner，也是设备工单批准后由控制面使用的
enrollment owner。设备只能提交主机观测信息，不能自行选择或覆盖 Headscale tag：

```bash
docker compose exec headscale headscale users create operator
docker compose exec headscale headscale users create tag-admin
docker compose exec headscale headscale users list
docker compose exec headscale headscale apikeys create --expiration 90d
```

第二条命令的输出是管理 API Key。只把它写入控制面密钥存储，不要写进
Compose、Git、工单或 shell history。必要时先用临时文件/交互式密钥注入。

## 控制面配置

默认 provider 是 `disabled`，所有 overlay 接口会明确返回 `503`。启用时设置：

```dotenv
CP_OVERLAY_PROVIDER=headscale
CP_OVERLAY_HEADSCALE_URL=http://127.0.0.1:8080
CP_OVERLAY_HEADSCALE_LOGIN_URL=https://headscale.example.com
CP_OVERLAY_HEADSCALE_API_KEY=<management-api-key-from-secret-store>
CP_OVERLAY_TIMEOUT_SECONDS=5
CP_OVERLAY_VERIFY_TLS=true
CP_OVERLAY_ENROLLMENT_USER_ID=<tag-admin-user-id>
CP_OVERLAY_ENROLLMENT_EXPIRATION_SECONDS=900
```

如果控制面运行在另一个容器/主机，`127.0.0.1` 必须替换为控制面实际可达且
可信的 URL。公网 URL 必须使用 HTTPS；仅在同机回环或受保护的容器网络里使用
HTTP。URL 不允许携带用户名、密码、查询参数或 fragment。

## API

路由接入后位于 `/api/overlay`，并全部要求控制面的管理员 `X-API-Key`：

- `GET /api/overlay/health`
- `GET /api/overlay/nodes`
- `POST /api/overlay/preauth-keys`
- `POST /api/overlay/node-enrollment`（已停用，仅返回 `409`）

创建一次性、1 小时后过期的注册 Key：

```bash
curl -X POST https://control.example.com/api/overlay/preauth-keys \
  -H 'X-API-Key: <control-plane-admin-key>' \
  -H 'Content-Type: application/json' \
  -d '{"user_id":<operator-user-id>,"expiration_seconds":3600,"acl_tags":[]}'
```

`user_id` 来自 `headscale users list`，必须是严格的正整数；控制面会按 Headscale
REST 的 uint64 字符串格式发送。`reusable` 默认为 `false`，有效期必须在 5 分钟
到 30 天之间。ACL tag、布尔值和整数都使用严格校验，多余字段会被拒绝。注册
Key 只在创建响应中出现，调用方应避免记录响应正文，并尽快完成节点注册。普通
通用 `/api/overlay/preauth-keys` 不用于设备自助接入，并明确拒绝保留标签
`tag:quarantine`。正式设备接入走
`/api/device-enrollments`：设备组来自管理员签发并经过双人审批的工单，控制面将其
转换为一个固定 `tag:*` 后创建 PAK。设备、安装器和外部 Agent 都不能提交
`acl_tags`。

旧的 `POST /api/overlay/node-enrollment` 无法证明 quarantine PAK 来自已批准工单，
因此已 fail-closed 停用并固定返回 `409`；它不会创建 PAK，也不会消耗独立审批。
控制台和自动化必须改走 `/api/device-enrollments` 的 ticket、claim、双人审批和
bootstrap 流程。

## Enrollment、标签与站点路由审批

部署模板不会替管理员完成权限提升或路由发布。生产接入按以下顺序执行，并在工单
中记录 Headscale node ID、控制面 node ID、操作者和 read-back 结果：

1. 管理员创建 10 分钟、单次使用的设备票据。设备认领后只得到 draft Agent 身份，
   此时控制面还没有创建 Headscale PAK。
2. 另一管理员核对预期名称/类型、服务端观测来源、安装指纹和设备自报信息并批准。
   hostname、IP 和设备自报 role 不能作为唯一授权依据。
3. 执行批准后，控制面用 `tag-admin` enrollment owner 创建 15 分钟、单次使用且携带
   已批准生产 tag 的 PAK。设备绑定后读取 Provider ID 与 tag，才记录为 connected。
   管理 API key、PAK、claim token 和 identity binding token 都不得下发给外部 Agent。
4. Site gateway 发布的每个具体 LAN CIDR 先保持 pending。管理员在 Headscale
   API/CLI 中批准该节点的明确前缀，并读取节点状态确认 `approvedRoutes` 已包含
   该前缀；`deploy/site-gateway` Compose 不会自动调用控制面或 Headscale 路由 API。
5. 控制面 `network_routes.state=approved` 只表示规范化审批记录；只有 provider
   publish 成功且 read-back 通过，才可把该前缀视为实际生效。占位 CIDR
   `10.42.0.0/16`、`10.43.0.0/24` 仅用于示例，必须替换并检查与所有站点、VPC
   和客户端 LAN 的冲突。

节点撤销时先在 Headscale 过期/撤销 provider node，再删除本地绑定；若 provider
撤销或 read-back 失败，控制面会保留 `revocation_pending`，不得把失败误报为已撤销。
PAK 停用后控制面会进行短时、有界的重复节点盘点，清理刚好在停用前消费 PAK 的
late-arriving 节点，并且只有连续权威回读确认 PAK 与关联节点均失效才报告成功。

崩溃恢复会用 PAK inventory 基线、精确的 user/expiry/tag/one-use 属性和单候选规则
识别待清理项。Provider 的 `createdAt` 只用于排除明显落在请求时间窗外的候选；时钟
偏差、字段缺失和并发写都意味着它不是所有权证明，不能据此单独删除 PAK。

## 故障语义

- provider 禁用或配置缺失：`503`
- Headscale 连接/认证/响应异常：`502`
- 请求超时：`504`
- 调用输入不合法：`422`
- 旧接入入口或状态冲突：`409`

错误响应使用固定文字，不会透传上游响应正文、内部 URL 或管理 API Key。
