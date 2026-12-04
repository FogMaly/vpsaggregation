# 主动网络探测与路径证据

本模块补充 `network_links` 的最新快照，提供受控主动探测任务、时间序列和路径解释。它不是通用扫描器。

## 安全边界

- 只有管理员可以创建任务，而且只能提交 VPSAggregation 内部的 `source_node_id` 与 `target_node_id`。
- 控制面要求双方存在当前有效的 Headscale 绑定，并从目标绑定冻结 `provider_node_id` 与 Tailscale IP。API 不接受任意 hostname、CIDR 或端口。
- 每个源节点默认每分钟 60 个成本单位。一次探测的成本为 ping 次数、MTU 尺寸数和可选 netcheck 成本之和；预算扣减使用数据库条件更新。
- Agent 通过节点 Token 原子领取一项短租约任务。领取条件更新避免多个控制面副本重复派发；TTL、最大尝试次数和 claim token 在提交时再次验证。
- Agent 在执行前用本地 `tailscale status --json` 验证同一个数字 Headscale ID 与目标 Tailscale IP。验证失败时不会启动 ping。
- Agent 只执行固定的 `tailscale ping` 和 `tailscale netcheck --format=json` 参数，不启动 shell，不解析控制面下发的额外命令。
- 只保留归一化的路径、RTT、jitter、loss、MTU、NAT mapping 与布尔 NAT 能力证据。Machine/Node/Disco/PreAuth key 和原始 JSON 不上传。

## API

管理员创建 allowlisted 任务：

```http
POST /api/network/probes/tasks
Content-Type: application/json

{
  "source_node_id": "node-a",
  "target_node_id": "node-b",
  "kind": "ping_netcheck",
  "packet_count": 3,
  "timeout_seconds": 3,
  "mtu_probe_sizes": [1200, 1280],
  "ttl_seconds": 300,
  "idempotency_key": "incident-20260719-node-a-node-b"
}
```

节点 Agent 使用 `X-Node-Token` 调用：

- `POST /api/network/probes/tasks/claim`
- `POST /api/network/probes/tasks/{task_id}/result`

管理员查询：

- `GET /api/network/probes/timeseries?source_node_id=node-a&target_node_id=node-b`
- `GET /api/network/probes/explanation?source_node_id=node-a&target_node_id=node-b`

解释结果来自保存的证据。例如 relay 后 direct 表示 NAT 穿透在探测窗口内收敛；UDP 不可用、目标相关映射或没有观测到 direct endpoint 会给出不同的 reason code。它只解释已观测事实，不推断未采集的数据。

## 验收范围

仓库测试使用模拟的 Tailscale 输出验证预算、TTL、claim、目标 allowlist、解析与秘密不回显。它不代表真实跨运营商 NAT、DERP 或 MTU 环境已经验收；生产结论必须由实际节点上按批准任务采集的数据支持。
