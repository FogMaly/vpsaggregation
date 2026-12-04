# Headscale 一致性备份结果（2026-07-19）

## 结果

2026-07-19 20:12 UTC 对正在运行的 Headscale `v0.29.2` 做了短暂停机一致性快照。备份不依赖临时拉取 Docker Hub 镜像；直接从宿主机 Docker volume 复制数据，打包后立即恢复服务。健康检查通过，四个 canary 节点随后均恢复在线。

- 归档：`/var/backups/vpsaggregation/headscale-20260719T201242Z.tar.gz`
- 权限：`0600 root:root`
- 大小：`11931` bytes
- SHA-256：`3d362f92fd8ce832343c0682f42ef8cdda71409326f3dd2060e3c8cd8b12748d`
- 校验文件：同名 `.sha256`，权限 `0600`

归档包含：

- 已 checkpoint 的 `db.sqlite` 和 `noise_private.key`；
- `config.yaml`、`acl.hujson`、Compose 文件和固定镜像环境；
- 当前临时 Headscale Nginx vhost；
- 对应 TLS 证书和私钥。

## 边界

- 这是同机本地恢复点，不是异地备份、对象锁或 WORM。主机磁盘整体损坏时它不能提供灾难恢复。
- 当前使用公共 DERP，因此没有自建 DERP private key；部署六个自建 Relay 后必须把每个 Relay 身份和配置纳入独立备份。
- 本次只完成了归档一致性和在线恢复检查，尚未在备用 Headscale 实例执行完整恢复演练，不能据此宣称 `RTO 15m / RPO 5m` 达标。
- 归档包含 Noise key 和 TLS 私钥，只能进入加密、受审计且有保留策略的备份目标，不得提交到 Git、工单或普通对象存储。

下一步应把此归档复制到独立加密目标，在隔离 DNS 名称和备用实例恢复，核对节点、用户、路由和 ACL revision，再让测试客户端重连并记录 RTO/RPO。
