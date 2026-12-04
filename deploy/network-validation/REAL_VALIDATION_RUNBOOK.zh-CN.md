# 企业网络真实验收运行手册

本手册只适用于隔离、可销毁且已经获批的 staging。仓库中的 loopback 测试、MockTransport、
Compose 渲染和示例域名都不能生成 `evidence_mode=real`。真实验收至少需要两个独立站点、
三个区域各两个 Relay、独立 PostgreSQL 恢复目标和一个备用 Headscale 实例。

## 1. 变更门禁

执行人和审批人必须是不同主体。工单需固定以下信息：

- staging 基础设施 ID、两个站点与六个 Relay 的故障域；
- 允许停止的实例清单和最大影响窗口；
- API `RTO <= 300s / RPO <= 60s`、Headscale `RTO <= 900s / RPO <= 300s`；
- PostgreSQL PITR 目标时间、备份 ID 和 WAL 归档位置；
- S/M/L 节点数、同时重连数、限速、停止条件和预算上限；
- 证据签名公钥及保管人。

所有主机必须使用可信 NTP。日志时间相差超过 5 秒时，本次演练作废。

## 2. 证据目录与签名

在加密工作盘创建单次目录。私钥不得进入仓库、日志或工单：

```bash
install -d -m 0700 evidence/run-20260719-a
openssl genpkey -algorithm ED25519 -out evidence-signing.pem
chmod 0600 evidence-signing.pem
openssl pkey -in evidence-signing.pem -pubout -out evidence-signing.pub.pem
```

每个原始输出单独保存，保留执行命令、来源主机和 UTC 时间。命令记录不得含 bearer、
密码、私钥或连接串。用 `sha256sum` 计算正文摘要，并填入
`enterprise-evidence.template.json` 的对应 `artifacts` 项。

## 3. 基线采集

在每个真实客户端、站点网关和 Relay 上至少保存：

```bash
date -u +%FT%TZ
tailscale status --json
tailscale netcheck
```

控制面保存 `/ready`、通过真实 mTLS 网关调用 `GET /api/agent/v2/identity` 的状态与时延、
PostgreSQL 当前 LSN、数据库大小、活动策略 revision、Headscale 节点/路由只读清单以及
Relay Prometheus 快照。Agent API v2 没有 `/health`；不得把 `/ready` 的成功当成 workload
认证成功。敏感字段必须在写盘前脱敏，不能事后只修改 manifest 而保留含秘密的原始文件。

## 4. API 与 PostgreSQL PITR

1. 写入带 UTC 时间和随机 ID 的验收标记，并记录提交 LSN。
2. 在获批的 API 副本/站点执行单点和整站故障，外部探针持续请求 `/ready`。
3. 记录最后成功、首次失败、首次恢复和恢复 revision，计算 RTO。
4. 使用已经部署并持续监控的 pgBackRest、Barman 或云数据库 PITR 恢复到全新实例。
5. 验证目标时间前标记存在、目标时间后标记不存在，比较 schema head、行数和 hash-chain。
6. 记录恢复实例的 `pg_last_wal_replay_lsn()`、目标时间误差和完整命令输出。

临时 `pg_dump` 再导入不算 PITR；在原实例上恢复也不算隔离恢复证明。

## 5. Headscale 恢复

备份必须同时包含 Headscale 数据库、固定版本配置、Noise private key、DERP key 和 DNS/ACL
revision。只复制 SQLite/PostgreSQL 数据不合格。在备用实例恢复后，用隔离 DNS 名称启动，
核对节点 ID、用户、pre-auth key 状态、批准路由、ACL/Grants revision，再让测试客户端
重新连接。记录 RTO、最后可恢复控制面变更时间和至少一次 direct/relay 数据面访问。

## 6. Relay 与站点故障

按顺序执行，不得一次跳到整区故障：

1. 每区关闭一个 Relay，观察客户端切换、丢包、RTT 和恢复时间；
2. 关闭一个完整 Relay 区域，确认另外区域接管且没有未授权路径；
3. 每站点关闭一个 gateway，再关闭整个站点；
4. 恢复后验证 route read-back、无重叠 route leak、路径历史中存在 direct/relay 转换。

