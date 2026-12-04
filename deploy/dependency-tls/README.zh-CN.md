# 生产依赖 TLS 边界

控制面到 PostgreSQL 与 Redis 即使都在同一台宿主机上，也必须验证服务端证书并加密。
Docker 端口只能发布到 `127.0.0.1`，数据库同时用 `hostnossl ... reject` 拒绝降级，Redis
同时关闭明文端口。服务端证书必须包含 `IP:127.0.0.1`；只写 CN 不能通过主机名校验。

生产文件位于 `/etc/vpsaggregation/pki`。CA 私钥不挂载进任何容器；PostgreSQL 私钥为
UID/GID `70:70`、Redis 私钥为 `999:1000`，权限均为 `0600`。证书轮换时先在备用端口
验证正确 CA、错误 CA、错误主机名与明文降级，再滚动重建服务。

`postgres-hba.conf` 中的 Docker gateway 是部署事实，不是固定产品默认值。每次重建前用
`docker network inspect bridge` 回读；不一致时先更新精确 `/32`，禁止为了省事放宽为整个
Docker 网段。

切换前必须同时保留逻辑备份和停机卷备份。旧容器至少观察 72 小时再删除，任何操作都
不得给 `docker rm` 添加 `-v`。验收以 `/ready`、`pg_stat_ssl`、Redis `port=0`、错误 CA
失败和宿主端口仍只绑定 loopback 为准。

固定的重建定义见 `compose.yaml`，它只引用外部 named volume，不负责创建或删除数据卷。
生产机的原始容器环境保存在 `/etc/vpsaggregation/secrets/postgres.env` 与 `redis.env`，必须
是 `root:root 0600`。不要运行会回显完整 Compose 环境的命令，也不要把两个文件提交到仓库。
