# 群晖 DSM 和 SSH 入口

`nas.fogidc.com` 由负载均衡器选择美国或国内入口。每个入口依次经过本站雷池、独立的访问验证和本机至群晖的私有隧道。验证后，页面提供 DSM 登录与 SSH 连接说明。DSM 继续要求自己的账号认证。直达 DSM 资源路径也需要验证。

## 接入地址

| 用途 | 地址 |
| --- | --- |
| 受保护的链接页 | `https://nas.fogidc.com/_access/` |
| 受保护的 DSM 登录页 | `https://nas.fogidc.com/` |
| 负载均衡探测 | `GET /_access/healthz`，本地 DSM 可用时返回 `200` 和 `fognas-nas-ready` |
| 雷池站点监听 | `127.0.0.1:34180` 或仅允许环回流量的同端口监听 |
| 雷池源站 | `http://172.17.0.1:34179`，保留 Host `nas.fogidc.com` |
| DSM 私有转发 | VPS `127.0.0.1:34182` 到群晖 `127.0.0.1:5000` |
| SSH 私有转发 | VPS `127.0.0.1:34183` 到群晖 `127.0.0.1:42` |

群晖的两个 TCP 目的端口都通过专用出站 SSH 隧道转发。现有 WebDAV、FogNAS 文件传输和 DSM 本地入口独立运行。

国内宁波 4H8G（`140.210.12.189`）和美国 2H2G（`104.224.159.15`）各运行一套雷池和受保护的 DSM 源站。两台各有一条私有隧道和 SSH 跳板，直接连到群晖。

雷池站点运行于审查模式。健康探测先经过本站雷池，再检查本机至 DSM 的私有隧道。两个入口使用相同的前置认证账号。

## 安装和验收

1. VPS 安装 SSH Match 配置，建立 `fog-r-sa6400` 和 `fog-j-sa6400` 两个无登录 shell 的账号。使用 root 所有的 `/etc/ssh/authorized_keys/`。群晖使用专用 Ed25519 私钥，通过已核验的 VPS 公钥建立隧道。跳板账号接受单独授权的操作者公钥。
   - 反向用户的公钥选项为 `restrict,port-forwarding,permitlisten="127.0.0.1:34182",permitlisten="127.0.0.1:34183"`。
   - 跳板用户的公钥选项为 `restrict,port-forwarding,permitopen="127.0.0.1:34183"`。
2. 群晖使用 `nas-ssh.conf.template` 和 `nas-access-tunnel.service` 启动出站隧道。每台中转都使用自己的主机公钥、专用密钥和 systemd 实例。VPS 运行 `sshd -t` 后重载。用 `ss` 核对两个远端监听均为环回。确认跳板账号可访问群晖的 SSH 端口，访问其他端口或请求 shell 时被拒绝。
3. 两台各安装 `nginx-origin.conf.template`。源站按 `set_real_ip_from 127.0.0.1` 和 `172.16.0.0/12` 递归解析雷池追加的 `X-Forwarded-For`，在 Tunnel 和直连 HTTPS 两种接入下都取得真实来源。`health.conf`、`ready.txt` 和 `login-gateway.conf` 放入容器的 `/etc/nginx/certs/fognas-nas-access`，`/_access/` 下的登录、入口、SSH 和设备页面统一由登录网关渲染。将 `login_server.py`、`login.html`、`login.css`、`shanhai.svg`、`seal.svg` 和 `fognas_ssh_gate_sync.py` 放入 `/opt/fognas-nas-login`，启动 `fognas-nas-login.service`。两台通过 systemd 读取权限为 `0600` 的 `/etc/fognas-nas-access/login.json`，使用同一份账号、scrypt 密码哈希和会话签名密钥。浏览器会话有效期为 8 小时。DSM 维护自己的登录会话。
   - 防爆破：同一来源（IPv6 按 /64）15 分钟内失败 5 次即封禁，首次 15 分钟，每次再犯加倍，最长 24 小时，七天无再犯后清零。10 分钟内全局失败达到 40 次时进入警戒，阈值降为 2 次。蜜罐字段被填写时直接封禁。封禁记录保存在 `StateDirectory`（`/var/lib/fognas-nas-login`），重启后仍有效，并导出 `banned-sources.txt`。日志以 `fognas-login event=` 开头写入 journal，可供 fail2ban 使用。
   - 记住设备：登录时勾选后签发 30 天设备 Cookie，会话到期自动续期。设备页可撤销；在已记住的设备上退出后，下次需点击「以此设备继续」。主备两个入口各自记录设备；在 `login.json` 中递增 `device_epoch` 可同时作废全部设备。
   - SSH 开通：`login.json` 写入 `"ssh": {"host": "nas.fogidc.com", "port": 42, "user": "..."}` 后，入口页可为当前来源开通 SSH，默认 12 小时（`ssh_allow_hours`）。接管 42 端口时启用 `fognas-ssh-gate-sync.path` 和 `.timer`，由 root 把开通名单写成 nftables 表 `fognas_ssh_gate`：已建立的连接保持，新连接只放行已开通来源。直连 HTTPS 布局再加 `--web-port 5001`，被封禁来源在防火墙层即被丢弃。
   - 页面背景由 `gen_shanhai.py` 生成，修改后重新运行即可。测试：`python -m pytest tests -q`。
