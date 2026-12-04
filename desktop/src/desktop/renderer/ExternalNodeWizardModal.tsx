import { useEffect, useMemo, useState } from "preact/hooks";
import { buildProviderInstallCommand, normalizeControlBase } from "../../shared/provider-command.js";
import {
  buildReverseRelayRosterJson,
  suggestReverseRelayNodeId,
  suggestReverseRelayUser,
} from "../../shared/reverse-relay-config.js";
import type {
  ExternalNodesReadinessSnapshot,
  ReverseProviderStatus,
} from "../../shared/types.js";
import { formatBytes } from "./LedStrip.js";
import { errorText } from "./errorText.js";

interface ExternalNodeWizardModalProps {
  controlUrl: string;
  currentNodeId?: string;
  initialTab?: "guide" | "readiness";
  initialMode?: "direct" | "reverse";
  readiness: ExternalNodesReadinessSnapshot | null;
  loadingReadiness: boolean;
  onRefreshReadiness: () => Promise<void>;
  reverseStatus: ReverseProviderStatus | null;
  loadingReverseStatus: boolean;
  onRefreshReverseStatus: () => Promise<void>;
  onClose: () => void;
  onToast?: (kind: "ok" | "err" | "info", text: string) => void;
}

function reverseRunStateMeta(status: ReverseProviderStatus | null): { label: string; cls: string } {
  if (!status) return { label: "检测中", cls: "" };
  if (!status.supported) return { label: "仅 Windows 内置", cls: "" };
  if (status.runState === "running") return { label: `运行中 (PID ${status.pid ?? "-"})`, cls: "is-ok" };
  if (status.runState === "disabled") return { label: "已暂停", cls: "" };
  if (status.runState === "error") return { label: "连接异常", cls: "is-warn" };
  if (status.runState === "stopped") return { label: "待重连", cls: "is-warn" };
  return { label: "待配置", cls: "" };
}

