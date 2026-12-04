# FinalShell 本机 SSH 运维 MCP

`finalshell-vps` 从本机 FinalShell 的 `conn` 目录读取 SSH 连接档案。每次通过档案 ID 定位，重名连接可以独立操作。保存的代理不可达时会尝试直连。三个群晖档案可以通过同机的 Tailscale 地址连接，条件是 Tailscale 入口和原档案已有的 SSH 公钥一致。

| 工具 | 操作 |
| --- | --- |
| `list_vps` | 列出本机全部 SSH 档案及保存的主机公钥状态 |
| `probe_vps` | 验证主机公钥和已保存的登录凭据 |
| `host_status` | 查询 Linux 负载、启动时长和根分区余量 |
| `service_status` | 查询 FogNAS、Provider、TLS 网关和群晖 Consumer 的 systemd 状态 |
| `recent_service_errors` | 统计最近 30 分钟的错误日志条数 |
| `restart_service` | 重启一个已安装的白名单服务，随后核对是否恢复 `active` |

## 重启操作

重启只允许 `provider`、`provider_tls`、`agent`、`nas_consumer` 四种服务。先从 `list_vps` 取目标档案 ID，在自己的 PowerShell 打开一次 120 秒的审批窗口。示例目标是 `fs-us-sad-33` 在 FinalShell 中的档案。

```powershell
& E:/AI/fognas/temp/fognas-mcp-venv/Scripts/python.exe `
  E:/AI/fognas/vpsaggregation/scripts/mcp_finalshell/server.py `
  --finalshell-root E:/Code/finalshell `
  --credential-bridge C:/Users/12705/finalshell-diagnostics-20261023 `
  --permit-db E:/AI/fognas/temp/finalshell-vps-approvals.sqlite3 `
  approve-restart j854n4oor5qzng1v provider
```

按提示确认该服务当前没有上传，再输入显示的短语，然后在 Codex 请求重启。MCP 会先校验审批与档案、公钥、服务是否匹配，并核对生产控制面的活动下载队列。审批只能用一次，失败也需要重新批准。审批和结果写入本机 SQLite 审计表。

## 边界与排障

- 工具只能选择本机保存的档案 ID，所有远程命令由服务端代码固定。凭据仅用于 SSH 认证，经本机已有的 FinalShell 凭据辅助程序处理，不写入 MCP 配置或工具结果。
- 主机公钥缺失或不匹配时停止登录。先通过服务商控制台核对新的主机公钥，再在 FinalShell 内更新。已有连接登录失败时，应在 FinalShell 中更新凭据或确认目标网络。
- 此 MCP 在本机登录用户的权限下运行并沿用各档案的远端账号。审批和白名单约束 MCP 工具，远端账号的权限仍由服务器授权决定。可通过操作系统的文件权限保护本机档案和审批数据库。
- 通过 `stdio` 运行，不开放 MCP 监听端口。运行环境的版本见 [requirements.txt](requirements.txt)。

`verify-all` 会对所有保存档案分别做一次连接核验。它只尝试登录，不运行远程命令。可以使用上面的命令，把末尾的 `approve-restart ...` 换成 `verify-all`。
