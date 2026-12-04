"""Bounded diagnostic descriptions. Never return arbitrary installer logs."""
import math


MESSAGES = {
    "cn_egress_forbidden": ("中国境内节点禁止数据出口", "从已就绪的海外数据节点中选择发送端。"),
    "node_egress_forbidden": ("该节点禁止数据出口", "选择允许数据出口的节点。"),
    "storage_egress_forbidden": ("NAS 存储终端仅接收", "将此节点指定为接收端。"),
    "node_missing": ("节点未登记", "在节点清单中创建节点或使用 Enrollment Key 注册。"),
    "node_unusable": ("节点已离线、停用或暂停调度", "检查 Agent 心跳和节点启用状态。"),
    "credential_unavailable": ("节点身份凭证缺失或已撤销", "在节点详情中重置 X-Node-Token 后重新配置 Agent。"),
    "heartbeat_stale": ("未收到近期心跳", "检查本机 Agent、控制地址和网络后重新上报。"),
    "network_identity_unbound": ("私网身份尚未绑定或已失效", "检查 Headscale 私网连接状态。"),
    "disk_capacity_unknown": ("磁盘容量未上报或无效", "更新 Agent 并检查磁盘指标上报。"),
    "disk_capacity_insufficient": ("磁盘使用率过高或可用空间不足", "使用率需低于 85%，且为该文件保留至少两倍空间。"),
    "publication_capability_unavailable": ("接收后发布能力未就绪", "安装支持动态分发的完整收发服务，检查发布缓存。"),
    "publication_unconfirmed": ("尚无法确认接收后发布能力", "先恢复发送服务上报，再重新检查。"),
    "content_access_denied": ("没有当前文件的访问授权", "由所有者在文件权限中对该节点进行精确授权，然后重新检查。"),
    "content_not_checked": ("尚未检查具体文件授权", "选择源文件并执行任务预检查。"),
    "manifest_missing": ("未找到源文件清单", "将文件放入已接入发送端的受管导出目录，等待清单上报。"),
    "file_size_unsupported": ("文件大小超出当前范围", "本轮请选择 1 字节至 32 MiB 的文件。"),
    "source_inventory_unavailable": ("源节点没有可用的当前文件副本", "检查源节点的文件清单、发送服务与库存校验。"),
    "same_source_destination": ("源节点和目标节点相同", "选择独立的目标 NAS。"),
    "no_eligible_candidates": ("没有合格的主发候选", "按下方节点检查结果补齐能力或调整候选池。"),
    "excluded": ("本次已排除", "需要参与时，从排除列表中移除该节点。"),
    "outside_pool": ("不在本次启用的候选池内", "检查资源池启用状态、成员与分配比例。"),
    "participant": ("本次作为源端或目标端", "主发需选择独立的第三台节点。"),
    "scope_too_large": ("节点数量超过检查上限", "当前最多检查 1000 条节点记录。"),
}

for role, label in (("provider", "发送"), ("consumer", "接收")):
    for suffix, message, action in (
        ("network_identity_unbound", "私网身份尚未绑定或已失效", "先完成私网接入或修复安装失败。"),
        ("status_missing", f"没有{label}服务上报", "安装完整收发服务并等待新上报。"),
        ("status_stale", f"{label}服务上报已过期", "检查本机收发进程与控制面连接，恢复后重新检查。"),
        ("not_reported_up", f"{label}进程未报告运行正常", "检查本机收发服务的启动结果。"),
        ("status_unhealthy", f"{label}服务未就绪", "检查服务是否启用以及本机启动日志。"),
        ("status_unverified", f"{label}能力尚未验证", "等待当前进程完成认证上报和能力验证。"),
        ("storage_authority_missing", "缺少发送资源池授权", "在资源池中检查发送节点的成员资格。"),
    ):
        MESSAGES[f"{role}_{suffix}"] = (message, action)


def check(key, code=None, *, state=None):
    message, action = MESSAGES.get(code, ("检查未通过", "查看对应服务状态后重新检查。")) if code else ("已通过", "")
    return {
        "key": key, "state": state or ("blocked" if code else "passed"),
        "code": code, "message": message, "next_step": action,
    }


def disk_code(node, size_bytes):
    used, total = node.disk_used_pct, node.disk_total_gb
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (used, total)):
        return "disk_capacity_unknown"
    if total <= 0 or not 0 <= used <= 100:
        return "disk_capacity_unknown"
    if used >= 85 or total * 1024**3 * (1 - used / 100) < 2 * size_bytes:
        return "disk_capacity_insufficient"
    return None


