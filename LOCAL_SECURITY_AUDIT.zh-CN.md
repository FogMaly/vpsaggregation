# 本机漏洞与工程缺陷检查

适用范围：当前控制机、仓库代码、Python 实际安装依赖、前端 lockfile，以及明确指定的本机容器。提供手动、可重复执行的命令；不创建定时任务，不接入外部 VPS，不运行攻击生产服务的 PoC，不自动升级依赖。

## 执行检查

在 `/opt/vpsaggregation` 执行：

```bash
# 轻量检查：本机 API、匿名鉴权、后台任务和磁盘；无需扫描工具。
python3 scripts/local_audit.py --mode health

# 默认检查：健康 + Python/npm 公告 + Bandit/Ruff/ShellCheck。
python3 scripts/local_audit.py --mode all

# 可选扩展：本机指定镜像与系统包清单。
python3 scripts/local_audit.py --mode all \
  --container headscale-headscale-1 \
  --container vpsaggregation-postgres \
  --container vpsaggregation-redis \
  --container nginx \
  --host-packages

# 两项工程问题的隔离复现，真实临时文件、模拟 HTTP，无生产写入。
control-plane/.venv/bin/python scripts/local_fault_probes.py \
  --output .run/local-audit/engineering-probes.json
```

`--base-url` 默认 `http://127.0.0.1:34114`，仅允许回环 IP，拒绝凭据、代理和 HTTP 跳转。`--python` 指定要检查的虚拟环境解释器，只读取包元数据，不导入业务应用。扫描工具在 `.run/security-tools/bin`，可用 `--tools-bin` 覆盖。镜像从本机 Docker 读取，不拉取替换镜像；漏洞数据库更新需要联网。

本轮数据库缓存位于 `/var/tmp/vpsagg-trivy-cache`，重跑镜像/系统包检查时可添加 `--trivy-cache /var/tmp/vpsagg-trivy-cache` 复用。默认缓存位置为 `.run/security-cache`。

每轮生成独立目录，默认在 `.run/local-audit/`，包含 `report.json`、`report.md`、工具原始 JSON 和错误日志。JSON 按相同检查范围比较上一轮，记录新增和不再命中的项目；首次检查或任一轮工具失败时不计算“问题消失”。未做自动删除，长期使用需自行制定报告与缓存保留策略。

退出码：

- `0`：所选检查完成且没有命中；不代表系统不存在其他漏洞。
- `1`：检查完成且有命中；故障复现命令中表示至少一项缺陷仍存在。
- `2`：检查未完成，例如工具缺失、网络失败、无法识别系统包或输出解析失败。不能将其计为安全。

## 工具环境

本轮已在独立环境安装工具，没有改变生产虚拟环境。重建 Python 扫描工具：

```bash
python3 -m venv .run/security-tools
.run/security-tools/bin/python -m pip install -r scripts/audit-requirements.txt
```

