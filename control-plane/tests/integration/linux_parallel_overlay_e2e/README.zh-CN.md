# Linux 双控制面并行 Overlay E2E

这是对 Linux 冲突自动隔离路径的真实隔离验收。每台临时节点先启动并登录真实
`tailscaled` 到临时 Headscale A；随后从临时 VPSAggregation API 下载正式
`/install-node.sh`，自动发现不同 ControlURL，并创建 `vpsaggregation-overlay`
network namespace、`vpsagg0` TUN、独立 state/LocalAPI socket，登录临时
Headscale B。

运行：

```bash
bash control-plane/tests/integration/linux_parallel_overlay_e2e/run.sh
```

通过时，证据 JSON 断言默认 daemon 在安装、传输、撤销、卸载前后均未变化：

- `MainPID`、state SHA-256、LocalAPI socket device/inode；
- `Self.ID`、Overlay IP、`ControlURL`；
- `tailscale0` link/address JSON、policy rule 和 route table 52。

同时验收受管实例位于 `vpsaggregation-overlay`、持有 `vpsagg0` 与 Headscale B
身份、data-plane 进程确实在相同 namespace，且 Provider/Consumer 完成真实
WireGuard 传输、强制停止后的 checkpoint 恢复、最终 SHA-256、撤销拒绝。最后执行
正式 `--uninstall`，要求受管 state/netns 消失而默认 A identity 的每个字段仍不变。

在正式接入前，实验还会对相同安装器字节分别注入 Overlay `ExecStart`、
`ExecStartPost` 和最终 helper verify 失败，要求 namespace/veth/firewall/marker/state/
socket/unit 全部回滚、`ip_forward` 恢复、默认 A identity 不变，并立即完成一次无注入的
setup/cleanup 重试；重试中再次调用 setup，要求既有受管 PID、state 和 unit 哈希不变。

容器使用 `--privileged` 仅用于临时容器内创建 kernel netns/veth/NAT 和 TUN；Docker
网络、两套 Headscale、PostgreSQL、Redis、证书和凭据均按随机前缀创建，默认结束后精确
删除。本实验不能连接生产 API、生产 Headscale 或生产节点。测试节点 PID 1 仍为
`sleep`，所以 `systemctl` 是范围受限 shim；它真实执行安装器生成的 unit，且将
`NetworkNamespacePath=/run/netns/vpsaggregation-overlay` 变为真实 `ip netns exec`，
不会伪造安装、身份、心跳、传输、哈希或撤销结果。
