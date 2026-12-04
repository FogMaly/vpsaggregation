# 按任务选择主发：控制机 → VPS → NAS

本次实现的验收目标是：控制机生成文件并提交任务，从合格节点中选择本次主发，先将文件传给选中的 VPS，再由该 VPS 发送至 NAS；两段均通过完整 SHA-256 校验后才完成。第二次提交新任务，排除第一次主发，换另一台 VPS 重复完成。

主发是任务角色，不是固定地区、厂商或机器。当前策略按优先级降序、CPU 占用升序、节点 ID 排序；这是可复现的初始策略，不代表已研究出最佳链路。普通旧传输接口保留原有策略；新流程使用 `/api/distributions`。

2026-10-18 发布 `20261018.0050.7` 后，可通过[动态分发页面](https://n.fogidc.com/distributions)进行接入检查、候选资格预检查、提交任务和查看两段进度。说明及验证结果见[控制台交付记录](./DISTRIBUTION_CONSOLE.zh-CN.md)。

## 当前验证结果与边界

2026-10-18 已重新通过四节点隔离实链和 26 项相关回归测试。生产控制面的 Headscale 密钥过期故障已修复，但真实 VPS 接入与群晖新文件验收仍未通过，详见 [系统复检](./SYSTEM_RECHECK_20261018.zh-CN.md)。

2026-10-16 的四节点隔离实链测试已通过：独立的源节点、两台候选 VPS、NAS 角色接收节点，经真实 WireGuard 传输两份新生成的 32 MiB 文件；第二次换了主发，两台 VPS 的初始目录均没有预置文件。直接检查了 VPS 缓存和接收节点文件的哈希，以及两段传输的发送方和完成回执。实际操作脚本另外通过两次 1 MiB 测试。

这是隔离实链验收，**不是生产群晖验收**。2026-10-16 后续生产落地已完成控制面 0050 发布和数据库迁移，源节点及两台候选 VPS 的生产准备仍在推进。生产发布记录见 [生产落地进度](./PRODUCTION_DISTRIBUTION_ROLLOUT.zh-CN.md)。

## 参与节点与合格条件

- 控制机负责提交任务、选择节点和保存状态。文件来自正式注册的源 Agent；该 Agent 可以与控制面运行在同一台机器，但必须有独立、有效的节点身份和受管导出目录。
- 源 Agent 必须已发布该文件的清单及可用库存，并通过真实发送能力验证。仅运行控制面或仅以 Consumer 模式安装 Agent，不满足源节点条件。
- 候选 VPS 必须有存储授权、有效身份、可用的 Provider 与已验证的 Consumer、健康的 publication 能力，以及已知且充足的磁盘容量。候选节点不必预先拥有文件。
- NAS 必须通过 Consumer 验证。源、候选 VPS、NAS 都必须获得当前文件的访问授权；调度不会绕过授权。
- 可用 `resource_pool_id` 限制候选池，或用 `exclude_node_ids` 排除节点。不按地区或提供商绑定角色。

## 任务闭环

`seeding → publishing → delivering → completed`

1. `POST /api/distributions` 创建持久任务，并原子创建源 → VPS 的传输计划。
2. VPS 完整下载、校验后，Agent 从下载目录将该对象重新校验并原子发布至独立缓存；它不会把整个下载目录当作共享目录。
3. Agent 同步库存并以自身凭证确认发布。控制面检查真实库存和第一段完成证据，才创建 VPS → NAS 计划。
4. NAS 回报完整文件哈希及字节数，任务才进入 `completed`。可通过 `GET /api/distributions/{task_id}` 查询。
5. 传输失败、计划取消或超时进入 `failed`；后台 reconciliation worker 每 15 秒检查中断和到期任务。过期任务不能继续执行。

请求中的动态源选择由数据库任务关联决定，不能通过普通请求的 constraints 冒充。发布回执绑定选中节点；重复提交使用 idempotency key，重复确认发布不会新建第二段计划。

## 真实节点复验

需要先按既有发布流程升级控制面至包含迁移 `20261016_0050` 的版本，并更新参与节点 Agent。迁移会新增任务证据表；有任务记录时拒绝直接降级删除该表。

准备正式注册的源节点、两台合格 VPS 和 NAS，以及当前已完成 MFA 的 owner 会话。将会话保存在本机私有普通文件中（权限 0600），不要放入命令行或日志。脚本通过既有精确审批接口，为明确指定的参与节点授权本次随机文件。

```bash
python3 control-plane/scripts/verify_dynamic_distribution.py \
  --control-url https://CONTROL_HOST \
  --owner-token-file /secure/owner-session.txt \
  --source-root /absolute/path/to/enrolled-source/shared \
  --source-node-id SOURCE_NODE_ID \
  --consumer-id NAS_NODE_ID \
  --candidate VPS_A_NODE_ID \
  --candidate VPS_B_NODE_ID \
  --size-mib 32 \
  --evidence /absolute/path/to/new-distribution-evidence.json
```

脚本检查部署是否支持新接口，生成两份新文件，等待源库存，授权文件，分别提交并等待任务完成，检查两段完整哈希回执和实际发送者，确认第二次换了主发。生产脚本检查的是认证 Agent 回执；隔离实链测试还直接读取接收节点文件进行独立哈希校验。

脚本不会接管节点、远程执行命令或变更全局固定主发配置。完成后保留源文件、缓存副本、授权和任务证据，按既有数据保留流程清理；不要删除正在被任务使用的文件。

## 可重复隔离测试

```bash
bash control-plane/tests/integration/distribution_e2e/run.sh /var/tmp/distribution-evidence
```

需要 Docker、WireGuard/TUN 能力和项目测试依赖。测试创建隔离 PostgreSQL、Redis、Headscale 和四个节点，使用 TLS 控制链路及 WireGuard 数据链路，产出 JSON、抓包和校验和。默认清理实验资源；调试保留模式会留下实验凭证，应在调试结束后删除对应实验资源及临时目录。

## 当前限制

- 单对象 1 字节至 32 MiB、单流；发布缓存上限 256 MiB，尚无自动淘汰。
- 每个任务保持选中的主发；失败后提交新任务并排除失败节点。尚未实现同一任务中途自动换主发或多级中继编排。
- 候选注册表扫描上限 1000；超过上限拒绝选择，不假装完整扫描。
- 缓存满、授权撤销、身份或数据面失效都会阻止推进。任务最长期限一小时；当前没有专用取消接口。
- 新能力提供 API、验收脚本和前端任务提交页；网页使用已发布的源文件，仍需正式源 Agent 和文件授权。
- 本次证明的是可换主发的文件分发闭环，不等于 OMR 路由切换、NAT、QoS 或 NAS 回程入口已完成。