INSTALL_STAGES = {
    "capability check": ("系统前置条件检查失败", "检查系统支持、TUN 和所需工具。"),
    "existing installation ownership": ("旧安装归属无法确认", "核对本机安装标记和服务文件；保留现有身份，先诊断再恢复。"),
    "existing service integrity": ("旧服务完整性检查失败", "核对受管服务文件是否被修改。"),
    "conflicting host resources": ("隔离网络与已有资源冲突", "检查受管端口、接口和命名空间占用。"),
    "port reservation startup": ("端口预留服务启动失败", "检查受管端口占用和对应 socket 服务。"),
    "namespace startup": ("隔离网络启动失败", "检查网络命名空间服务日志。"),
    "namespace validation": ("隔离网络校验失败", "检查受管接口与路由是否正确创建。"),
    "namespace DNS and HTTPS": ("隔离网络内 DNS 或 HTTPS 不通", "在隔离网络内检查解析、证书和出站连接。"),
    "tailscaled startup": ("私网进程启动失败", "检查受管 tailscaled 服务日志。"),
    "daemon validation": ("私网进程校验失败", "核对进程、socket 与服务归属。"),
    "retained state contains data": ("旧状态文件包含数据", "保留旧身份，核对状态归属后再恢复。"),
    "retained daemon still running": ("旧私网进程仍在运行", "核对进程归属与使用情况后处理。"),
    "abandoned state is not empty or process remains": ("旧安装恢复阶段失败，位置尚不明确", "旧版本回执也可能对应目录清理失败；使用新版回执进一步定位。"),
    "abandoned services still active": ("旧受管服务仍在运行", "核对服务归属与现有连接后再恢复。"),
    "abandoned services still enabled": ("旧受管服务仍配置为自动启动", "核对旧服务用途，完成受管停用后再恢复。"),
    "abandoned socket remains": ("旧私网 socket 仍存在", "先检查对应进程和服务状态，不要直接删除 socket。"),
    "abandoned state metadata": ("旧私网状态文件属性不符合恢复条件", "检查文件类型、归属与权限，保留其中的身份数据。"),
    "abandoned owned paths cleanup": ("旧受管目录清理失败", "检查目录归属、额外文件和权限，不要直接删除私网身份。"),
    "abandoned service files cleanup": ("旧受管服务文件清理失败", "检查服务文件权限与只读挂载。"),
    "abandoned daemon reload": ("服务配置重新加载失败", "检查 systemd 状态和 daemon-reload 日志。"),
    "abandoned service removal verification": ("旧服务移除后校验失败", "检查是否存在其他同名服务定义。"),
}

INSTALL_MESSAGES = {
    "Linux isolated Overlay capability preflight failed": ("系统前置检查失败", "检查系统支持、TUN、所需工具及服务管理器。"),
    "Linux isolated Overlay setup failed": ("隔离网络安装失败", "使用新版配置命令取得更具体的失败阶段。"),
    "Linux isolated Overlay egress verification failed": ("隔离网络出站校验失败", "检查命名空间内 DNS、HTTPS 与出站路由。"),
    "Device enrollment was not approved before the wait deadline": ("等待接入审批超时", "在设备接入页检查票据是否过期、是否已审批。"),
    "Approved device bootstrap failed": ("已审批设备的引导配置失败", "检查票据状态和控制面连接，使用同一设备的恢复入口。"),
    "Private-network identity binding failed": ("私网身份绑定失败", "检查私网登录状态与服务端绑定结果。"),
    "Private-network identity settlement failed": ("私网身份确认失败", "检查控制面身份同步与私网服务状态。"),
    "Data-plane bundle validation or service startup failed": ("收发程序校验或启动失败", "检查程序包校验、运行环境和本机服务日志。"),
}


def installation_diagnostic(node):
    status = node.last_install_status
    if not status:
        return {"state": "unknown", "code": "install_result_missing", "message": "尚无安装回执", "next_step": "运行对应设备的配置命令后检查回执。"}
    if status == "success":
        return {"state": "passed", "code": "install_reported_success", "message": "安装器已报告成功", "next_step": "继续检查当前身份与收发服务，安装成功不代表文件传输已验收。"}
    # Exact fixed strings only: arbitrary node-supplied logs never reach this API.
    stage = str(node.last_install_message or "")
    prefix = "Linux isolated Overlay setup failed: "
    details = INSTALL_STAGES.get(stage[len(prefix):]) if stage.startswith(prefix) else INSTALL_MESSAGES.get(stage)
    message, action = details or ("安装未完成", "在目标设备查看安装日志，核对审批、私网安装和收发服务启动结果。")
    return {"state": "blocked", "code": "install_failed", "message": message, "next_step": action}