Trivy 独立二进制使用官方 [v0.76.1 发布](https://github.com/aquasecurity/trivy/releases/tag/v0.76.1) 的 Linux-64bit 归档，校对同一发布的 checksums 文件后安装至 `.run/security-tools/bin/trivy`。本轮归档 SHA-256 为 `c7cbe3137fb8a48a17574bede3dd6beb16742d1e9772929940fc90082c39d9c0`。官方发布校验和校验不等于独立签名验证。

工具包括 pip-audit 2.10.1、Bandit 1.9.4、Ruff 0.17.2、ShellCheck 0.11.0、Trivy 0.76.1 和 npm audit。pip-audit/npm 会向公告服务查询包名和版本；代码静态检查在本机运行。版本清单、镜像元数据和源代码片段可能出现在原始报告中，输出默认采用私有目录及文件权限。

Ruff 入口聚焦未定义变量、部分 bugbear 和异步阻塞规则，忽略了大量 FastAPI `Depends/Query` 默认参数等低信号告警。它不是完整类型检查器。Bandit 命中还需人工核对数据来源、验证逻辑和运行条件。

## 2026-10-25 结果与优先级

### 已复现的应用问题

1. **WebDAV XML 防护可被 UTF-16 绕过。** `control-plane/app/services/storage_connector_probe.py:579` 将原始字节转大写后搜索 `<!DOCTYPE`/`<!ENTITY`，随后调用 ElementTree。小型内部实体样本在 UTF-8 下被拒绝，在 UTF-16 下成功展开，容量结果为 123。建议使用明确禁止 DTD/实体的解析器，覆盖不同编码和合法普通响应的回归测试。这是对现有拒绝策略的绕过；没有复现外部实体读取、RCE 或资源耗尽，不能宣称具备这些能力。
2. **异步上传同步计算整文件哈希。** `control-plane/app/services/storage_connector_data.py:249` 在 `async put()` 内同步访问文件并调用 `_hash_file`，发送流内也同步读取文件。本轮 32 MiB 真实临时文件在事件循环线程计算哈希约 0.122 秒，模拟上传哈希一致。建议将文件访问/计算移出事件循环，并验证并发请求的调度延迟。当前仓库调用主要在存储验收执行器，尚未证明它导致线上 API 延迟事故。

复现命令为上面的 `local_fault_probes.py`；本轮两项 `defect_observed=true`，不是扫描推测。

### 依赖公告命中

| 对象 | 实际版本 / 扫描结果 | 处理建议与适用边界 |
| --- | --- | --- |
| certifi | 2026.6.17；[GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2) | 公告涉及已泄露中间 CA 密钥对应的信任根；建议优先评估升级至 2026.10.19+。不是已有流量被截获的证据。 |
| PyJWT | 2.13.0；15 项去重公告 | 多数修复在 2.14.0，另有 2.15.0 和无已发布修复版本的条目。项目固定算法、OIDC 使用禁止跳转的 httpx、每次新建 options；混用 HMAC/非对称算法、PyJWKClient 跳转等公告条件不应直接套用。仍需升级和认证回归。 |
| cryptography | 46.0.7；4 项去重公告 | 含 CVE-2026-69247/69248/69249 及 wheel 内 OpenSSL 公告。修复涉及 48.0.1、49.0.0、50.0.0；当前 requirements 限制 `<47`，不能仅靠例行安装取得这些修复，需要调整约束并做兼容性验证。未发现应用直接调用相关 PKCS7 解密/证书链 verifier，不能将所有条目判为可达。 |
| pip / setuptools | 22.0.2 / 59.6.0 | 旧安装工具命中多项公告，包括 [CVE-2025-47273](https://github.com/advisories/GHSA-5rjg-fvgr-3xxf) 和 [CVE-2024-6345](https://github.com/advisories/GHSA-cx63-2mw6-8hw5)。优先在重建部署环境时更新；主要影响安装/构建路径，不等于 API 有远程执行漏洞。 |
| pytest | 8.4.2；CVE-2025-71176 | 公告修复版本 9.0.3；属于测试环境风险，当前 dev 约束 `<9`，升级需校验测试插件兼容。 |
| 前端 lockfile | 11 个受影响包，npm 分类 8 high / 3 moderate；28 条直接公告 | 包含 axios、Vue 服务端渲染、Vite 与构建依赖。不能把继承风险的包数当成独立漏洞数。建议更新 lockfile，完成构建、登录/审批/分发浏览器回归，再发布。 |

Python 按包和公告去重共 **6 个包、33 项**，包含生产运行库和安装/测试工具，不是 33 个生产可利用漏洞。

可追踪的具体公告示例：

- [CVE-2026-112946 / Vite](https://github.com/advisories/GHSA-rq7h-c2jc-7f22)：当前 8.1.4 命中版本范围，但公告要求暴露开发服务器及特定导入路径；本机运行 `vite preview`，未复现该开发服务器攻击条件。
- [CVE-2026-101907 / Axios](https://github.com/advisories/GHSA-r4gj-5m52-g5wh)：fetch adapter 的重定向限制问题。前端浏览器调用不能直接等同于后端 SSRF，需要核对 adapter 和信任边界。
- [CVE-2026-103001 / PyJWT](https://github.com/advisories/GHSA-gvp8-978c-rx2q)：复用 options 字典且先关闭签名验证的场景；本项目所审查调用使用新字典，未确认相同前提。
- [CVE-2026-69247 / cryptography](https://github.com/advisories/GHSA-g6cj-pr64-35w5)：需要解密攻击者提供的 PKCS7 数据并暴露不同结果；包命中不证明应用存在此接口。

### 镜像和宿主机

| 本机镜像 | 原始命中行数 | 工具严重度 | 解读 |
| --- | --- | --- | --- |
| Headscale | 89 | 23 high，其余 medium/low/unknown | 包含基础系统及二进制内 Go 依赖；应评估更新镜像/重编译和控制面回归。 |
| PostgreSQL | 92 | 1 critical、34 high，其余较低 | critical 是 `usr/local/bin/gosu` 内 Go stdlib 的 CVE-2025-68121；不能据此宣称 PostgreSQL SQL 服务存在该 TLS 漏洞。镜像中 gosu 的旧 Go 依赖仍应随镜像更新处理。 |
| Nginx | 11 | 3 high，其余 medium/unknown | 属于镜像内组件命中，需要按组件核对修复。 |
| Redis | 0 | 无命中 | 本轮数据库和扫描范围内未命中，不是无漏洞保证。 |

Ubuntu 包清单扫描产生 27,287 条包/CVE 行、4,620 个不同 CVE，主要被多个内核版本、头文件和模块包重复放大。非内核为 998 行、297 个不同 CVE；其中高危为同一条 CVE-2025-3887 在两个 GStreamer 包上的命中。当前 `linux-modules-5.15.0-198-generic` 也有大量厂商标记 affected、尚无修复版本的条目，需要结合内核配置、实际功能和 Ubuntu 公告逐项筛选，不能按这个总数称本机存在数千个可利用漏洞。

例如工具列出的 ceph/ksmbd 问题，本机对应功能编译为模块，但检查时未加载 ceph、libceph、ksmbd；这只降低当前功能暴露判断，不是对本地加载能力或所有内核路径的安全证明。OpenSSH/OpenSSL 包在本轮系统包扫描中未命中。第三方 apt 软件、独立二进制、挂载入容器的文件和所有系统运行状态不在这份包清单扫描的完整保证范围内。

## 工具复核与限制

- Bandit 初轮 50 项：0 high / 6 medium / 44 low；有意义的新发现是上述 XML 路径。加入检查脚本后低危提示会变化，不将其视为业务新增漏洞。
- Ruff 初轮 862 条中 779 条为 B008，主要是 FastAPI 参数声明。筛选后两个业务告警：异步文件操作已复现；循环闭包 `checks` 在当前迭代中立即调用，未发现延迟闭包的实际错误。
- ShellCheck 仅提示 `scripts/vpsagg` 的 `API_HOST` 未使用，属维护问题。
- 检查入口测试 8 项通过，覆盖本机地址约束、禁止跳转、漏洞去重、扫描失败不能算消失、缺失工具和错误输出等行为。
- 初版命令抓取 Bandit stdout 时遇到进度条混入 JSON，正确报告 error，现已改用 quiet 模式；健康检查也改用规范的 `/api/nodes/`，避免将正常 307 补斜杠跳转误算成鉴权问题。
- 宿主机包扫描首轮仅复制 os-release 时，Trivy 未识别 OS，未将空结果计为通过；补齐发行版标识后才取得上述有效结果，检查入口已覆盖该失败条件。
- 上一轮已复现的任务阻塞、无失败回执、缓存、旧策略重放等问题仍见 [本机缺口报告](LOCAL_GAPS_20261025.zh-CN.md)。静态工具未报告这些逻辑缺陷，不代表它们已经修复。

证据位于 `/var/tmp/vpsagg-security-20261025/`：依赖与镜像 JSON、28 条 OSV 公告详情、工具版本、隔离复现、运行记录。最终整合命令报告位于其 `final/` 子目录；本轮未修复上述业务问题或升级生产依赖。
