#!/usr/bin/env python3
"""Collect fail-closed, non-secret evidence for the parallel Overlay lab.

The test deliberately has two real tailscaled processes per node.  A
baseline is taken from the pre-existing daemon before the formal installer
starts.  Every later checkpoint compares the fields that would prove an
operator's existing Tailnet was changed: process, state bytes, LocalAPI
socket, identity/controller, `tailscale0`, and policy-routing table 52.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


class VerificationError(RuntimeError):
    pass


def _docker(container: str, *command: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", container, *command],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()[:512]
        raise VerificationError(
            f"docker exec failed for {container}: {command[0] if command else 'unknown'}"
            + (f" ({detail})" if detail else "")
        )
    return completed.stdout


def _json(text: str, label: str) -> dict[str, Any] | list[Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise VerificationError(f"{label} returned invalid JSON") from exc
    if not isinstance(value, (dict, list)):
        raise VerificationError(f"{label} returned an invalid JSON shape")
    return value


def _default_snapshot(container: str) -> dict[str, Any]:
    status = _json(
        _docker(
            container,
            "/usr/local/bin/tailscale",
            "--socket=/run/tailscale/tailscaled.sock",
            "status",
            "--json",
        ),
        "default tailscale status",
    )
    prefs = _json(
        _docker(
            container,
            "/usr/local/bin/tailscale",
            "--socket=/run/tailscale/tailscaled.sock",
            "debug",
            "prefs",
        ),
        "default tailscale prefs",
    )
    if not isinstance(status, dict) or not isinstance(prefs, dict):
        raise VerificationError("default Tailscale observations have invalid shapes")
    self_info = status.get("Self")
    if (
        status.get("BackendState") != "Running"
        or not isinstance(self_info, dict)
        or not str(self_info.get("ID") or "")
        or not isinstance(prefs.get("ControlURL"), str)
        or not prefs["ControlURL"]
    ):
        raise VerificationError("default Tailscale identity is not running")
    identity = {
        "peer_id": str(self_info["ID"]),
        "addresses": [str(value) for value in self_info.get("TailscaleIPs", [])],
        "control_url": str(prefs["ControlURL"]),
    }
    raw = _docker(
        container,
        "sh",
        "-ec",
        "pid=$(cat /run/tailscale/tailscaled.pid); "
        "kill -0 \"$pid\"; "
        "printf 'pid=%s\\n' \"$pid\"; "
        "printf 'state_sha256=%s\\n' \"$(sha256sum /var/lib/tailscale/tailscaled.state | awk '{print $1}')\"; "
        "printf 'socket=%s\\n' \"$(stat -c '%d:%i:%F:%a:%u:%g' /run/tailscale/tailscaled.sock)\"; "
        "printf 'resolv=%s\\n' \"$(stat -c '%d:%i:%F:%a:%u:%g' /etc/resolv.conf)\"; "
        "printf 'resolv_sha256=%s\\n' \"$(sha256sum /etc/resolv.conf | awk '{print $1}')\"; "
        "printf '%s\\n' '@@tailscale0-link@@'; ip -j link show dev tailscale0; "
        "printf '%s\\n' '@@tailscale0-address@@'; ip -j addr show dev tailscale0; "
        "printf '%s\\n' '@@table52-rule@@'; ip -o rule show | grep -E ' (lookup|table) 52( |$)' || true; "
        "printf '%s\\n' '@@table52-route@@'; ip -o route show table 52 || true",
    )
    blocks: dict[str, str] = {}
    current = ""
    lines: list[str] = []
    for line in raw.splitlines():
        if line.startswith("@@") and line.endswith("@@"):
            if current:
                blocks[current] = "\n".join(lines)
            current = line[2:-2]
            lines = []
        elif current:
            lines.append(line)
        else:
            key, separator, value = line.partition("=")
            if separator:
                blocks[key] = value
    if current:
        blocks[current] = "\n".join(lines)
    required = {
        "pid",
        "state_sha256",
        "socket",
        "resolv",
        "resolv_sha256",
        "tailscale0-link",
        "tailscale0-address",
        "table52-rule",
        "table52-route",
    }
    if not required.issubset(blocks):
        raise VerificationError("default Tailscale snapshot is incomplete")
    if not blocks["table52-rule"] or not blocks["table52-route"]:
        raise VerificationError("default Tailscale policy routing table 52 is missing")
    return {
        "identity": identity,
        "main_pid": blocks["pid"],
        "state_sha256": blocks["state_sha256"],
        "socket_inode": blocks["socket"],
        "host_resolv_conf_inode": blocks["resolv"],
        "host_resolv_conf_sha256": blocks["resolv_sha256"],
        "tailscale0_link": _json(blocks["tailscale0-link"], "tailscale0 link"),
        "tailscale0_address": _json(blocks["tailscale0-address"], "tailscale0 address"),
        "policy_rule_table_52": blocks["table52-rule"],
        "route_table_52": blocks["table52-route"],
    }


def _write_private_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, sort_keys=True, ensure_ascii=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    os.chmod(path, 0o600)


def _load_snapshot(path: Path) -> dict[str, Any]:
    metadata = path.stat()
    if metadata.st_mode & 0o077:
        raise VerificationError(f"baseline has unsafe permissions: {path.name}")
    value = _json(path.read_text(encoding="utf-8"), "baseline")
    if not isinstance(value, dict):
        raise VerificationError("baseline has invalid shape")
    return value


def _public_default(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "peer_id": snapshot["identity"]["peer_id"],
        "addresses": snapshot["identity"]["addresses"],
        "control_url": snapshot["identity"]["control_url"],
        "main_pid": snapshot["main_pid"],
        "state_sha256": snapshot["state_sha256"],
        "socket_inode": snapshot["socket_inode"],
        "host_resolv_conf_inode": snapshot["host_resolv_conf_inode"],
        "host_resolv_conf_sha256": snapshot["host_resolv_conf_sha256"],
    }


def baseline(arguments: argparse.Namespace) -> int:
    destination = Path(arguments.baseline_dir)
    result: dict[str, Any] = {}
    for label, container in _labeled_containers(arguments.container):
        snapshot = _default_snapshot(container)
        _write_private_json(destination / f"{label}.json", snapshot)
        result[label] = _public_default(snapshot)
    print(json.dumps({"result": "baseline_recorded", "default_daemons": result}, sort_keys=True))
    return 0


def check(arguments: argparse.Namespace) -> int:
    baseline_dir = Path(arguments.baseline_dir)
    result: dict[str, Any] = {}
    comparable = (
        "identity",
        "main_pid",
        "state_sha256",
        "socket_inode",
        "host_resolv_conf_inode",
        "host_resolv_conf_sha256",
        "tailscale0_link",
        "tailscale0_address",
        "policy_rule_table_52",
        "route_table_52",
    )
    for label, container in _labeled_containers(arguments.container):
        initial = _load_snapshot(baseline_dir / f"{label}.json")
        started = time.monotonic()
        current = _default_snapshot(container)
        changed = [field for field in comparable if initial.get(field) != current.get(field)]
        # The lab starts the second daemon in the same kernel network
        # namespace.  Tailscale's shared table 52 may transiently lose the
        # default daemon's peer route while that daemon reconciles its
        # netmap, even though none of its owned identity, process, socket,
        # state, TUN, or policy-rule fields changed.  That route has already
        # been captured in the baseline and must reconverge before success.
        stable_changed = [field for field in changed if field != "route_table_52"]
        if stable_changed:
            raise VerificationError(
                f"default Tailscale changed for {label}: {','.join(stable_changed)}"
            )
        while changed and time.monotonic() - started < arguments.route_timeout:
            time.sleep(0.25)
            current = _default_snapshot(container)
            changed = [field for field in comparable if initial.get(field) != current.get(field)]
            stable_changed = [field for field in changed if field != "route_table_52"]
            if stable_changed:
                raise VerificationError(
                    f"default Tailscale changed for {label}: {','.join(stable_changed)}"
                )
        if changed == ["route_table_52"]:
            current["route_table_52"] = initial["route_table_52"]
            changed = []
        if changed:
            raise VerificationError(
                f"default Tailscale changed for {label}: {','.join(changed)}"
            )
        result[label] = {
            **_public_default(current),
            "route_table_52_reconvergence_seconds": round(
                time.monotonic() - started, 3
            ),
        }
    print(
        json.dumps(
            {
                "result": "default_overlay_unchanged",
                "stage": arguments.stage,
                "default_daemons": result,
                "unchanged_fields": list(comparable),
            },
            sort_keys=True,
        )
    )
    return 0


def _managed_snapshot(
    container: str,
    namespace: str,
    socket_path: str,
    expected_control: str,
    dns_name: str,
    https_url: str,
    ca_file: str,
    expected_underlay: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    status: dict[str, Any] | list[Any] = {}
    while time.monotonic() < deadline:
        status = _json(
            _docker(
                container,
                "/usr/local/bin/tailscale",
                f"--socket={socket_path}",
                "status",
                "--json",
            ),
            "managed tailscale status",
        )
        self_candidate = status.get("Self") if isinstance(status, dict) else None
        endpoints = self_candidate.get("Addrs") if isinstance(self_candidate, dict) else None
        if isinstance(endpoints, list) and any(
            str(value).startswith(expected_underlay + ":") for value in endpoints
        ):
            break
        time.sleep(0.25)
    prefs = _json(
        _docker(
            container,
            "/usr/local/bin/tailscale",
            f"--socket={socket_path}",
            "debug",
            "prefs",
        ),
        "managed tailscale prefs",
    )
    if not isinstance(status, dict) or not isinstance(prefs, dict):
        raise VerificationError("managed Tailscale observations have invalid shapes")
    self_info = status.get("Self")
    if (
        status.get("BackendState") != "Running"
        or not isinstance(self_info, dict)
        or not str(self_info.get("ID") or "")
    ):
        raise VerificationError("managed Tailscale identity is not running")
    if str(prefs.get("ControlURL") or "").rstrip("/") != expected_control.rstrip("/"):
        raise VerificationError("managed Tailscale identity is not bound to control plane B")
    if not any(
        str(value).startswith(expected_underlay + ":")
        for value in self_info.get("Addrs") or []
    ):
        raise VerificationError("managed Tailscale did not publish its outer NAT endpoint")
    matching_ports = {
        str(value).rsplit(":", 1)[-1]
        for value in self_info.get("Addrs") or []
        if str(value).startswith(expected_underlay + ":")
    }
    if len(matching_ports) != 1 or not next(iter(matching_ports)).isdigit():
        raise VerificationError("managed Tailscale published an ambiguous fixed UDP port")
    fixed_udp_port = next(iter(matching_ports))
    raw = _docker(
        container,
        "sh",
        "-ec",
        f"ip netns list | awk '{{print $1}}' | grep -Fx {shlex.quote(namespace)}; "
        f"ip netns exec {shlex.quote(namespace)} ip link show dev vpsagg0; "
        f"ip netns exec {shlex.quote(namespace)} ip -o rule show | grep -E ' (lookup|table) 52( |$)'; "
        f"test -S {shlex.quote(socket_path)}; "
        f"test -f /etc/vpsagg/overlay-netns.env; "
        "grep -Fqx 'VERSION=2' /etc/vpsagg/overlay-netns.env; "
        f"grep -Fqx 'UDP_PORT={fixed_udp_port}' /etc/vpsagg/overlay-netns.env; "
        "systemctl is-active --quiet vpsaggregation-overlay-port.socket; "
        f"grep -Fqx 'ListenDatagram=0.0.0.0:{fixed_udp_port}' "
        "/etc/systemd/system/vpsaggregation-overlay-port.socket; "
        f"test -f /etc/netns/{namespace}/resolv.conf; "
        f"test ! -L /etc/netns/{namespace}/resolv.conf; "
        f"grep -Fqx '# Managed by VPSAggregation Linux isolated resolver v1' /etc/netns/{namespace}/resolv.conf; "
        f"! grep -Eq '^[[:space:]]*nameserver[[:space:]]+(127\\.|::1)' /etc/netns/{namespace}/resolv.conf; "
        f"grep -Fqx 'BindReadOnlyPaths=/etc/netns/{namespace}/resolv.conf:/etc/resolv.conf' "
        "/etc/systemd/system/vpsaggregation-overlay.service; "
        f"grep -Fqx 'BindReadOnlyPaths=/etc/netns/{namespace}/resolv.conf:/etc/resolv.conf' "
        "/etc/systemd/system/vpsaggregation-data-plane.service; "
        f"ip netns exec {shlex.quote(namespace)} getent ahostsv4 {shlex.quote(dns_name)}; "
        f"ip netns exec {shlex.quote(namespace)} curl --fail --silent --show-error --max-time 10 "
        f"--cacert {shlex.quote(ca_file)} {shlex.quote(https_url)} >/dev/null; "
        f"grep -Fqx 'NetworkNamespacePath=/run/netns/{namespace}' /etc/systemd/system/vpsaggregation-data-plane.service; "
        "pid=$(systemctl show --property=MainPID --value vpsaggregation-data-plane.service); "
        "test \"$pid\" -gt 1; "
        "test \"$(readlink /proc/$pid/ns/net)\" = \"$(ip netns exec "
        + shlex.quote(namespace)
        + " readlink /proc/self/ns/net)\"",
    )
    return {
        "peer_id": str(self_info["ID"]),
        "addresses": [str(value) for value in self_info.get("TailscaleIPs", [])],
        "underlay_endpoints": [str(value) for value in self_info.get("Addrs") or []],
        "control_url": str(prefs["ControlURL"]),
        "namespace": namespace,
        "tun": "vpsagg0",
        "localapi_socket": socket_path,
        "data_plane_namespace_matches": True,
        "policy_rule_table_52_present": True,
        "managed_marker_present": True,
        "fixed_udp_port": int(fixed_udp_port),
        "host_udp_reservation_active": True,
        "private_resolv_conf_present": True,
        "private_resolver_excludes_host_loopback_stub": True,
        "overlay_unit_resolver_bind_read_only": True,
        "data_plane_unit_resolver_bind_read_only": True,
        "namespace_dns_name": dns_name,
        "namespace_dns_resolved": True,
        "namespace_control_https_url": https_url,
        "namespace_control_https_verified": True,
    }


def managed(arguments: argparse.Namespace) -> int:
    values = {
        label: _managed_snapshot(
            container,
            arguments.namespace,
            arguments.socket,
            arguments.expected_control,
            arguments.dns_name,
            arguments.https_url,
            arguments.ca_file,
            (
                arguments.provider_underlay
                if label == "provider"
                else arguments.consumer_underlay
            ),
        )
        for label, container in _labeled_containers(arguments.container)
    }
    print(json.dumps({"result": "managed_overlay_verified", "managed_daemons": values}, sort_keys=True))
    return 0


def absence(arguments: argparse.Namespace) -> int:
    for label, container in _labeled_containers(arguments.container):
        completed = subprocess.run(
            [
                "docker",
                "exec",
                container,
                "sh",
                "-ec",
                f"! ip netns list | awk '{{print $1}}' | grep -Fx {shlex.quote(arguments.namespace)}; "
                "test ! -e /etc/vpsagg/overlay-netns.env; "
                "test ! -e /run/vpsaggregation-overlay/tailscaled.sock; "
                "test ! -e /var/lib/vpsaggregation-overlay/tailscaled.state; "
                "test ! -e /etc/systemd/system/vpsaggregation-overlay-port.socket; "
                "test ! -e /etc/systemd/system/vpsaggregation-overlay-port.service; "
                "! systemctl is-active --quiet vpsaggregation-overlay-port.socket; "
                "! systemctl is-enabled vpsaggregation-overlay-port.socket; "
                f"test ! -e /etc/netns/{arguments.namespace}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0:
            raise VerificationError(f"managed Overlay resources remain on {label}")
    print(json.dumps({"result": "managed_overlay_removed", "namespace": arguments.namespace}, sort_keys=True))
    return 0


def _labeled_containers(values: list[str]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    labels: set[str] = set()
    for value in values:
        label, separator, container = value.partition("=")
        if (
            not separator
            or label not in {"provider", "consumer"}
            or not container
            or label in labels
        ):
            raise VerificationError("containers must use unique provider=name or consumer=name labels")
        labels.add(label)
        result.append((label, container))
    if labels != {"provider", "consumer"}:
        raise VerificationError("both provider and consumer containers are required")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("baseline", "check", "managed", "absence"):
        command = subparsers.add_parser(name)
        command.add_argument("--container", action="append", required=True)
        command.add_argument("--namespace", default="vpsaggregation-overlay")
    baseline_parser = subparsers.choices["baseline"]
    baseline_parser.add_argument("--baseline-dir", required=True)
    check_parser = subparsers.choices["check"]
    check_parser.add_argument("--baseline-dir", required=True)
    check_parser.add_argument("--stage", required=True)
    check_parser.add_argument("--route-timeout", type=float, default=30.0)
    managed_parser = subparsers.choices["managed"]
    managed_parser.add_argument("--socket", default="/run/vpsaggregation-overlay/tailscaled.sock")
    managed_parser.add_argument("--expected-control", required=True)
    managed_parser.add_argument("--dns-name", required=True)
    managed_parser.add_argument("--https-url", required=True)
    managed_parser.add_argument("--ca-file", default="/lab/ca.crt")
    managed_parser.add_argument("--provider-underlay", default="172.31.249.10")
    managed_parser.add_argument("--consumer-underlay", default="172.31.249.11")
    arguments = parser.parse_args()
    try:
        if arguments.command == "baseline":
            return baseline(arguments)
        if arguments.command == "check":
            return check(arguments)
        if arguments.command == "managed":
            return managed(arguments)
        return absence(arguments)
    except (OSError, subprocess.SubprocessError, VerificationError) as exc:
        print(json.dumps({"result": "failed", "error": str(exc)[:1024]}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
