# Headscale / Tailscale 生产接入清单

## 默认网络模式

完整 Agent 安装器默认使用 split tunnel：

- Tailscale 分配地址和 Headscale 批准的子网路由走 `tailscale0`。
- 普通公网流量继续走设备原有默认路由。
- 客户端接受 Headscale 子网路由和 MagicDNS。
- 不会自动选择 Exit Node，也不会静默切换已有的其他 tailnet。

只有显式传入 `--exit-node <node-or-ip>` 时，公网流量才通过对应 VPS；此时安装器同时保留设备本地 LAN 访问。

## 上线前必须准备

1. 为控制台和 Headscale 分别准备设备可访问的 HTTPS 域名与有效证书。
2. 固定 Headscale 版本；创建无生产权限的 `operator` canary 用户和同时承担
   tag ownership/受控 enrollment 的 `tag-admin` 用户。生产
   `CP_OVERLAY_ENROLLMENT_USER_ID` 必须指向后者，管理 API Key 只放在控制端秘密存储。
3. 配置 `CP_OVERLAY_*` 环境变量，重启 API 后验证 `/api/overlay/health`。
4. 根据真实主体、tag 和服务收紧 ACL。仓库里的 `acl.hujson` 当前是默认拒绝的
   示例 Grants，不含 `* -> *:*`；其中 `10.42.0.0/16` 和 `10.43.0.0/24` 是占位
   CIDR，必须替换。上线前运行固定版本的 Headscale policy check，并实测允许与拒绝路径。
5. 防火墙允许客户端访问控制端和 Headscale TCP 443，并允许 Tailscale UDP 直连；受限网络需要可用 DERP。
6. 确认 MagicDNS 的 base domain 和上游 DNS。安装器默认传递
   `--accept-dns=true`，会接受 Headscale 下发的 DNS；若不希望覆盖设备 resolver，
   显式传 `--no-accept-dns`。split DNS 必须在每个目标站点真实验证后启用。

## 身份、标签和审批顺序

1. 设备使用 10 分钟一次性票据认领 draft Agent 身份；批准前不得创建 Headscale PAK。
2. 独立管理员核对工单预期值、服务端观测来源与设备自报值；hostname、IP 或自报 role
   不能自动获得权限。
3. 执行批准后，由控制面以 `tag-admin` enrollment owner 签发仅携带
   `tag:quarantine` 的 15 分钟单次 PAK；ACL 不给该 tag 任何 grant。绑定时精确核对
   Provider ID、PAK、注册方式和隔离 tag，再提升为批准 tag 并 read back。设备和外部
   Agent 不能提交或覆盖 tag。
4. Site gateway 只发布明确的 LAN CIDR。每条路由先保持 pending，由管理员在
   Headscale API/CLI 批准并 read back `approvedRoutes`；Compose 模板不会自动批准
   路由，也不会自动调用控制面 route API。
5. 控制面中的 `network_routes.state=approved` 是规范化记录，不等于 provider 已
   生效；只有 provider publish 成功且 read-back 通过，才记录为实际可用。撤销时先
   过期 provider node/route，失败必须保留 `revocation_pending` 并告警。

## 访问 NAS / 局域网子网

只有 Tailnet 节点地址互访时不需要子网路由。访问 NAS 所在的普通 LAN 地址还需要：

1. 选择一台能访问 NAS LAN 的 Linux/OpenWrt 设备作为 subnet router。
2. 开启 IPv4/IPv6 转发。
3. 在该设备上发布明确的 LAN CIDR，不要发布与客户端本地网络冲突的网段。
4. 在 Headscale 中审批这些路由。
5. 验证客户端路由、ACL、NAS 防火墙和回程路径。

路由审批必须绑定到已核对的 provider node ID 和精确前缀。不要因为两个网关属于同一
站点就批准它们发布任意 CIDR；示例站点网段也不能直接用于生产。

## 可选公网 Exit Node

需要让公网经某台 VPS 时：

1. 在出口 VPS 上开启转发并发布 Exit Node。
2. 在 Headscale 中审批 `0.0.0.0/0` 和 `::/0` 路由。
3. 通过 ACL 限制哪些节点可以使用该出口。
4. 验证出口 VPS 的 NAT、防火墙、DNS、IPv6 和带宽上限。
5. 只在目标设备安装命令中显式添加 `--exit-node`，不要作为全局默认值。

## 验收矩阵

- Tailnet IP 互 ping，至少验证一条直连和一条 DERP fallback。
- 客户端可访问控制端、Headscale、NAS 私网服务和普通公网网站。
- 未授权主体对控制端、站点 CIDR 和服务端口的访问均被拒绝；服务目录的解析结果与
  Headscale Grants、subnet route 和应用层认证保持一致。
- split tunnel 下公网出口 IP 保持设备原出口；Exit Node 模式下才变为指定 VPS。
- 重启设备、`tailscaled` 和 Agent 后连接自动恢复。
- 一次性 Headscale Key 使用后不可复用，Agent 配置中不含该 Key。
- Agent 断网重试、升级失败回滚、节点 Token 重置和卸载流程通过。

## 尚未完成的产品化项

- Windows、macOS、OpenWrt 和 Synology 的原生安装包与服务管理。
- 用一次性安装票据替代复制命令中的长期节点 Token。
- Agent 下载制品的版本清单、SHA-256 固定值和签名验证。
- 将受控的 tag/route 审批编排进控制台（当前仍要求独立管理员人工操作和 provider
  read-back，不能把数据库状态当成实际路由已发布）。
- 把 Provider、Consumer 和存储正文 executor 纳入统一 Agent 生命周期。
- 自托管 DERP、指标告警和真实多设备故障演练。
