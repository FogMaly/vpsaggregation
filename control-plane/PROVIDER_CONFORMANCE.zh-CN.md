# Overlay Provider Conformance Suite

本文说明 `HeadscaleProvider`、`TailscaleEnterpriseProvider` 和
`NetBirdProvider` 实际实现的契约边界。能力矩阵描述的是当前适配器已经实现并具有
authoritative read-back 的能力，不是厂商产品功能清单。

## 实际参考

接口形状于 2026-07-19 对照以下官方资料：

- Tailscale API 文档：<https://tailscale.com/api>
- Tailscale 官方 OpenAPI 输出：
  <https://api.tailscale.com/api/v2?outputOpenapiSchema=true>
- NetBird 官方 OpenAPI（读取时 `main` 为
  `92a5ed19d3b81f4c51d9d6f0863dd8041e1711ea`）：
  <https://github.com/netbirdio/netbird/blob/92a5ed19d3b81f4c51d9d6f0863dd8041e1711ea/shared/management/http/api/openapi.yml>
- NetBird Peers：<https://docs.netbird.io/api/resources/peers>
- NetBird Setup Keys：<https://docs.netbird.io/api/resources/setup-keys>
- NetBird Policies：<https://docs.netbird.io/api/resources/policies>
- NetBird Routes（官方已标记 deprecated）：
  <https://docs.netbird.io/api/resources/routes>

Tailscale 明确说明稳定 API endpoint 与用于生成文档的 OpenAPI schema 稳定性不同。
因此测试固定公开 HTTP 契约，不依赖 schema 文件的内部组织方式。

## 能力矩阵

| 契约 | Headscale | Tailscale Enterprise | NetBird |
| --- | --- | --- | --- |
| node list | 支持 | `GET /tailnet/{tailnet}/devices` | `GET /api/peers` |
| node expire | node key expiry | `POST /device/{id}/expire` | 不支持，调用前拒绝 |
| node revoke | 通过 key expiry 保留记录 | 通过 key expiry 保留记录 | `DELETE /api/peers/{id}`，语义为删除 peer |
| route control | approval set | advertised/enabled approval set | 仅切换已存在 Route resource |
| route read-back | node inventory | `GET /device/{id}/routes` | Route collection + resource GET |
| policy read-back | 仅 database mode | tailnet policy file | 只读 Policy resource collection |
| policy validate/publish | 仅 database mode | validate + ETag + publish + exact read-back | 不做非原子的 collection 翻译 |
| Tailscale Grants | 未声明 | 支持，作为 policy file 的 `grants` | 不支持，调用前拒绝 |
| enrollment revoke | expire pre-auth key，并处理消费竞态 | delete Auth Key + `invalid` read-back | PUT Setup Key `revoked=true` + read-back |

机器可检查的矩阵位于
`app/services/overlay_provider.py::PROVIDER_CAPABILITY_MATRIX`。调用方必须先检查精确
capability；不能仅凭厂商名称推断语义。

## Fail-closed 规则

1. NetBird 没有“立即把 peer node key 设为过期”的同等 API。`expire_node()` 抛出
   `OverlayCapabilityError`，不会偷偷改为删除 peer。
2. NetBird Route 是独立资源，不是客户端 advertised route 的管理员批准。适配器只会
   切换一个与 `peer + canonical CIDR` 唯一匹配的现有资源；零个或多个匹配都拒绝。
3. NetBird Policy 是多资源集合，没有与 Tailscale whole-policy file + ETag 相同的原子
   替换契约。因此只能读取，通用 publish/validate/Grants 全部拒绝且不发 HTTP。
4. Tailscale policy 发布必须先调用 `/acl/validate`，读取当前 ETag，以 `If-Match`
   发布，然后再次读取并逐字段比较。缺失 ETag、mutation response 不一致或 read-back
   不一致都算失败。
5. 所有 Provider 客户端禁用环境代理和 redirect，限制响应为 10 MiB，TLS 校验不可在
   配置中关闭，认证信息不进入异常文本。
