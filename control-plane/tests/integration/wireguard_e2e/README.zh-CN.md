# 真实 WireGuard 数据面隔离验收

这套 harness 用一个临时 Headscale 和两个独立 Linux 容器验证当前仓库的数据面，
不连接生产 API、生产数据库，也不读取生产凭据。Provider 容器运行真实的
`agent/vpsagg_data_plane.py`，Consumer 容器运行真实的
`app.agent.consumer_downloader`。

## 它实际证明什么

一次通过的运行必须同时满足：

1. Headscale `v0.29.2` 给两个容器分配不同的数字节点 ID 和 Overlay IP；两边
   `tailscaled` 的 LocalAPI `Self.ID` 与 Headscale 权威记录一致。
2. Consumer 对 Provider 执行真实的 `status -> whois -> ts-dial 101 -> whois`，
   Bearer capability 只在完成这四步后写入升级后的流。
3. Provider 对每次 HEAD 和 GET 重新读取自己的 `Self.ID`、监听 IP，并通过自己
   的 LocalAPI `whois` 验证来访 Consumer 的节点 ID 和源 Overlay IP。
4. 8 MiB 以上的随机正文被拆成至少四个连续 Range chunk，每个 chunk 都有权威
   SHA-256。首轮 Consumer 在 checkpoint 已持久化至少一个、但尚未完成全部 chunk
   时收到真实 `SIGTERM`；partial file 和 checkpoint v2 必须保留。
5. 第二轮保持同一个 `plan_id`、range、chunk 与 checkpoint fingerprint，只刷新
   60 秒 capability。最终报告必须有 `resumed_chunk_count > 0`，所有 chunk hash、
   计划 SHA-256、下载结果 SHA-256 和落盘文件 SHA-256 完全一致。
6. Consumer 的 `eth0` 抓包中存在直连 UDP 数据，同时不存在 TCP/18080；正文每
   1 MiB 放置一次的固定明文哨兵也不能在底层抓包中出现。
7. Tailscale peer 计数器中 Provider `TxBytes` 和 Consumer `RxBytes` 的增量都覆盖
   第二轮实际需要重新传输的字节，且 `tailscale ping` 已收敛到容器间的直接路径。
8. 完成正文后会再签发一枚 60 秒 capability，随后由临时 Headscale 对 Consumer
   执行 expire 和 delete。Consumer LocalAPI 离开 `Running`、Provider 的 WireGuard
   peer authority 消失后，在 token 仍有效时分别尝试 HEAD 和 GET；两者都不能得到
   200/206，文件正文必须为 0 字节，Provider 成功文件响应计数也不能增加。
9. Headscale 注册 Key、节点 Token 和 60 秒 transfer token 都只存在于权限为
   `0600` 的临时目录，最终证据与 Consumer 报告不得包含任何一个 Token。

这不是用普通 HTTP 套一个“wireguard”标签。Consumer 使用 root-owned
`tailscaled.sock` 建立 `ts-dial`，而底层抓包验证 Overlay 外侧只看到 WireGuard
UDP 密文。

## 运行

需要 Linux、Docker、`/dev/net/tun`、root Docker 权限，以及本机安装的
`tailscale`/`tailscaled`。脚本会校验本地缓存的 Headscale 和 Debian 基础镜像
是否为审查过的 digest；节点镜像构建完成后，整个运行期网络使用 Docker
`--internal`，没有任何宿主机端口映射。

```bash
cd /opt/vpsaggregation
./control-plane/tests/integration/wireguard_e2e/run_resumable_revoke.sh \
  /tmp/vpsagg-wireguard-evidence
```

通过后只保留三个不含凭据的文件：

- `wireguard-resume-revoke-e2e.json`：身份、checkpoint 恢复、撤销拒绝、控制循环、
  传输和内容完整性证据；
- `underlay-wireguard.pcap`：只捕获两个临时节点之间的底层数据包；
- `SHA256SUMS`：上述两个文件的校验值。

验证证据：

```bash
cd /tmp/vpsagg-wireguard-evidence
sha256sum -c SHA256SUMS
```

脚本默认无论成功失败都会删除临时容器、内部网络、Headscale 数据卷、节点镜像和
含凭据的工作目录。只在调试隔离环境时可设
`VPSAGG_WIREGUARD_LAB_KEEP=1`；此模式会保留含临时测试凭据的 `0700` 工作目录，
排障结束后必须手动清理。

## 明确不代表什么

本 harness 故意不模拟完整生产控制面。Provider 使用的本地 stub 只确认
data-plane status 和 inventory 两个循环，plan 与短期 capability 在测试进程内离线
生成。因此它不能替代以下验收：

- 生产数据库中的 planner、lease、progress、report、outbox 和审计链；
- 真实 VPS 跨 NAT 的 direct/DERP 切换；
- 生产 Headscale 的身份撤销、节点 disable、policy/route 撤销传播时间；
- 双站点、六 Relay、PITR、恢复演练和容量测试。

它只补上此前单元测试中 LocalAPI 为 fake 的关键缺口：当前 Provider/Consumer 代码
确实可以在两个真实 tailscaled 身份之间完成加密正文传输。
