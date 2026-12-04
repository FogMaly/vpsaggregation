# Headscale 专用控制隧道

这个隧道只解决部分家庭网络无法访问 Headscale 公网 IPv4 的问题。群晖上独立的
`tailscaled` 通过本机 HTTP CONNECT 代理，把 `n.fogmaly.top:443` 的 Noise 控制连接
封装为 VLESS over WebSocket over TLS，经 Cloudflare IPv6 到达控制机。文件正文仍由
Tailscale/WireGuard 的直连或 DERP 数据面承载，不经过这个隧道。

边界：

- 客户端代理只监听 `127.0.0.1:20808`，不对局域网开放。
- 服务端 VLESS 只允许访问 `n.fogmaly.top:443`，不能作为通用出口。
- UUID 只存在于权限为 `0600` 的运行配置，不提交仓库。
- 只给 VPSAggregation 的独立 `tailscaled` 注入 `HTTPS_PROXY`，不修改 DSM 全局代理，
  也不修改群晖已有的个人 Tailscale 服务。
- 如果 DSM 官方包的协议版本低于 Headscale 最低要求，托管 Overlay 使用
  `/usr/local/lib/vpsaggregation-overlay/bin` 中单独校验过的 Tailscale 二进制；DSM 包和
  个人会话仍保持原版本。
- 生产二进制固定到 sing-box 1.13.14，并在安装前核对 GitHub Release API 公布的
  SHA-256 digest。

Nginx 在 `n.fogidc.com` 的 443 vhost 中把精确路径
`/_vpsaggregation/control/v1` 转发到 `127.0.0.1:34118`，需要禁用请求和响应缓冲并把
读写超时设置为一小时。