6. Tailscale API credential 的目标固定为 `https://api.tailscale.com/api/v2`。
   NetBird 自托管地址可以配置，但必须是 HTTPS、以 `/api` 结尾，且不能携带 URL
   credential、query、fragment 或 path traversal。

## 认证与最小权限

Tailscale 适配器只接受 Bearer access token。生产环境应使用 OAuth client 或
federated identity 换取的短期、scoped access token，而不是长期个人 token。完整契约
需要的 scope 至少包括：

- `devices:core:read`、`devices:core`
- `devices:routes:read`、`devices:routes`
- `policy_file:read`、`policy_file`
- `auth_keys:read`、`auth_keys`

Tailscale OAuth 创建 Auth Key 时必须受 tag 所有权约束，因此
`enrollment_tags` 是必填项，运行时请求不能换成其他 tags。

NetBird 支持官方 `Token <PAT>` 和 `Bearer <JWT>` 两种显式模式，默认使用 PAT 的
`Token` 前缀。账号角色必须只授予 Peers、Routes、Policies read、Setup Keys 所需权限。
NetBird Setup Key 官方最短有效期是 86400 秒，适配器不会伪造 15 分钟短期 key。

## 测试

本地确定性合约测试不访问真实厂商网络：

```bash
cd control-plane
.venv/bin/pytest -q \
  tests/unit/test_provider_conformance.py \
  tests/unit/test_verify_provider_conformance.py
```

测试使用 `httpx.MockTransport` 验证：

- 精确 HTTP method/path、Authorization scheme 和 mutation body；
- node list/expire/revoke；
- route allow/deny 或 resource toggle 及 read-back；
- policy/Grants validate、ETag 并发保护、publish/read-back；
- Auth Key/Setup Key 的创建、撤销和撤销 read-back；
- unsupported、歧义资源和 provider drift 的 fail-closed 行为；
- 非 HTTPS、credential URL、错误 API path、关闭 TLS 校验等配置被拒绝。

mock conformance 证明代码遵守已知 HTTP 契约，不等于真实企业租户验收，也不证明厂商
套餐、RBAC、rate limit 或 rollout latency 满足目标。

## 隔离 staging runner

`scripts/verify_provider_conformance.py` 使用上述现有 adapter 访问真实 staging tenant；它
不自行拼 HTTP。credential 没有命令行参数，只能由 secret manager 注入以下环境变量，
runner 和 JSON 报告都不会输出 credential：

| Provider | 必填环境变量 | 可选环境变量 |
| --- | --- | --- |
| Tailscale Enterprise | `VPSAGG_CONFORMANCE_TAILSCALE_ACCESS_TOKEN`、`VPSAGG_CONFORMANCE_TAILSCALE_TAILNET`、`VPSAGG_CONFORMANCE_TAILSCALE_ENROLLMENT_TAGS`（JSON string array） | `VPSAGG_CONFORMANCE_TAILSCALE_TIMEOUT_SECONDS`、`VPSAGG_CONFORMANCE_TAILSCALE_ENROLLMENT_EXPIRATION_SECONDS` |
| NetBird | `VPSAGG_CONFORMANCE_NETBIRD_ACCESS_TOKEN` | `VPSAGG_CONFORMANCE_NETBIRD_API_URL`、`VPSAGG_CONFORMANCE_NETBIRD_MANAGEMENT_URL`、`VPSAGG_CONFORMANCE_NETBIRD_AUTH_SCHEME`、`VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_GROUP_IDS`（JSON string array）、`VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_EXPIRATION_SECONDS`、`VPSAGG_CONFORMANCE_NETBIRD_ENROLLMENT_KEY_NAME`、`VPSAGG_CONFORMANCE_NETBIRD_TIMEOUT_SECONDS` |

例如 Tailscale tags 的值是 `['tag:vpsaggregation-canary']` 对应的合法 JSON：
`["tag:vpsaggregation-canary"]`。不要把 access token 写入参数、报告文件或命令历史。

默认命令严格只读：读取 node inventory，抽样做 route authoritative read-back，读取
policy 并只保存 SHA-256/字节数，同时核对运行时 capability matrix 和 unsupported guard。
节点名称、用户、IP、route prefix、policy 正文和资源 ID 都不会进入报告。