故障注入必须由基础设施工具执行并保留审计记录。本仓库不会自动关闭生产资源。

## 7. S/M/L 与 10k

S/M/L 最低目标分别为 `100/1,000/10,000` 注册节点和 `80/700/3,000` 同时重连节点。
真实 Overlay 重连必须来自对应数量的独立测试身份/进程，不能把 HTTP 请求数当成节点数。

`k6/agent-api-load.js` 只测 Agent API v2 的 `GET /api/agent/v2/identity`。它使用 k6
`tlsAuth` 从文件加载客户端证书和私钥，绝不发送 `X-Client-Cert-SHA256`。面向公网的 mTLS
网关必须验证客户端证书、删除任何入站指纹头、从验证后的 leaf certificate 计算 SHA-256，
再向只允许可信代理 CIDR 访问的控制面注入该头。直接把控制面后端暴露给 k6，或让 k6
自行声明指纹，均不合格。

执行前必须满足以下条件：

- 使用本次演练专用且处于 active 状态的 workload、证书和 token；token 的 `cnf.x5t#S256`
  必须绑定该客户端证书。证书、私钥权限为 `0600`，私钥密码可通过
  `VPSAGG_AGENT_V2_KEY_PASSWORD` 提供；
- token 必须在开跑前刚签发，`exp - iat <= 300s`。脚本还要求 token 剩余时间覆盖完整
  测试时长和默认 15 秒安全余量；静态 token 不能支撑旧示例中的 10 分钟单次运行；
- runner 必须信任服务端证书链。不得使用 `--insecure-skip-tls-verify` 或
  `K6_INSECURE_SKIP_TLS_VERIFY=true`，也不得使用会把 bearer 写入日志的 `--http-debug`；
- 不得对真实私钥运行并保存 `k6 inspect` 输出；当前 k6 会在展开 `tlsAuth` 配置时把 PEM
  私钥写到标准输出。需要静态检查时只能使用一次性测试证书，检查输出也不得进入证据包；
- 从获批配置快照读取 `CP_AGENT_API_V2_REQUESTS_PER_MINUTE`，将同一个精确值传给
  `VPSAGG_AGENT_V2_BUDGET_PER_MINUTE`。该客户端值只是 fail-closed 负载护栏，不是服务端
  配置 read-back，因此证据中必须同时保存脱敏后的服务端配置来源。

先运行预算内的正常授权吞吐验收。下面假设 workload 的真实共享预算为 120 请求/分钟，
留出 20 请求/分钟给抖动和必要探针，只以 90 请求/分钟到达率运行：

```bash
VPSAGG_CONTROL_URL=https://control.staging.example \
VPSAGG_AGENT_V2_TOKEN="$SHORT_LIVED_TOKEN" \
VPSAGG_AGENT_V2_CERT_FILE=/run/secrets/vpsagg-agent/client.pem \
VPSAGG_AGENT_V2_KEY_FILE=/run/secrets/vpsagg-agent/client-key.pem \
VPSAGG_AGENT_V2_LOAD_MODE=authorized \
VPSAGG_AGENT_V2_BUDGET_PER_MINUTE=120 \
VPSAGG_AGENT_V2_BUDGET_RESERVE=20 \
VPSAGG_AGENT_V2_RATE_PER_MINUTE=90 \
VPSAGG_AGENT_V2_DURATION=120s \
VPSAGG_AGENT_V2_PRE_ALLOCATED_VUS=20 \
VPSAGG_AGENT_V2_MAX_VUS=200 \
k6 run --summary-export evidence/run-20260719-a/api-authorized-summary.json \
  deploy/network-validation/k6/agent-api-load.js
```

`authorized` 模式只有在所有响应均为带 `no-store` 的 200、没有 dropped iteration、没有
429/401/403/重定向，且 p95/p99 达标时才通过。这里的 `RATE_PER_MINUTE` 是到达率，VU
只是维持该到达率所需的执行槽；绝不能把 VU 数、HTTP 请求数或 token 数写成注册节点数。

