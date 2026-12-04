# FogNAS 只读 MCP

本地 `stdio` MCP 覆盖 `fs-us-sad-33`、`fs-us-sad-86`、`fs-us-2c2g-15` 和群晖 `fs-cn-synology-sa6400`。

| 工具 | 行为 |
| --- | --- |
| `list_nodes` | 读取控制面快照中的节点状态、心跳和数据面验证状态 |
| `probe_provider` | 通过 Provider CA 校验固定 VPS 的 HTTPS 健康接口，返回实时可达状态和上传能力 |
| `get_replicas` | 按完整 `sha256:…` 查三台 VPS 的历史库存状态和到期时间，每台快照最多收录 200 条 |
| `list_transfers` | 查询群晖最近 30 个仅使用这三台范围内 Provider 的计划，查看并发、字节进度和接收端校验结果 |

快照工具返回 `captured_at` 和 `age_seconds`，超过 75 秒标记为 `stale`。库存为空时，只能说明该哈希在当前快照的收录范围内没有记录。

## 信任边界

- MCP 仅从固定文件读取经过字段筛选的快照，并通过 TLS 探测写死的三个地址。工具参数不能指定其他地址、URL、文件或 SQL。
- `probe_provider` 使用专用 Provider CA 和主机身份校验，固定 GET 路径，不跟随重定向，不发送认证头。MCP 不监听本地或公网 HTTP 端口。
- 快照采集和 MCP 运行分开。MCP 不读取 SSH 密钥、FinalShell 凭据、数据库连接串、节点密钥或管理员令牌。快照不包含文件名、文件路径、连接地址和签名下载令牌。

## 刷新快照

通过现有运维终端，在控制面运行 [snapshot.sql](snapshot.sql)。SQL 在只读事务中执行，设置 5 秒查询超时。以下命令在控制面已有 `psql` 上下文中执行，将 `existing-read-only-service` 换成现有受信任的 PostgreSQL service 名称。

```sh
psql 'service=existing-read-only-service' -XqAt -v ON_ERROR_STOP=1 -f snapshot.sql
```

将生成的 JSON 通过现有运维通道导出到本机。在同一目录先写临时文件，再原子替换 `fognas-mcp-snapshot.json`，避免 MCP 读到半写的内容。Provider CA 从运维已验证的证书来源复制，保持证书校验开启。账号和连接配置留在采集侧。

## 本机运行与注册

在当前工作区，MCP 入口在 `vpsaggregation/scripts/mcp_observer/server.py`。Python 3.11 或更新版本均可使用，建议用单独虚拟环境安装 [依赖](requirements.txt)。

```powershell
codex mcp add fognas-observer -- E:/AI/fognas/temp/fognas-mcp-venv/Scripts/python.exe E:/AI/fognas/vpsaggregation/scripts/mcp_observer/server.py --snapshot E:/AI/fognas/temp/fognas-mcp-snapshot.json --provider-ca E:/AI/fognas/temp/fognas-mcp-provider-ca.pem
```

新开一个会话即可调用。需要移除时运行 `codex mcp remove fognas-observer`。
