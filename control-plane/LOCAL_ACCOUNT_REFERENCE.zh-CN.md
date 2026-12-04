# 本地管理员账号参考实现

本文记录 VPSAggregation 本地账号体系的真实上游参考、已经采用的设计和仍需补齐的边界。密码、TOTP 和恢复码参考固定版本 Gitea `v1.27.0`（commit `b969123b7fac51c88daab5cb64e5b2f4abd53288`）；浏览器会话生命周期另外核对 New API commit `1721144221ec5c94dd87891a7ae1bee228e7bb63`（2026-07-21），避免只写项目名却无法复核实现。

## 为什么参考 Gitea

Gitea 同时支持本地密码账号、TOTP、恢复凭据、持久会话和外部登录源，演进路径与 VPSAggregation 的“先用本地管理员，后接 OIDC/SCIM”一致。我们参考它的边界拆分，不复制它的业务模型，也不把代码直接 vendoring 到控制面。

可复核的固定源码：

- 账号与本地/外部登录类型：[models/user/user.go](https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/user/user.go)
- 可配置密码哈希与 scrypt 参数：[modules/auth/password/hash/scrypt.go](https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/modules/auth/password/hash/scrypt.go)
- TOTP secret、scratch token 和动态码防重放：[models/auth/twofactor.go](https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/auth/twofactor.go)
- 数据库会话的读取、轮换与销毁：[models/auth/session.go](https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/auth/session.go)
- 外部 LDAP/OAuth2 等登录源：[models/auth/source.go](https://github.com/go-gitea/gitea/blob/b969123b7fac51c88daab5cb64e5b2f4abd53288/models/auth/source.go)

New API 会话部分的固定源码：

- 15 分钟 Access 与 30 天 Session：[service/auth_token.go](https://github.com/QuantumNous/new-api/blob/1721144221ec5c94dd87891a7ae1bee228e7bb63/service/auth_token.go)
- Refresh HMAC、确定性后继和轮换：[service/auth_session.go](https://github.com/QuantumNous/new-api/blob/1721144221ec5c94dd87891a7ae1bee228e7bb63/service/auth_session.go)
- 数据库 Session、30 秒竞态窗口和超窗重放撤销：[model/user_session.go](https://github.com/QuantumNous/new-api/blob/1721144221ec5c94dd87891a7ae1bee228e7bb63/model/user_session.go)
- 前端单飞刷新、Web Locks 和临时故障不误退出：[web/src/lib/auth-session.ts](https://github.com/QuantumNous/new-api/blob/1721144221ec5c94dd87891a7ae1bee228e7bb63/web/src/lib/auth-session.ts)

New API 使用 AGPL；这里独立实现相同行为契约，不复制其源码。

## 采用与增强

| Gitea 的可复核做法 | VPSAggregation 当前实现 | 有意的差异 |
| --- | --- | --- |
| 用户记录区分本地与外部登录源 | `admin_accounts` 保存本地密码，并预留唯一 `external_subject` | 当前只允许管理员引导创建，不开放自助注册 |
| 密码使用带独立 salt 的慢哈希，并在记录中保留算法信息 | 密码使用独立 16-byte salt 的 scrypt，记录算法和参数；比较使用常量时间路径，未知用户也执行 dummy hash | 下一步增加参数版本升级和登录后透明 rehash，不在迁移中接触明文密码 |
| TOTP secret 加密保存，使用后的 passcode 不可再次兑换 | TOTP secret 使用版本化、域分离密钥加密；数据库原子推进 `last_accepted_counter` 防止并发重放 | enrollment 分成“重新验证密码、生成临时 secret、验证首个动态码”三步，确认前不启用 |
| scratch token 只保存哈希并可消费 | 一次生成 10 个 20 字符恢复码，只展示一次；数据库只保存 keyed HMAC，使用后原子标记消费 | 多个独立一次性恢复码比单个 scratch token 更适合离线保管和逐次撤销 |
| 会话存在服务端，可轮换和销毁 | Access JWT 只活 15 分钟；30 天绝对 Session 在 PostgreSQL 中保存状态、版本、Refresh HMAC、前一代 HMAC、IP、UA 和最后活动时间 | 两枚凭据都只放 `__Host-` HttpOnly Cookie；Refresh 每次轮换，上一代只保留 30 秒竞态窗口，超窗重放撤销整条会话 |
| 外部认证源与本地账号并存 | 已实现 OIDC+PKCE/nonce/state、主体映射和 SCIM 模型 | 本地账号是应急和初期入口；企业阶段由 OIDC/SCIM 成为权威源，不删除 break-glass 本地管理员 |

VPSAggregation 额外实现了持久失败计数和锁定窗口、统一非枚举登录错误、进程级源地址限速、RBAC 权限矩阵、mutation 审计链及会话撤销。这些不是用项目名替代安全设计，而是针对控制平面高权限场景增加的约束。

## 当前实机边界

- 目标数据库版本为 Alembic `0045`；本地唯一 Owner 已初始化，TOTP、恢复码、持久锁定、Refresh 轮换和改密撤销均有自动化测试。
- 控制台已有 TOTP/恢复码登录和“账号安全”页面。TOTP secret、密码和恢复码不会写入 `localStorage` 或 `sessionStorage`；离开页面会清除一次性展示状态。
- TOTP 必须由账号持有人登录后亲自绑定。运维人员或 Agent 不得代替用户生成、查看或保管第二因素。
- 浏览器使用 host-only `__Host-`、`Secure`、`HttpOnly`、`SameSite=Strict` 双 Cookie；服务端对只剩 Refresh Cookie 的写请求也校验精确管理 Origin。Bearer、Refresh 都不会进入响应 JSON、Web Storage 或前端状态。
- 控制台按唯一最高权限 Owner 设计，不要求也不暗中创建第二管理员。企业扩展仍可接 OIDC/SCIM、WebAuthn 和 break-glass，但必须由 Owner 明确启用。

## 近期验收

1. 账号持有人绑定 TOTP，离线保存恢复码，再用 TOTP 和一枚恢复码分别完成登录。
2. 修改密码并验证所有旧 Access/Refresh 代际立即失效，当前浏览器收到新代际，审计记录包含 principal 和结果。
3. 删除 Access Cookie 后用 Refresh 恢复；并发刷新收敛到同一后继，30 秒后重放上一代会撤销整条 Session，随机值不会踢掉真实会话。
4. 验证断网、502、429 不跳登录；一个标签页退出后其他标签页同步清理；浏览器和 API 重启后会话仍可恢复。
5. 在“账号安全”查看各设备的 IP、UA、最后活动和绝对到期时间，并逐台撤销或退出其他设备。