限速行为必须用另一轮显式 `rate-limit` 模式验收，最好使用一个尚未消费当前分钟预算的
专用 workload。脚本要求至少运行 125 秒以覆盖一个完整的服务端自然分钟窗口，并要求到达率
至少为“预算 + 最少 429 数”：

```bash
VPSAGG_CONTROL_URL=https://control.staging.example \
VPSAGG_AGENT_V2_TOKEN="$NEW_SHORT_LIVED_TOKEN" \
VPSAGG_AGENT_V2_CERT_FILE=/run/secrets/vpsagg-agent/client.pem \
VPSAGG_AGENT_V2_KEY_FILE=/run/secrets/vpsagg-agent/client-key.pem \
VPSAGG_AGENT_V2_LOAD_MODE=rate-limit \
VPSAGG_AGENT_V2_BUDGET_PER_MINUTE=120 \
VPSAGG_AGENT_V2_RATE_PER_MINUTE=150 \
VPSAGG_AGENT_V2_MIN_429=10 \
VPSAGG_AGENT_V2_DURATION=130s \
VPSAGG_AGENT_V2_PRE_ALLOCATED_VUS=20 \
VPSAGG_AGENT_V2_MAX_VUS=200 \
k6 run --summary-export evidence/run-20260719-a/api-rate-limit-summary.json \
  deploy/network-validation/k6/agent-api-load.js
```

`rate-limit` 模式必须同时观察到至少一个 200 和不少于指定数量的 429；每个 429 都必须带
`Retry-After: 60` 和 `Cache-Control: no-store`，其他状态、网络错误或 dropped iteration
都会失败。这里允许的 429 是限速契约证据，不能计入正常授权吞吐，也不能用其快速响应时间
美化正常路径 p95/p99。

请求预算按 `(workload_id, trust_domain, minute)` 在所有 API 副本、token 和 runner 间原子
共享，不按 VU、进程或 API 副本重置。多个生成器复用同一个 workload 时，`authorized`
模式的到达率之和仍必须低于扣除余量后的预算。需要测更高聚合吞吐时，应为每个生成器配置
独立审批的 workload、证书和短期 token，分别保存结果，再汇总；重新签一个 token 不会重置
原 workload 的预算。长时间 soak 必须拆成多次短运行并为每次签发新 jti，不能放宽五分钟
token 上限。

每档都要保存 API p95/p99、策略传播 p99、Relay 吞吐/丢包、PostgreSQL 增长、CPU/内存、
重连成功率和成本。L 档没有 10k 注册节点或 3k 同时重连时固定不通过。

## 8. 签名与判定

填完 manifest 并核对每个 artifact hash 后签名：

```bash
python3 scripts/sign_enterprise_evidence.py \
  evidence/run-20260719-a/manifest.json \
  --private-key evidence-signing.pem \
  --key-id staging-validation-2026

python3 scripts/validate_enterprise_evidence.py \
  evidence/run-20260719-a/manifest.json \
  --public-key evidence-signing.pub.pem --json
```

只有输出 `"accepted":true` 才满足仓库定义的证据完整性门槛。该结果证明本次环境和阈值，
不是厂商 SLA，也不能自动外推到不同版本、地域、节点规模或网络运营商。

## 官方工具参考

- Tailscale 高可用：https://tailscale.com/docs/how-to/set-up-high-availability
- Tailscale netcheck：https://tailscale.com/kb/1080/cli#netcheck
- PostgreSQL PITR：https://www.postgresql.org/docs/current/continuous-archiving.html
- pgBackRest：https://pgbackrest.org/user-guide.html
- Barman：https://docs.pgbarman.org/
- k6 scenarios：https://grafana.com/docs/k6/latest/using-k6/scenarios/
- k6 TLS client certificates：https://grafana.com/docs/k6/latest/using-k6/protocols/ssl-tls/ssl-tls-client-certificates/
- OAuth 2.0 mTLS 与 certificate-bound token（RFC 8705）：https://www.rfc-editor.org/rfc/rfc8705