4. 在两台雷池分别创建 `nas.fogidc.com` 防护站点，使用各自宿主机的 Docker 私网地址 `172.17.0.1:34179` 回源。保留原 Host、TLS 转发头和 WebSocket Upgrade。先启用持久防火墙规则，丢弃非环回网卡上目的端口为 `9443`、`34179`、`34180`、`34182` 或 `34183` 的 TCP 包，再让源站增加私网监听。关闭请求正文、凭据字段和验证码等敏感值的记录。
   - 请求都由本机 cloudflared 转入，雷池默认只能看到 `127.0.0.1`。在全局代理配置把源 IP 改为从 HTTP Header `CF-Connecting-IP` 获取（`PUT /api/open/global/proxy`，只提交 `ip_source` 和 `ip_value`；社区版不支持单站点设置）。缺少该请求头时雷池回退为连接地址。站点端口只接受环回流量，外部无法伪造该头。
5. 创建两个独立的 Cloudflare Tunnel，为每台配置独立连接令牌。把各自的令牌放在本机 root 可读的 `/etc/fognas-nas-access/cloudflare-tunnel.token`，按 [systemd 服务](cloudflared-nas.service) 启动。每条 Tunnel 的应用都回源到该机的 `http://127.0.0.1:34180`，源站 Host 为 `nas.fogidc.com`。国内公网 443 从海外探测会被重置，Tunnel 使用 VPS 主动出站连接。
6. 在 Cloudflare 为 `nas.fogidc.com` 创建代理型 HTTP(S) 负载均衡器。两台的独立 Tunnel UUID 分别作为两个源站池的地址，形如 `<UUID>.cfargotunnel.com`。配置 HTTPS monitor 检查 `/_access/healthz`，Host 使用各源站的应用名，成功条件为 HTTP 200 和响应标记 `fognas-nas-ready`。启用会话亲和，选择支持故障转移的选路策略，禁用 DSM 域名缓存。
7. 分别验证两条线路。未登录访问 `/_access/`、`/_access/ssh/` 或 `/` 应跳转到 `/_access/login`，登录后可访问入口及 DSM 登录页。使用一路签发的 Cookie 验证另一路也能恢复登录状态。探活地址继续返回 `200 fognas-nas-ready`。

SSH 使用本机客户端。操作者的 SSH 配置需要一段跳板定义和一段群晖定义，分别固定 VPS 与群晖主机公钥。跳板定义使用 `fog-j-sa6400` 与选定中转地址，群晖定义使用 `ProxyJump`、`HostName 127.0.0.1`、`Port 34183` 和既有群晖用户名。设置独立 `HostKeyAlias`，用于匹配已核对的群晖公钥。

如果要暂停对外访问，撤下新域名的 Nginx 站点和 DNS 记录。注销专用公钥并停止群晖隧道可以同时关停两个回环入口。
