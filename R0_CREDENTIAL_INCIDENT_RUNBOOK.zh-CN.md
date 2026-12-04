# R0 凭据暴露处置与离线重加密

本 runbook 适用于控制面诊断、工单或验收材料中出现生产凭据的情况。它假定凭据可能已被复制，但不把“可能暴露”当作已经入侵。所有轮换动作都必须由凭据所有者通过可信通道执行并留下审计记录。

## 先隔离和保留证据

1. 限制暴露输出、工单和附件的访问，保留必要审计元信息；不要把原始密钥再次复制到聊天、日志或新的验收附件。
2. 暂停使用暴露的诊断导出和旧密钥文件。确认备份、监控和 CI 工件没有继续保存相同内容。
3. 记录 `release_id`、制品摘要、配置版本、暴露时间范围和受影响凭据类别。不要记录密钥值、连接字符串或完整授权头。

## 必须由外部所有者完成的轮换

代码和离线工具不能替代这些动作：

- API、节点、Agent、服务账户和数据库凭据：重新签发，验证新凭据，再撤销旧凭据；节点凭据需要逐节点更新本地配置。
- JWT、Refresh、会话和票据签名材料：启用新 `kid`，撤销暴露的旧 ID，清理受影响会话和票据。旧签名不能因兼容窗口继续获得授权。
- NAS/S3、DNS、Headscale、OIDC 和上游 API 凭据：在各自提供方撤销旧值，并验证最小权限和来源限制。
- 数据加密主密钥：保留旧版本用于受控解密和备份恢复；先写入新版本并完成迁移，再按恢复政策隔离旧版本。

重新加密数据库中的旧密文不会让已经被复制的旧明文失效。特别是 TOTP 种子必须按泄露处理：为每个管理员撤销现有 MFA，通知管理员通过受信页面重新绑定新的 TOTP 或安全密钥，并验证旧代码不再登录。不能只把同一个种子换一个 Fernet 外壳。

## 离线导出重加密

`control-plane/scripts/reencrypt_credential_export.py` 只读取显式指定的 0600 普通文件，不读取 `/proc`、环境中的数据库 URL、数据库或生产服务。输入导出格式必须是：

```json
{"format":"vpsaggregation.credential-export.v1","records":[...]}
```

每条记录包含 `kind`（`mfa`、`storage` 或 `dns`）、稳定的 `account_id`/`credential_id`，以及对应密文字段。源和目标 key 文件也必须为 0600，并由当前用户拥有。默认是检查模式：

```bash
python control-plane/scripts/reencrypt_credential_export.py \
  --input /secure/export.json \
  --source-key-file /secure/source.env \
  --target-key-file /secure/target.env
```

检查通过后，使用新路径原子写出 0600 制品：

```bash
python control-plane/scripts/reencrypt_credential_export.py \
  --input /secure/export.json \
  --source-key-file /secure/source.env \
  --target-key-file /secure/target.env \
  --output /secure/reencrypted.json \
  --apply
```

工具只输出记录数量和“values hidden”，不输出密文、明文、key ID 对应的密钥值或数据库 URL。它拒绝符号链接、组/其他用户可读文件、重复记录、覆盖输入文件和覆盖已有输出。输出完成后由受控导入流程写入目标系统；不要把导出文件直接挂载给 API 进程。

## 验收和回滚边界

对每种凭据分别验证：新值可用、旧值被提供方拒绝、权限没有扩大、审计事件完整。对加密密文验证所有记录可用新 key 解密，历史备份仍可由受控旧 key 恢复。MFA 重新绑定完成前，相关账户保持受限状态。

若离线检查失败，不写输出。若导入后发现外部实态未知，先暂停破坏性重试并对账；不要自动恢复泄露值。回滚只能恢复未泄露的已验证 key 版本，不能重新启用任何暴露凭据。
