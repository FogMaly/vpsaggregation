# Headscale 路由与策略真实链路验收

这个隔离实验不是 mock。它会启动真实 Headscale 0.29.2、两台真实
`tailscaled`、PostgreSQL、Redis、VPSAggregation API，以及一台只连接站点
局域网的 HTTPS 目标机。

验收顺序如下：

1. 唯一 Owner 完成本地账号初始化、TOTP MFA 和单 Owner 高危审批。
2. 通过正式设备接入 API 注册 `compute` 客户端和 `site-gateway` 网关；接入期间
   两端保持 `shields-up`，网关仅在 `connected`、目标标签权威读回且客户端 deny
   netmap 稳定收敛后解除，并记录收敛秒数。
3. 网关广告站点网段；网站创建 route，再由 Owner 批准。
4. VPSAggregation 写入 durable outbox，调用 Headscale
   `approve_routes`，并以节点清单权威读回。
5. 初始 deny 策略下，已批准路由仍不能访问；发布 allow 后，客户端通过
   WireGuard 和子网路由下载 HTTPS 正文并校验 SHA-256。
6. 保持 allow、撤回路由后，子网访问中断，但网关 Overlay IP 仍可访问；
   重新批准后恢复。
7. 在 Headscale 侧手工删除已完成的批准，后台权威扫描必须在 120 秒内
   发现漂移，并通过一条新的 durable mutation 自动修复。
8. 回滚到 deny 后，直接访问 Overlay IP 和子网 IP 都失败，证明服务入口
   不能靠直接写 IP 绕过 ACL。
9. 最终撤回路由，Headscale 权威状态必须没有该前缀。
10. 保存控制面/Headscale/数据面状态、传播时间、pcap 和 SHA-256；pcap 中
   不得出现正文哨兵或 HTTP 明文。

运行：

```bash
sudo control-plane/tests/integration/headscale_route_policy_e2e/run.sh
```

默认输出到 `/var/tmp/vpsaggregation-evidence/headscale-route-policy-*`。
实验使用独立 Docker 网络和临时数据，默认结束后自动清理，不会连接或修改
生产 Headscale、Cloudflare、生产节点和生产数据库。
