# VPSAggregation

[中文](./README.zh-CN.md) | [English](./README.en.md)

VPSAggregation is a controller-led resource and transfer network for NAS, gateways, and multiple VPS nodes. The control plane manages identity, resource pools, storage metadata, size-aware plans, leases, and audit state; node-side agents carry the data directly.

This repository currently contains:

- `control-plane/`: FastAPI control plane, Alembic schema, scheduler, storage connectors, and Provider/Consumer data-plane helpers
- `agent/`: persistent standard-library-only node Agent and systemd installer
- `frontend/`: Vue operations console for nodes, resource pools, storage, access, and transfers
- `deploy/`: Nginx, systemd, and optional Headscale deployment starting points

Implementation status: the P0 code baseline is closed-loop but still awaits full production security acceptance; P1-P4 are code-complete and P5 staged deployment is in progress. Historical four-node Headscale canary evidence covers direct and DERP fallback, but the formal enrollment inventory currently has no accepted device or fresh data-plane identity. This is not a claim that the first two production nodes, six self-hosted relays, a real NAS/S3 backend, disaster recovery, or 10k-node capacity have been accepted.

Local acceptance currently covers a three-Provider, 32-chunk transfer with 11 fallback chunks, checkpointed worker restart/resume, final hash verification, and a completed plan. A local Playwright inspection also passed all 10 checked route/viewport combinations at 1440px and 390px. These checks exercise the repository loop, not real multi-device or cross-region infrastructure; the repeatable transfer command and its disposable-environment guardrails are documented in the language-specific READMEs and [ARCHITECTURE.md](./ARCHITECTURE.md).

Choose a language:

- [中文文档](./README.zh-CN.md)
- [English Documentation](./README.en.md)

Architecture blueprint:

- [按任务选择主发：控制机 → VPS → NAS（隔离实链已验证，生产待验收）](./DYNAMIC_DISTRIBUTION.zh-CN.md)
- [用户 / 路由 / 存储内网流量网络架构](./ARCHITECTURE.md)
- [长期与短期路线图](./ROADMAP.zh-CN.md)
- [企业级统一私网完整方案（含 Tailscale / Headscale / ZeroTier / NetBird / SASE 对比）](./ENTERPRISE_NETWORK_SOLUTION.zh-CN.md)
- [系统完整性矩阵与实机验收边界](./SYSTEM_COMPLETENESS.zh-CN.md)
- [英国 VeloxMedia 主发、香港显式回退、速率分配与完整链路替代](./GB_PRIMARY_LINK_ITERATION_20260726.zh-CN.md)
- [香港 Provider → 群晖历史基线与 DERP 替代设计](./TRANSFER_LINK_ITERATION_20260726.zh-CN.md)
- [双 Relay TLS 反向隧道部署与验收](./deploy/data-path/README.zh-CN.md)
- [Gitea v1.27.0 本地账号参考与演进边界](./control-plane/LOCAL_ACCOUNT_REFERENCE.zh-CN.md)
- [成熟认证项目源码对照与本系统差异](./control-plane/AUTH_MATURE_PROJECT_CODE_COMPARISON.zh-CN.md)
- [账号安全 0046 生产发布证据](./control-plane/AUTH_HARDENING_RELEASE_20260724.zh-CN.md)
- [Tailscale Enterprise / NetBird Provider 契约与 staging runner](./control-plane/PROVIDER_CONFORMANCE.zh-CN.md)
- [外部 Agent 运维 Skill](./skills/vpsaggregation-ops/SKILL.md)
