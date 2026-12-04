# 完整控制链与数据链隔离验收

这套 harness 在一次性 Docker 内网中启动真实 PostgreSQL、Redis、Headscale、
VPSAggregation API、Provider 和 Consumer，验证的不是单个接口，而是同一条端到端链路。
所有基础镜像均锁定 digest，实验不读取生产 API、数据库或凭据。

## 覆盖范围

1. 初始化本地唯一 owner，绑定并确认 TOTP，取得近期 step-up 会话。
2. 分别创建 Provider、Consumer 票据，由设备 claim，再由 owner 通过精确审批执行。
3. 控制面向 Headscale 签发一次性 PAK；节点加入 `tag:quarantine`，回读真实 Peer ID，
   绑定网络身份并晋升到目标标签。
4. 节点用各自的实际 `node_id` 发送心跳。Provider 发布 generation-bound manifest 和
   inventory，控制面建立存储池、文件授权、传输请求、计划、短期 capability 和租约。
5. Consumer 通过 Tailscale LocalAPI 连接 Provider 的 Overlay IP。传输首块后停止 Worker，
   保留原子 checkpoint，再启动同一 Worker 续传，最后校验完整 SHA-256 并持久化报告。
6. 创建另一条未完成计划后撤销 Consumer enrollment，等待 Headscale 身份离开
   `Running`；旧 capability 即使尚未自然到期也不能再取得正文。
7. 在 Docker bridge 抓包，要求 API、Headscale、PostgreSQL、Redis 均出现 TLS 流量，
   节点间出现 WireGuard UDP，底层不得出现 TCP/18080、正文哨兵、认证头或控制路径明文。

## 运行

主机需要 Docker、`/dev/net/tun`、Tailscale 二进制、`tcpdump`、OpenSSL、jq，以及已安装
依赖的 `control-plane/.venv`。运行：

```bash
control-plane/tests/integration/full_chain_e2e/run.sh
```

默认将脱敏 JSON、pcap 和 `SHA256SUMS` 写到
`/var/tmp/vpsaggregation-evidence/full-chain-<RUN_ID>/`，成功或失败后只按本次随机前缀
删除容器、网络和测试镜像，不执行全局 prune。调试时可设置
`VPSAGG_FULL_CHAIN_LAB_KEEP=1` 保留现场；现场包含短期秘密，只能保存在受控主机并在诊断后
按精确前缀删除。

## 验收边界

通过结果证明当前仓库的本地账号、审批、设备接入、Headscale 控制、身份绑定、库存、
授权、计划、租约、断点续传、完整性校验和撤销可以在同一条真实隔离链路中协作，且五类
传输链路均有加密证据。它不等于生产已经有正式设备：Cloudflare、生产域名、外部 VPS、
DERP 路径、真实 NAS/S3、双站点恢复和容量仍必须分别用实机证据验收。