export function ExternalNodeWizardModal({
  controlUrl,
  currentNodeId,
  initialTab = "guide",
  initialMode = "direct",
  readiness,
  loadingReadiness,
  onRefreshReadiness,
  reverseStatus,
  loadingReverseStatus,
  onRefreshReverseStatus,
  onClose,
  onToast,
}: ExternalNodeWizardModalProps) {
  const [activeTab, setActiveTab] = useState<"guide" | "readiness">(initialTab);
  const [accessMode, setAccessMode] = useState<"direct" | "reverse">(initialMode);

  // Stage 1: Direct Public-IP Linux Provider state
  const [nodeId, setNodeId] = useState("ext-jp-01");
  const [nodeName, setNodeName] = useState("External Node 01");
  const [publicHost, setPublicHost] = useState("");
  const [tlsPort, setTlsPort] = useState(String(readiness?.defaultTlsPort || 18444));
  const [region, setRegion] = useState("JP");
  const [dataRoot, setDataRoot] = useState("/srv/fognas-provider");
  const [authMode, setAuthMode] = useState<"token-stdin" | "enrollment-key-stdin" | "reuse-agent">("token-stdin");
  const [allowUpload, setAllowUpload] = useState(false);

  // Stage 2: OpenSSH Reverse Relay (Windows Built-in) state
  const defaultRevNodeId = reverseStatus?.config?.node_id || suggestReverseRelayNodeId(currentNodeId || "home-win-01");
  const defaultRevOrigin = reverseStatus?.config?.relay_origin || readiness?.reverseRelayOrigin || "https://nas.fogidc.com";
  const defaultRevHost =
    reverseStatus?.config?.ssh_host ||
    defaultRevOrigin.replace(/^https?:\/\//i, "").replace(/\/.*$/, "") ||
    "nas.fogidc.com";

  const [revNodeId, setRevNodeId] = useState(defaultRevNodeId);
  const [revOrigin, setRevOrigin] = useState(defaultRevOrigin);
  const [revSshHost, setRevSshHost] = useState(defaultRevHost);
  const [revSshUser, setRevSshUser] = useState(
    reverseStatus?.config?.ssh_user || suggestReverseRelayUser(defaultRevNodeId),
  );
  const [revUserTouched, setRevUserTouched] = useState(Boolean(reverseStatus?.config?.ssh_user));
  const [revSshPort, setRevSshPort] = useState(String(reverseStatus?.config?.ssh_port || 22));
  const [revRemotePort, setRevRemotePort] = useState(String(reverseStatus?.config?.remote_port || 34201));
  const [revKnownHosts, setRevKnownHosts] = useState("");
  const [revUseDaemonToken, setRevUseDaemonToken] = useState(!reverseStatus?.files.nodeToken);
  const [revNodeToken, setRevNodeToken] = useState("");
  const [revAllowUpload, setRevAllowUpload] = useState(false);
  const [revBusy, setRevBusy] = useState(false);
  const [revFormError, setRevFormError] = useState("");
  const [hydratedFromConfig, setHydratedFromConfig] = useState(Boolean(reverseStatus?.config));

  useEffect(() => {
    if (!hydratedFromConfig && reverseStatus?.config) {
      setRevNodeId(reverseStatus.config.node_id);
      setRevOrigin(reverseStatus.config.relay_origin);
      setRevSshHost(reverseStatus.config.ssh_host);
      setRevSshUser(reverseStatus.config.ssh_user);
      setRevUserTouched(true);
      setRevSshPort(String(reverseStatus.config.ssh_port));
      setRevRemotePort(String(reverseStatus.config.remote_port));
      setRevUseDaemonToken(!reverseStatus.files.nodeToken);
      setHydratedFromConfig(true);
    }
  }, [hydratedFromConfig, reverseStatus]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const effectiveControlBase = useMemo(
    () => normalizeControlBase(controlUrl || "https://v.fogidc.com"),
    [controlUrl],
  );

  const installCmd = useMemo(
    () =>
      buildProviderInstallCommand({
        controlUrl: effectiveControlBase,
        nodeId: nodeId.trim() || "ext-node-01",
        nodeName: nodeName.trim() || undefined,
        publicHost: publicHost.trim() || "<YOUR_PUBLIC_IP>",
        tlsPort: Number(tlsPort) || 18444,
        region: region.trim() || undefined,
        dataRoot: dataRoot.trim() || "/srv/fognas-provider",
        authMode,
        allowUpload,
      }),
    [effectiveControlBase, nodeId, nodeName, publicHost, tlsPort, region, dataRoot, authMode, allowUpload],
  );

  const rosterJson = useMemo(
    () =>
      buildReverseRelayRosterJson({
        relayOrigin: revOrigin.trim() || "https://nas.fogidc.com",
        nodeId: revNodeId.trim() || "home-win-01",
        sshUser: revSshUser.trim() || "fog-r-win01",
        remotePort: Number(revRemotePort) || 34201,
        publicKey: reverseStatus?.publicKey || "",
        allowUpload: revAllowUpload,
      }),
    [revOrigin, revNodeId, revSshUser, revRemotePort, reverseStatus?.publicKey, revAllowUpload],
  );

  const copyText = (text: string, okMsg: string) => {
    try {
      window.fognasDesktop.writeClipboard(text);
      onToast?.("ok", okMsg);
    } catch {
      onToast?.("err", "复制失败，请手动选中复制");
    }
  };

  const handleGenerateKeypair = async (force = false) => {
    if (!window.fognasDesktop?.generateReverseProviderKeypair) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.generateReverseProviderKeypair(force);
      await onRefreshReverseStatus();
      onToast?.("ok", force ? "已重新生成本机 Ed25519 密钥对" : "已生成本机 Ed25519 密钥对（私钥已收紧至当前用户 ACL）");
    } catch (err) {
      const msg = errorText(err) || "密钥生成失败";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };

  const handleSaveReverseConfig = async (startImmediately: boolean) => {
    if (!window.fognasDesktop?.configureReverseProvider) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.configureReverseProvider({
        controlUrl: effectiveControlBase,
        nodeId: revNodeId.trim(),
        relayOrigin: revOrigin.trim(),
        sshHost: revSshHost.trim(),
        sshUser: revSshUser.trim(),
        sshPort: Number(revSshPort),
        remotePort: Number(revRemotePort),
        knownHosts: revKnownHosts.trim() ? revKnownHosts : undefined,
        nodeToken: revUseDaemonToken ? undefined : revNodeToken.trim() || undefined,
        useDaemonToken: revUseDaemonToken,
        enabled: startImmediately,
      });
      setRevNodeToken("");
      await onRefreshReverseStatus();
      onToast?.(
        "ok",
        startImmediately
          ? "反向中继配置已保存并尝试启动隧道"
          : "反向中继配置已保存（暂未启动，待管理员配置服务端后开启）",
      );
    } catch (err) {
      const msg = errorText(err) || "保存配置失败";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };

  const handleToggleReverse = async (enabled: boolean) => {
    if (!window.fognasDesktop?.setReverseProviderEnabled) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.setReverseProviderEnabled(enabled);
      await onRefreshReverseStatus();
      onToast?.("info", enabled ? "已启动本机 OpenSSH 反向中继" : "已暂停本机反向中继（保留配置与密钥）");
    } catch (err) {
      const msg = errorText(err) || "操作失败";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };

  const runMeta = reverseRunStateMeta(reverseStatus);

  return (
    <div
      class="modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div class="home-modal ext-wiz-modal" role="dialog" aria-modal="true" aria-label="外部传输节点接入向导">
        <div class="ext-wiz-head">
          <div>
            <h3>接入外部传输节点</h3>
            <div class="cell-sub" style={{ marginTop: "2px" }}>
              支持公网 VPS 直连（阶段 1）与无公网 IP 主机 OpenSSH 反向中继（阶段 2），全程零 Tailscale。
            </div>
          </div>
          <button type="button" class="dv-pill-outline" onClick={onClose}>
            关闭
          </button>
        </div>

        <div class="ext-wiz-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "guide"}
            class={`ext-wiz-tab ${activeTab === "guide" ? "is-active" : ""}`}
            onClick={() => setActiveTab("guide")}
          >
            接入配置（阶段 1 / 2）
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "readiness"}
            class={`ext-wiz-tab ${activeTab === "readiness" ? "is-active" : ""}`}
            onClick={() => {
              setActiveTab("readiness");
              void onRefreshReadiness();
            }}
          >
            节点就绪诊断
            {readiness?.supported && (
              <span class="ext-wiz-tab-count">
                {readiness.summary.readyProviders}/{readiness.summary.totalProviders}
              </span>
            )}
          </button>
        </div>

        {activeTab === "guide" && (
          <div class="ext-wiz-body">
            {/* Access mode selector — BOTH Stage 1 & Stage 2 unlocked */}
            <div class="ext-wiz-mode-grid">
              <button
                type="button"
                class={`ext-wiz-mode-card ext-wiz-mode-btn ${accessMode === "direct" ? "is-selected" : ""}`}
                onClick={() => setAccessMode("direct")}
              >
                <div class="ext-wiz-mode-top">
                  <strong>公网 IP / 端口转发直连</strong>
                  <span class="ext-wiz-pill is-ok">阶段 1 · Linux</span>
                </div>
                <p>
                  适用于新 VPS 或路由器可映射端口的自有主机。复用私有 CA + <code>18444</code> TLS +{" "}
                  <code>direct_https</code>，非 root 双服务运行。
                </p>
              </button>
              <button
                type="button"
                class={`ext-wiz-mode-card ext-wiz-mode-btn ${accessMode === "reverse" ? "is-selected" : ""}`}
                onClick={() => {
                  setAccessMode("reverse");
                  void onRefreshReverseStatus();
                }}
              >
                <div class="ext-wiz-mode-top">
                  <strong>无公网 IP · OpenSSH 反向中继</strong>
                  <span class={`ext-wiz-pill ${reverseStatus?.runState === "running" ? "is-ok" : "is-relay"}`}>
                    阶段 2 · {runMeta.label}
                  </span>
                </div>
                <p>
                  适用于家用 Windows / NAT 设备。主动经 OpenSSH 反向隧道连入雷池中转，仅共享{" "}
                  <code>provider-share</code> 目录，无需公网 IP。
                </p>
              </button>
            </div>

            {accessMode === "direct" && (
              <>
                <div class="ext-wiz-form-card">
                  <div class="ext-wiz-section-title">1. 配置公网外部传输节点参数</div>
                  <div class="ext-wiz-form-grid">
                    <label class="ext-wiz-field">
                      <span>节点标识（node_id）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={nodeId}
                        onInput={(e) => setNodeId((e.target as HTMLInputElement).value)}
                        placeholder="例如 ext-jp-01"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>显示名称</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={nodeName}
                        onInput={(e) => setNodeName((e.target as HTMLInputElement).value)}
                        placeholder="例如 Tokyo Node 01"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>公网 IP 或域名（必填）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={publicHost}
                        onInput={(e) => setPublicHost((e.target as HTMLInputElement).value)}
                        placeholder="例如 203.0.113.20 或 node1.example.com"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>HTTPS 端口</span>
                      <input
                        type="number"
                        min={1}
                        max={65535}
                        class="ui-input"
                        value={tlsPort}
                        onInput={(e) => setTlsPort((e.target as HTMLInputElement).value)}
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>区域代码</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={region}
                        onInput={(e) => setRegion((e.target as HTMLInputElement).value)}
                        placeholder="JP / US / HK / SG / CN"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>数据暂存目录</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={dataRoot}
                        onInput={(e) => setDataRoot((e.target as HTMLInputElement).value)}
                        placeholder="/srv/fognas-provider"
                      />
                    </label>
                  </div>

                  <div class="ext-wiz-auth-row">
                    <span class="ext-wiz-inline-label">凭据注入方式：</span>
                    <label class="ext-wiz-radio">
                      <input
                        type="radio"
                        name="ext-auth-mode"
                        checked={authMode === "token-stdin"}
                        onChange={() => setAuthMode("token-stdin")}
                      />
                      <span>已有节点令牌（终端交互输入）</span>
                    </label>
                    <label class="ext-wiz-radio">
                      <input
                        type="radio"
                        name="ext-auth-mode"
                        checked={authMode === "enrollment-key-stdin"}
                        onChange={() => setAuthMode("enrollment-key-stdin")}
                      />
                      <span>全新机器注册（注册密钥交互输入）</span>
                    </label>
                    <label class="ext-wiz-radio">
                      <input
                        type="radio"
                        name="ext-auth-mode"
                        checked={authMode === "reuse-agent"}
                        onChange={() => setAuthMode("reuse-agent")}
                      />
                      <span>复用本机已装 Agent 凭据</span>
                    </label>
                  </div>

                  <label class="ext-wiz-checkbox">
                    <input
                      type="checkbox"
                      checked={allowUpload}
                      onChange={(e) => setAllowUpload((e.target as HTMLInputElement).checked)}
                    />
                    <span>
                      允许国内 / 自建家用节点参与三节点并行直传（安装完成后由管理员添加 <code>upload_provider</code>，国内节点另需 <code>allow_cn_egress</code>）
                    </span>
                  </label>
                </div>

                <div class="ext-wiz-cmd-card">
                  <div class="ext-wiz-cmd-head">
                    <div class="ext-wiz-section-title" style={{ marginBottom: 0 }}>
                      2. 在目标 Linux 机器上执行一键部署命令
                    </div>
                    <button
                      type="button"
                      class="dv-btn-blue"
                      onClick={() => copyText(installCmd, "安装命令已复制到剪贴板")}
                    >
                      复制命令
                    </button>
                  </div>
                  <pre class="ext-wiz-cmd-pre">
                    <code>{installCmd}</code>
                  </pre>
                  <div class="ext-wiz-steps-list">
                    <div class="ext-wiz-step">
                      <span class="ext-wiz-step-num">1</span>
                      <div>
                        <strong>先注册节点并加入 storage 资源池</strong>：
                        {readiness?.supported && readiness.storagePools.length > 0 ? (
                          <>
                            在控制面确认 <code>{nodeId.trim() || "ext-node-01"}</code> 的公网 IP 已登记并加入存储池（当前池：
                            {readiness.storagePools.map((p) => (
                              <code key={p.poolId} style={{ marginLeft: "6px" }}>
                                {p.poolId}（{p.memberCount} 台）
                              </code>
                            ))}
                            ）。
                          </>
                        ) : (
                          <>在控制面登记节点公网 IP 并加入启用中的 storage 资源池，再执行下方一键部署命令。</>
                        )}
                      </div>
                    </div>
                    <div class="ext-wiz-step">
                      <span class="ext-wiz-step-num">2</span>
                      <div>
                        <strong>自动签发私有 CA 证书并零 root 运行</strong>：脚本在本机生成 ECDSA P-256 私钥与 CSR，自动向{" "}
                        <code>/api/nodes/self/provider-certificate</code> 申请私有 CA 签发（若 CA 私钥离线保存，可用{" "}
                        <code>issue_provider_cert.py</code> 离线签发并通过 <code>--cert/--key</code> 传入），随后以隔离低权限账号{" "}
                        <code>fognas-provider</code> 与 <code>fognas-tls</code> 启动双服务并放行 TCP <code>{tlsPort || "18444"}</code>。
                      </div>
                    </div>
                    <div class="ext-wiz-step">
                      <span class="ext-wiz-step-num">3</span>
                      <div>
                        <strong>核验 4 项调度门禁</strong>：部署完成后切到「节点就绪诊断」确认 4 项全部绿灯；若需国内/家用节点参与三节点上传，请由管理员在控制面补打{" "}
                        <code>allow_cn_egress</code> 与 <code>upload_provider</code> 标签。
                      </div>
                    </div>
                  </div>
                </div>
              </>
            )}

            {accessMode === "reverse" && (
              <>
                {/* Stage 2 Card A: Live Local Windows Sidecar Runtime & Keypair */}
                <div class="ext-wiz-form-card">
                  <div class="ext-wiz-cmd-head">
                    <div class="ext-wiz-section-title" style={{ marginBottom: 0 }}>
                      1. 本机 Windows 反向中继引擎与专用密钥
                    </div>
                    <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                      <button
                        type="button"
                        class="dv-pill-outline"
                        disabled={loadingReverseStatus}
                        onClick={() => void onRefreshReverseStatus()}
                      >
                        {loadingReverseStatus ? "检测中..." : "刷新状态"}
                      </button>
                      {reverseStatus?.shareDir && (
                        <button
                          type="button"
                          class="dv-pill-outline"
                          onClick={() => void window.fognasDesktop.revealPath(reverseStatus.shareDir)}
                        >
                          打开 provider-share
                        </button>
                      )}
                      {reverseStatus?.files.relayJson && (
                        <button
                          type="button"
                          class={reverseStatus.enabled ? "dv-pill-outline" : "dv-btn-blue"}
                          disabled={revBusy}
                          onClick={() => void handleToggleReverse(!reverseStatus.enabled)}
                        >
                          {reverseStatus.enabled ? "暂停中继" : "启动中继"}
                        </button>
                      )}
                    </div>
                  </div>

                  <div class="ext-rev-status-strip">
                    <span class={`ext-wiz-gate ${reverseStatus?.pythonAvailable ? "is-pass" : ""}`}>
                      {reverseStatus?.pythonAvailable ? "✓" : "○"} {reverseStatus?.pythonVersion || "Python 3 (py.exe)"}
                    </span>
                    <span class={`ext-wiz-gate ${reverseStatus?.sshAvailable ? "is-pass" : ""}`}>
                      {reverseStatus?.sshAvailable ? "✓" : "○"} Windows OpenSSH
                    </span>
                    <span class={`ext-wiz-gate ${reverseStatus?.files.privateKey ? "is-pass" : ""}`}>
                      {reverseStatus?.files.privateKey ? "✓" : "○"} id_ed25519
                    </span>
                    <span class={`ext-wiz-gate ${reverseStatus?.files.knownHosts ? "is-pass" : ""}`}>
                      {reverseStatus?.files.knownHosts ? "✓" : "○"} known_hosts
                    </span>
                    <span class={`ext-wiz-gate ${reverseStatus?.files.nodeToken ? "is-pass" : ""}`}>
                      {reverseStatus?.files.nodeToken ? "✓" : "○"} node.token
                    </span>
                    <span class={`ext-wiz-gate ${reverseStatus?.files.relayJson ? "is-pass" : ""}`}>
                      {reverseStatus?.files.relayJson ? "✓" : "○"} relay.json
                    </span>
                  </div>

                  <div class="ext-rev-meta-row">
                    <span>
                      运行状态：<strong>{runMeta.label}</strong>
                    </span>
                    <span>
                      专用共享目录：<code>provider-share</code>（{reverseStatus?.shareStats.fileCount ?? 0} 个文件 ·{" "}
                      {formatBytes(reverseStatus?.shareStats.totalBytes ?? 0)}）
                    </span>
                  </div>

                  <div class="ext-rev-key-box">
                    <div class="ext-rev-key-head">
                      <span class="ext-wiz-inline-label">本机反向隧道公钥（无注释，直接供 render_reverse_relay.py 使用）</span>
                      <div style={{ display: "flex", gap: "6px" }}>
                        {reverseStatus?.publicKey ? (
                          <>
                            <button
                              type="button"
                              class="dv-btn-blue"
                              onClick={() => copyText(reverseStatus.publicKey, "无注释 Ed25519 公钥已复制")}
                            >
                              复制公钥
                            </button>
                            <button
                              type="button"
                              class="dv-pill-outline"
                              disabled={revBusy}
                              onClick={() => void handleGenerateKeypair(true)}
                            >
                              重新生成
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            class="dv-btn-blue"
                            disabled={revBusy}
                            onClick={() => void handleGenerateKeypair(false)}
                          >
                            一键生成 Ed25519 密钥
                          </button>
                        )}
                      </div>
                    </div>
                    <code class="ext-rev-key-code">
                      {reverseStatus?.publicKey || "尚未生成本机 Ed25519 密钥，点击右侧按钮将自动创建并锁定私钥权限为仅当前用户可读。"}
                    </code>
                  </div>

                  {reverseStatus?.lastError && (
                    <div class="ext-wiz-notice">
                      最近异常：{reverseStatus.lastError}
                    </div>
                  )}
                </div>

                {/* Stage 2 Card B: Relay Configuration Form */}
                <div class="ext-wiz-form-card">
                  <div class="ext-wiz-section-title">2. 填写 OpenSSH 反向中继参数（自动写入 provider-relay）</div>
                  <div class="ext-wiz-form-grid">
                    <label class="ext-wiz-field">
                      <span>反向节点标识（node_id，小写字母开头）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={revNodeId}
                        onInput={(e) => {
                          const val = (e.target as HTMLInputElement).value;
                          setRevNodeId(val);
                          if (!revUserTouched) setRevSshUser(suggestReverseRelayUser(val));
                        }}
                        placeholder="例如 home-win-01"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>中继 HTTPS 域名（relay_origin）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={revOrigin}
                        onInput={(e) => {
                          const val = (e.target as HTMLInputElement).value;
                          setRevOrigin(val);
                          const inferredHost = val.trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, "");
                          if (inferredHost && !revSshHost) setRevSshHost(inferredHost);
                        }}
                        placeholder="https://nas.fogidc.com"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>中继 SSH 域名（ssh_host，须为域名不可填裸 IP）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={revSshHost}
                        onInput={(e) => setRevSshHost((e.target as HTMLInputElement).value)}
                        placeholder="nas.fogidc.com"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>专用反向转发账号（fog-r-*）</span>
                      <input
                        type="text"
                        class="ui-input"
                        value={revSshUser}
                        onInput={(e) => {
                          setRevUserTouched(true);
                          setRevSshUser((e.target as HTMLInputElement).value);
                        }}
                        placeholder="fog-r-win01"
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>中继 SSH 端口（ssh_port）</span>
                      <input
                        type="number"
                        min={1}
                        max={65535}
                        class="ui-input"
                        value={revSshPort}
                        onInput={(e) => setRevSshPort((e.target as HTMLInputElement).value)}
                      />
                    </label>
                    <label class="ext-wiz-field">
                      <span>远端回环监听端口（避开群晖 34179–34183）</span>
                      <input
                        type="number"
                        min={1024}
                        max={65535}
                        class="ui-input"
                        value={revRemotePort}
                        onInput={(e) => setRevRemotePort((e.target as HTMLInputElement).value)}
                      />
                    </label>
                  </div>

                  <label class="ext-wiz-field">
                    <span>
                      中继服务器主机公钥（known_hosts{reverseStatus?.files.knownHosts ? " · 已保存，留空则沿用现有文件" : " · 必填，格式：<域名> ssh-ed25519 AAAA..."}）
                    </span>
                    <textarea
                      class="ui-input ext-rev-textarea"
                      rows={2}
                      value={revKnownHosts}
                      onInput={(e) => setRevKnownHosts((e.target as HTMLTextAreaElement).value)}
                      placeholder="nas.fogidc.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI..."
                    />
                  </label>

                  <div class="ext-rev-token-row">
                    <label class="ext-wiz-checkbox">
                      <input
                        type="checkbox"
                        checked={revUseDaemonToken}
                        onChange={(e) => setRevUseDaemonToken((e.target as HTMLInputElement).checked)}
                      />
                      <span>复用当前桌面端已绑定的节点令牌（写入 node.token 并仅限本用户可读）</span>
                    </label>
                    {!revUseDaemonToken && (
                      <input
                        type="password"
                        class="ui-input"
                        value={revNodeToken}
                        onInput={(e) => setRevNodeToken((e.target as HTMLInputElement).value)}
                        placeholder={
                          reverseStatus?.files.nodeToken
                            ? "留空则保留现有 node.token，或输入新的反向节点令牌"
                            : "粘贴该反向中继节点对应的 node.token"
                        }
                      />
                    )}
                  </div>

                  {revFormError && <div class="ext-wiz-notice">{revFormError}</div>}

                  <div class="ext-rev-actions">
                    <button
                      type="button"
                      class="dv-btn-blue"
                      disabled={revBusy}
                      onClick={() => void handleSaveReverseConfig(true)}
                    >
                      {revBusy ? "保存中..." : "保存配置并启动反向中继"}
                    </button>
                    <button
                      type="button"
                      class="dv-pill-outline"
                      disabled={revBusy}
                      onClick={() => void handleSaveReverseConfig(false)}
                    >
                      仅保存配置（暂不启动）
                    </button>
                  </div>
                </div>

                {/* Stage 2 Card C: Server-side render_reverse_relay.py roster JSON */}
                <div class="ext-wiz-cmd-card">
                  <div class="ext-wiz-cmd-head">
                    <div class="ext-wiz-section-title" style={{ marginBottom: 0 }}>
                      3. 中转节点服务端配置（render_reverse_relay.py 名单 JSON）
                    </div>
                    <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
                      <label class="ext-wiz-checkbox" style={{ margin: 0 }}>
                        <input
                          type="checkbox"
                          checked={revAllowUpload}
                          onChange={(e) => setRevAllowUpload((e.target as HTMLInputElement).checked)}
                        />
                        <span>允许作为上传目标</span>
                      </label>
                      <button
                        type="button"
                        class="dv-pill-outline"
                        onClick={() => copyText(rosterJson, "中转名单 JSON 已复制到剪贴板")}
                      >
                        复制名单 JSON
                      </button>
                    </div>
                  </div>
                  <pre class="ext-wiz-cmd-pre">
                    <code>{rosterJson}</code>
                  </pre>
                  <div class="ext-wiz-steps-list">
                    <div class="ext-wiz-step">
                      <span class="ext-wiz-step-num">1</span>
                      <div>
                        <strong>渲染中转配置</strong>：在仓库执行{" "}
                        <code>python scripts/render_reverse_relay.py roster.json outdir</code>，将生成的{" "}
                        <code>sshd-fognas-reverse.conf</code>、<code>authorized_keys/{revSshUser || "fog-r-..."}</code> 与{" "}
                        <code>nginx-fognas-reverse.conf</code> 部署到雷池中转机（国内 4H8G）。
                      </div>
                    </div>
                    <div class="ext-wiz-step">
                      <span class="ext-wiz-step-num">2</span>
                      <div>
                        <strong>控制面放行</strong>：确认控制面配置了{" "}
                        <code>CP_DATA_PLANE_REVERSE_RELAY_ORIGIN={revOrigin || "https://nas.fogidc.com"}</code>，并为{" "}
                        <code>{revNodeId || "home-win-01"}</code> 打上 <code>reverse_relay</code>（国内另加{" "}
                        <code>allow_cn_egress</code>）标签后加入启用的 <code>storage</code> 资源池。
                      </div>
                    </div>
                  </div>

                  {reverseStatus && reverseStatus.recentLogs.length > 0 && (
                    <div class="ext-rev-log-box">
                      <div class="ext-wiz-inline-label" style={{ marginBottom: "4px" }}>
                        最近反向中继日志
                      </div>
                      <pre class="ext-wiz-cmd-pre ext-rev-log-pre">
                        <code>{reverseStatus.recentLogs.slice(-8).join("\n")}</code>
                      </pre>
                    </div>
                  )}
                </div>
              </>
            )}
          </div>
        )}

        {activeTab === "readiness" && (
          <div class="ext-wiz-body">
            <div class="ext-wiz-diag-bar">
              <div class="ext-wiz-diag-stats">
                <div class="ext-wiz-stat">
                  <span>外部传输节点</span>
                  <strong>{readiness?.summary.totalProviders ?? 0}</strong>
                </div>
                <div class="ext-wiz-stat">
                  <span>下载调度就绪</span>
                  <strong class="is-ok">{readiness?.summary.readyProviders ?? 0}</strong>
                </div>
                <div class="ext-wiz-stat">
                  <span>直传上传就绪</span>
                  <strong>{readiness?.summary.uploadReadyProviders ?? 0}</strong>
                </div>
                <div class="ext-wiz-stat">
                  <span>反向中继节点</span>
                  <strong>{readiness?.summary.reverseRelayProviders ?? 0}</strong>
                </div>
                <div class="ext-wiz-stat">
                  <span>待入池 / 待验证</span>
                  <strong class={(readiness?.summary.unauthorizedProviders || 0) + (readiness?.summary.unverifiedProviders || 0) > 0 ? "is-warn" : ""}>
                    {(readiness?.summary.unauthorizedProviders ?? 0)} / {(readiness?.summary.unverifiedProviders ?? 0)}
                  </strong>
                </div>
              </div>
              <button
                type="button"
                class="dv-pill-outline"
                disabled={loadingReadiness}
                onClick={() => void onRefreshReadiness()}
              >
                {loadingReadiness ? "检测中..." : "刷新诊断"}
              </button>
            </div>

            {readiness?.supported && (
              <div class="ext-rev-origin-bar">
                <span>
                  反向中继入口（<code>CP_DATA_PLANE_REVERSE_RELAY_ORIGIN</code>）：
                  <strong>{readiness.reverseRelayOrigin || "控制面未配置"}</strong>
                </span>
                <span>
                  公网直连默认端口：<strong>{readiness.defaultTlsPort}</strong>
                </span>
              </div>
            )}

            {readiness?.error && (
              <div class="ext-wiz-notice">
                {readiness.error}
              </div>
            )}

            {readiness?.supported && readiness.nodes.length === 0 && (
              <div class="dv-backup-empty">
                当前控制面尚未发现外部传输节点（role=provider）。请切回「接入配置」部署第一台公网直连或 OpenSSH 反向中继节点。
              </div>
            )}

            {readiness?.supported && readiness.nodes.length > 0 && (
              <div class="ext-wiz-node-list">
                {readiness.nodes.map((node) => (
                  <div
                    key={node.nodeId}
                    class={`ext-wiz-node-row ${node.readyForDownload ? "is-ready" : "is-pending"}`}
                  >
                    <div class="ext-wiz-node-main">
                      <div class="ext-wiz-node-title">
                        <strong>{node.name}</strong>
                        <code>{node.nodeId}</code>
                        <span class="hm-pill-mini">{node.region}</span>
                        <span class="hm-pill-mini">L{node.tier}</span>
                        {node.transportMode === "reverse_relay" ? (
                          <span class="ext-wiz-pill is-relay">OpenSSH 反向中继</span>
                        ) : (
                          <span class="hm-pill-mini">公网直连</span>
                        )}
                        {node.uploadCandidate && (
                          <span class="ext-wiz-pill is-ok">可直传上传</span>
                        )}
                      </div>
                      <div class="ext-wiz-node-sub">
                        {node.endpointBase ||
                          (node.hasHttpsEndpoint
                            ? node.transportMode === "reverse_relay"
                              ? "反向中继 HTTPS 入口已就绪（非管理员视图已脱敏）"
                              : "HTTPS 入口已就绪（非管理员视图已脱敏 IP）"
                            : "未配置 HTTPS 入口")}{" "}
                        · {node.lastSeenAt}
                        {node.poolIds.length > 0 && ` · 资源池：${node.poolIds.join(", ")}`}
                      </div>
                      {node.blockingReasons.length > 0 && (
                        <div class="ext-wiz-reasons">
                          {node.blockingReasons.map((reason, idx) => (
                            <span key={idx} class="ext-wiz-reason-chip">
                              {reason}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                    <div class="ext-wiz-gates" aria-label="4项调度门禁">
                      <span class={`ext-wiz-gate ${node.heartbeatOnline ? "is-pass" : ""}`}>
                        {node.heartbeatOnline ? "✓" : "○"} 心跳
                      </span>
                      <span class={`ext-wiz-gate ${node.storagePoolAuthorized ? "is-pass" : ""}`}>
                        {node.storagePoolAuthorized ? "✓" : "○"} 存储池
                      </span>
                      <span class={`ext-wiz-gate ${node.dataPlaneHealthy ? "is-pass" : ""}`}>
                        {node.dataPlaneHealthy ? "✓" : "○"} 数据面
                      </span>
                      <span class={`ext-wiz-gate ${node.providerVerifiedUp ? "is-pass" : ""}`}>
                        {node.providerVerifiedUp ? "✓" : "○"} 已验证
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
