# 雾 NAS 无公网传输节点接入

管理台沿用 `https://v.fogidc.com`。网页账号使用 `POST /api/auth/login` 和会话 Cookie，桌面端也可用同一账号注册接收设备，或导入已有节点凭据包。每个反向 Provider 单独注册为 `provider`，使用自己的节点令牌和 SSH 密钥。

传输入口使用独立子域名，例如 `relay.fogidc.com`。雷池终止公网 HTTPS，再通过同机或受控私网将 HTTP 转发到 Nginx 源站。Nginx 把固定的 `/r/<node_id>/agent/` 路径转给该节点专属的 SSH 回环端口。节点主动出站连接 SSH，中继账号只能打开预配的一个回环端口。使用单独可达的 SSH 主机名，DNS 指向中继服务器。

## 给第一台节点开通

1. 在控制面创建专用 Provider 节点 ID，例如 `ext-home-1`，添加 `reverse_relay` 标签，加入启用的存储资源池。国内节点保持区域标记，需允许供流时由管理员加 `allow_cn_egress`。存储目录仅放明确要供流的文件。
2. 在设备上生成专用 Ed25519 密钥，把**公钥**提供给中继管理员。录入经过独立核对的 SSH 主机公钥至设备的 `known_hosts`。自定义 SSH 端口使用 `[ssh-host]:port` 的主机格式。
3. 在中继服务器创建独立 `fog-r-*` 用户，配置不可登录 shell 并禁用密码登录。用下面的本地清单生成配置，所有地址替换成实际值。

```json
{
  "origin": "https://relay.example.com",
  "origin_ip": "172.18.0.1",
  "safeline_ip": "172.18.0.4",
  "origin_port": 34180,
  "nodes": [
    {
      "node_id": "ext-home-1",
      "ssh_user": "fog-r-home-1",
      "remote_port": 34181,
      "public_key": "ssh-ed25519 <公钥正文>",
      "allow_upload": false
    }
  ]
}
```

```sh
python scripts/render_reverse_relay.py relay-roster.json ./rendered-relay
```

4. 把生成的密钥文件放入 `/etc/ssh/authorized_keys/`，设置目录归 root 所有，节点用户只能读取自己的公钥文件。合并 SSH 的 Match 文件前执行 `sshd -t`，核对 `sshd -T -C user=fog-r-home-1,host=localhost,addr=127.0.0.1` 中的最终权限。安装 Nginx 源站配置前执行 `nginx -t`。发布两份配置时保留回滚副本。
5. 在雷池新增 HTTPS 站点，源站指向配置中的私网 IP 和端口，保留原请求 Host、路径、Range、Authorization、Content-Range 和 FogNAS 的 `X-VPSAgg-*` 请求头。源站端口防火墙仅放行雷池的私网地址。数据入口保持流式转发，关闭改写正文的功能和缓存。启用上传时验证 64 MiB 以内的请求体限制和足够的源站超时。DNS 和证书验证通过后，再启动首台节点。
6. 控制面在现有直连 HTTPS 配置下增加 `CP_DATA_PLANE_REVERSE_RELAY_ORIGIN=https://relay.example.com`。群晖接收端增加 `VPSAGG_REVERSE_RELAY_ORIGIN=https://relay.example.com` 并更新接收端代码。需要作为桌面上传通道时，同时配置清单 `allow_upload: true`、节点 `upload_provider` 标签，以及参与互拷的各 Provider 上的 `VPSAGG_REVERSE_RELAY_ORIGIN` 和相应代码。原有直连 Provider 继续使用私有 CA。

## 启动设备

Windows 需要 Python 3.9 或以上版本的 `py.exe` 启动器，以及系统的 OpenSSH Client。把下列文件放进 `%APPDATA%\FogNAS\provider-relay`。若设置过 `FOGNAS_HOME`，使用该数据目录。目录和私钥权限应只授予当前运行 FogNAS 的账户，SSH 密钥采用可由该账户后台读取的专用密钥。

| 文件 | 内容 |
| --- | --- |
| `relay.json` | 下方的连接配置 |
| `node.token` | 此 Provider 的节点令牌 |
| `id_ed25519` | 本机生成的专用 SSH 私钥 |
| `known_hosts` | 已核对的中继 SSH 主机公钥 |
| `provider-ca.pem` | 需要互拷时使用的现有 Provider 私有 CA |

```json
{
  "node_id": "ext-home-1",
  "control_url": "https://v.fogidc.com",
  "relay_origin": "https://relay.example.com",
  "ssh_host": "ssh-relay.example.com",
  "ssh_user": "fog-r-home-1",
  "ssh_port": 22,
  "remote_port": 34181
}
```

新版 FogNAS 后台检测到配置后自动启动 Provider，供流目录为同级的 `provider-share`，两者是独立目录。要停止供流，把 `relay.json` 移出该目录。

Linux 可从同一发布包运行 `python3 -m app.agent.provider_reverse --config /etc/fognas-reverse/relay.json --root /srv/fognas-provider`。由独立用户运行并将 `node.token`、SSH 私钥设为 `0600`。

## 发布检查

- `/install-provider.sh` 应返回 shell 脚本，`/provider-agent/provider_runtime.py` 应返回 Python 源码。两条路由应先转发到控制面，再由应用处理。
- 中继域名 `/r/<node_id>/agent/health` 返回当前节点 ID。未注册的节点路径返回 404。带凭据请求只使用配置的 HTTPS 入口。
- 用实际传输计划验证未带令牌的文件请求返回 401，带有效令牌的请求返回 206，群晖端完成 SHA-256 校验。启用上传时，再验证分片、互拷与清理。
- 如果管理台也接入雷池，按原域名配置 HTTPS 站点并验证同源登录、Secure 会话 Cookie、桌面注册、流式任务状态和安装器路由。管理站点的 Nginx 应只信任来自已配置 WAF 源站链路的代理头。
- 下线单点时先移除其存储池授权，停用中继 SSH 公钥及 Nginx 对应路径，最后回收节点令牌。
