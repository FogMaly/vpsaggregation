# Safe network capacity and fault validation

`scripts/validate_network_resilience.py` is dry-run by default. It prints the
S/M/L architecture targets and a bounded synthetic plan without opening a
socket:

```bash
python3 scripts/validate_network_resilience.py --profile M --scenario node-loss
# `--dry-run` is an explicit equivalent of the default.
python3 scripts/validate_network_resilience.py --dry-run --profile M
```

Execution requires `--run-loopback`. The program has no remote target option;
it binds four ephemeral fixtures strictly to `127.0.0.1` (an intentionally small
synthetic cluster independent of the six-node, three-region relay map), injects
deterministic node, region, or overload failures, and verifies that logical
requests fall back to another fixture:

```bash
python3 scripts/validate_network_resilience.py \
  --run-loopback --profile S --scenario region-loss
```

Inputs are capped at 100,000 requests, 256 workers, a 1 MiB response, and 1 GiB
of aggregate payload. The process issues only GET requests to fixtures it
created itself. It cannot stop containers, alter routes, call Headscale, or
address a production host.

Run the self-contained checks with:

```bash
python3 -m unittest -v scripts/tests/test_network_resilience.py
docker compose --env-file nodes/tokyo-a.env.example \
  --profile monitoring config --quiet
docker compose --env-file nodes/site-a-gw1.env.example config --quiet
```

Run the Compose checks from `deploy/relay` and `deploy/site-gateway`
respectively. The example environment files contain deliberately unusable
image-version, DNS, and IP placeholders; configuration rendering should pass,
but deployment must not proceed until every placeholder is replaced.

This harness validates the test driver's fallback and reporting behavior, not
DERP or subnet-router capacity. Production S/M/L acceptance still requires an
approved change window, disposable test identities, client-driven
`tailscale netcheck`/`tailscale debug derp` evidence, Prometheus capture, and a
separate operator executing the documented one-node-at-a-time outage. Record
reconnect storms, policy propagation, map size, database growth, relay
throughput, packet loss, and recovery time. Never derive an SLA from the local
synthetic numbers.

真实环境使用独立的 [企业验收运行手册](./REAL_VALIDATION_RUNBOOK.zh-CN.md)。真实报告必须从
[`enterprise-evidence.template.json`](./enterprise-evidence.template.json) 开始，保存原始制品、
逐项 SHA-256 和 Ed25519 签名，再由 `scripts/validate_enterprise_evidence.py` 判定。模板、
loopback 和 mock 输出即使字段齐全也不能通过 `evidence_mode=real` 门禁。