```bash
cd control-plane
.venv/bin/python scripts/verify_provider_conformance.py \
  --provider tailscale_enterprise \
  --route-sample-limit 10 > tailscale-read-only-report.json
```

所有 mutation 除各自的精确确认串外，还共同要求下面这个环境标志；值必须逐字一致：

```bash
export VPSAGG_PROVIDER_CONFORMANCE_DISPOSABLE_STAGING='I_ACKNOWLEDGE_THIS_TENANT_IS_DISPOSABLE'
```

三个 mutation gate 相互独立。建议每次只运行一个，报告更容易审计：

```bash
# 专用 route 的状态会按“allow/deny”切换一次，再恢复并比较完整 enabled set。
.venv/bin/python scripts/verify_provider_conformance.py \
  --provider tailscale_enterprise \
  --route-node-id node-canary-1 \
  --route-prefix 10.254.20.0/24 \
  --confirm-route 'ALLOW_DENY_RESTORE::tailscale_enterprise::node-canary-1::10.254.20.0/24'

# 创建一次性 enrollment key，随后撤销并再次 read-back；key 不进入报告。
.venv/bin/python scripts/verify_provider_conformance.py \
  --provider tailscale_enterprise \
  --exercise-enrollment \
  --confirm-enrollment 'CREATE_AND_REVOKE_ENROLLMENT::tailscale_enterprise'

# 不可逆，只能对可丢弃且当前未撤销的 canary node 执行。
.venv/bin/python scripts/verify_provider_conformance.py \
  --provider tailscale_enterprise \
  --expire-node-id node-canary-expiry \
  --confirm-node-expiry 'IRREVERSIBLY_EXPIRE_NODE::tailscale_enterprise::node-canary-expiry'
```

NetBird route 使用同一命令形状，但确认串中的 provider 必须是 `netbird`；adapter 仍只会
toggle 唯一匹配的现有 Route resource。NetBird 不支持 node key expiry，即使 staging 标志
和确认串都存在，runner 也会在任何 HTTP 前以 `unsupported_capability` 拒绝，绝不会改成
peer delete。

JSON 的 `result` 只有 `passed`、`failed`、`reconciliation_required`。退出码依次为 `0`、
`2`、`3`。route 首次写入后无论检查是否成功都会尝试恢复；创建 enrollment key 后无法
确认撤销、node expiry 写入结果未知、或 route 无法精确恢复初态时，结果一律是
`reconciliation_required`，必须人工核对 Provider 控制台后才能继续。

## 真实 Provider 验收门

在把新 Provider 接入生产选择器前，必须在隔离 staging tenant 完成并保存原始报告：

1. 使用最小 scope credential 运行只读 node/policy/route inventory，确认无额外权限。
2. 创建一次性 enrollment key，注册 canary，随后撤销；验证新注册和已消费竞态都在
   60 秒内失效。
3. 对专用 canary subnet 执行 allow/deny；同时从 overlay IP 发真实流量，证明 deny
   不能被服务目录旁路。
4. Tailscale 发布含 ACL tests 和 Grants 的 canary policy；制造一次 ETag 冲突，确认
   412 不会覆盖并发修改。
5. NetBird 只对预先创建、唯一匹配的 Route resource 做 toggle；验证 peer 删除和
   route disable 的审计语义没有混用。
6. 注入 401、403、404、412、429、5xx、timeout 和 read-back drift，确认 outbox 进入
   retry 或 `reconciliation_required`，而不是报告成功。
7. 记录 rate-limit header、p95/p99、策略传播与撤销传播时间。未完成这些实机步骤时，
   Provider 只能标记为 `mock_contract_passed`，不能标记为 production conformant。

当前代码提供严格适配器、mock contract suite 和显式 staging runner，但尚未把
Tailscale/NetBird 加入运行时 Provider 选择器。runner 也不替代 overlay 数据面流量、
传播延迟、故障注入或 outbox 验收。这是有意的上线门：完成全部 staging 报告和 durable
outbox 接线后才能启用。
