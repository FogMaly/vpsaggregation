# 正式网页安装器隔离 E2E

这个实验直接从隔离控制面的真实 `/install-node.sh` 下载
`control-plane/app/api/routes/install.py` 中的 `INSTALL_SCRIPT`，不会调用
`full_chain_e2e/node_enroll.py` 代替安装器。

## 覆盖范围

1. 初始化唯一 Owner，启用 TOTP，并建立 MFA/step-up 会话。
2. 通过精确的一次性审批创建 Provider、Consumer 两张设备票据。
3. 两台节点通过受控伪终端私密输入票据，由正式安装器完成 claim、等待审批、
   获取单次 quarantine PAK、加入真实 Headscale、ACK、身份绑定和首次 heartbeat。
4. 安装器从真实 API 下载内容寻址的 data-plane bundle，校验 SHA-256、安全解包，
   创建非 root 账号并启动正式 unit。
5. 重启安装后的 data-plane 服务，要求 PID、active-enter 时间和进程写入的状态文件
   同时变化，不能由测试伪造状态。
6. 通过两台真实 `tailscaled` 传输 32 MiB 正文，强制中断后从 checkpoint 恢复，
   校验完整 SHA-256。
7. 撤销 Consumer enrollment，验证 Headscale 身份断开，并在能力自然过期前拒绝旧
   ticket、claim token、node token 和 transfer capability。
8. 抓取隔离 underlay，要求控制面、Headscale、PostgreSQL、Redis 都是 TLS，节点正文
   只经 WireGuard；TCP/18080、正文哨兵和控制头明文计数必须为零。

## systemd 边界

固定 Debian 测试容器以 `sleep` 作为 PID 1，不能可靠运行完整 systemd/journald。
实验因此使用范围受限的 `systemctl-shim`：它读取正式安装器生成的 unit 和
`EnvironmentFile`，按 `User`/`Group` 降权并真实启动、停止和重启进程，返回真实 PID
和 active-enter 时间。它不生成 inventory、heartbeat、transfer、identity 或任何
控制面 ACK。生产 VPS 仍必须由真正 systemd 验收。

## 运行

```bash
bash control-plane/tests/integration/formal_installer_e2e/run.sh
```

也可以把证据目录作为第一个参数传入。所有运行时秘密只存在于 `umask 077` 的临时
实验目录、节点安装器自己的 0600 配置或进程内存；最终 JSON 与 pcap 为 0600，输出
目录包含可复验的 `SHA256SUMS`。脚本仅删除本次随机前缀的容器、网络、镜像和临时目录。

2026-07-22 的首次通过证据位于：

`/var/tmp/vpsaggregation-evidence/formal-installer-dev8-20260722T180258Z/`

该次实测传输 33,554,569 字节，撤销传播 1.789 秒，underlay 捕获 11,689 个
WireGuard UDP 包，所有明文泄漏计数为 0。
