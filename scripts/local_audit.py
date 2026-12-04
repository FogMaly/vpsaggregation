#!/usr/bin/env python3
"""Read-only local health, dependency and source checks; never repair or deploy."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
COMPLETE = {"passed", "findings"}


def finding(key, message, **details):
    return {"id": key, "message": message, **details}


def normalize(name, data):
    """Normalize tool output without interpreting a match as exploitability."""
    rows = {}
    if name == "pip-audit":
        for package in data["dependencies"]:
            if package.get("skip_reason"):
                raise ValueError("Python package audit was incomplete")
            for item in package.get("vulns", []):
                aliases = sorted(set([item["id"], *item.get("aliases", [])]))
                cves = [a for a in aliases if a.startswith("CVE-")]
                key = f'{package["name"]}:{(cves or [item["id"]])[0]}'
                rows[key] = finding(key, item.get("description", "").partition("\n")[0][:500],
                    package=package["name"], version=package["version"], aliases=aliases,
                    fixed_versions=item["fix_versions"])
    elif name == "npm-audit":
        if data.get("error"):
            raise ValueError("npm advisory service error")
        for package, item in data["vulnerabilities"].items():
            # String entries describe transitive propagation, not new advisories.
            for advisory in item["via"]:
                if isinstance(advisory, dict):
                    key = f'{package}:{advisory["url"].rsplit("/", 1)[-1]}'
                    rows[key] = finding(key, advisory["title"], package=package,
                        severity=advisory["severity"], url=advisory["url"],
                        affected_range=advisory["range"], fix_available=item.get("fixAvailable"))
    elif name == "bandit":
        if data.get("errors"):
            raise ValueError("Bandit could not scan all selected source files")
        for item in data["results"]:
            key = f'{item["filename"]}:{item["line_number"]}:{item["test_id"]}'
            rows[key] = finding(key, item["issue_text"], severity=item["issue_severity"],
                                confidence=item["issue_confidence"])
    elif name in {"ruff", "shellcheck"}:
        for item in data:
            path = item.get("filename", item.get("file"))
            line = item.get("location", {}).get("row", item.get("line"))
            key = f'{path}:{line}:{item["code"]}'
            rows[key] = finding(key, item["message"])
    elif name == "trivy":
        if not data.get("Results"):
            raise ValueError("Trivy returned no scanned targets")
        for target in data["Results"]:
            for item in target.get("Vulnerabilities") or []:
                key = f'{target["Target"]}:{item["PkgName"]}:{item["VulnerabilityID"]}'
                rows[key] = finding(key, item.get("Title", ""), package=item["PkgName"],
                    version=item["InstalledVersion"], fixed_version=item.get("FixedVersion"),
                    severity=item["Severity"], url=item.get("PrimaryURL"))
    else:
        raise ValueError("unknown scanner")
    return list(rows.values())


def compare(previous, current):
    changes = {}
    for name, check in current.items():
        old = previous.get(name)
        if check["status"] not in COMPLETE or not old or old["status"] not in COMPLETE:
            changes[name] = {"comparable": False}
            continue
        before = {x["id"] for x in old["findings"]}
        after = {x["id"] for x in check["findings"]}
        changes[name] = {"comparable": True, "new": sorted(after - before),
                         "no_longer_detected": sorted(before - after)}
    return changes


def local_url(value):
    parts = urllib.parse.urlsplit(value)
    try:
        allowed = ipaddress.ip_address(parts.hostname or "").is_loopback
        port = parts.port
    except ValueError:
        allowed, port = False, None
    if (not allowed or parts.scheme not in {"http", "https"} or parts.username
            or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}):
        raise argparse.ArgumentTypeError("use a loopback IP origin without credentials or path")
    if port == 0:
        raise argparse.ArgumentTypeError("port must be nonzero")
    return value.rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def health(base, root=ROOT):
    local_url(base)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    issues, observations = [], {}
    for path in ("/ready", "/api/nodes/", "/api/distributions/readiness"):
        try:
            with opener.open(base + path, timeout=8) as response:
                status = response.status
                body = response.read(1024 * 1024 + 1) if path == "/ready" else b""
        except urllib.error.HTTPError as exc:
            status, body = exc.code, b""
            exc.close()
        observations[path] = status
        if path == "/ready":
            if status != 200:
                issues.append(finding("readiness", f"readiness returned {status}"))
                continue
            data = json.loads(body)
            observations["release"] = data.get("release", {}).get("release_id")
            if data.get("status") != "ready":
                issues.append(finding("readiness", "API did not report ready"))
            workers = data.get("workers", {})
            if workers.get("status") != "running":
                issues.append(finding("workers", "background workers are not running"))
            for name, worker in workers.get("workers", {}).items():
                if worker.get("last_error") or not worker.get("running"):
                    issues.append(finding("worker:" + name, "worker stopped or last run failed"))
        elif status not in {401, 403}:
            issues.append(finding("anonymous:" + path, f"expected authentication rejection, got {status}"))
    disk = shutil.disk_usage(root)
    observations["disk_free_bytes"] = disk.free
    observations["disk_used_percent"] = round(100 * disk.used / disk.total, 1)
    if disk.used / disk.total >= 0.85:
        issues.append(finding("disk", "workspace filesystem usage is at least 85%"))
    for name, path in (("identity", "/etc/vpsagg/node.env"),
                       ("shared_directory", "/srv/vpsaggregation/shared")):
        observations[name + "_present"] = Path(path).exists()
    return {"status": "findings" if issues else "passed", "findings": issues,
            "observations": observations}


def scan(name, command, directory, *, cwd=ROOT, kind=None, timeout=180):
    output = directory / (name + ".json")
    try:
        with output.open("w") as stdout, (directory / (name + ".stderr")).open("w") as stderr:
            result = subprocess.run(command, cwd=cwd, stdout=stdout, stderr=stderr,
                                    timeout=timeout, check=False)
        if result.returncode not in {0, 1}:
            raise ValueError(f"tool exit {result.returncode}")
        data = json.loads(output.read_text())
        items = normalize(kind or name, data)
        if result.returncode == 1 and not items:
            raise ValueError("nonzero tool exit without valid findings")
        return {"status": "findings" if items else "passed", "findings": items,
                "exit_code": result.returncode, "artifact": output.name}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "findings": [], "error": type(exc).__name__,
                "artifact": output.name}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("health", "security", "all"), default="all")
    parser.add_argument("--base-url", type=local_url, default="http://127.0.0.1:34114")
    parser.add_argument("--tools-bin", type=Path, default=ROOT / ".run/security-tools/bin")
    parser.add_argument("--python", type=Path, default=ROOT / "control-plane/.venv/bin/python")
    parser.add_argument("--output", type=Path, default=ROOT / ".run/local-audit")
    parser.add_argument("--container", action="append", default=[], help="local Docker container name; optional image CVE scan")
    parser.add_argument("--host-packages", action="store_true", help="scan a copy of local Ubuntu/Debian package metadata")
    parser.add_argument("--trivy-cache", type=Path, default=ROOT / ".run/security-cache")
    args = parser.parse_args(argv)
    if args.mode == "health" and (args.container or args.host_packages):
        parser.error("image and package scans require security or all mode")
    os.umask(0o077)
    args.output = args.output.resolve()
    args.python = args.python.absolute()
    args.tools_bin = args.tools_bin.resolve()
    args.trivy_cache = args.trivy_cache.resolve()
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    started = datetime.now(timezone.utc)
    directory = args.output / (started.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8])
    directory.mkdir(mode=0o700)
    previous = {}
    for path in sorted(args.output.glob("*/report.json"), reverse=True):
        try:
            report = json.loads(path.read_text())
            if report.get("mode") == args.mode and report.get("scope") == {
                    "root": str(ROOT), "python": str(args.python), "base_url": args.base_url,
                    "containers": sorted(args.container), "host_packages": args.host_packages}:
                previous = report.get("checks", {})
                break
        except (OSError, ValueError):
            continue
    checks = {}
    if args.mode in {"health", "all"}:
        try:
            checks["health"] = health(args.base_url)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks["health"] = {"status": "error", "findings": [], "error": type(exc).__name__}
    if args.mode in {"security", "all"}:
        def tool(name):
            return str(args.tools_bin / name)
        # Metadata only: do not load the application, .env, or installed modules.
        code = "import importlib.metadata as m; print(''.join(sorted(d.metadata['Name']+'=='+d.version+'\\n' for d in m.distributions())))"
        try:
            inventory = subprocess.run([str(args.python), "-c", code], capture_output=True,
                                       text=True, timeout=30, check=True)
            requirements = directory / "python-installed.txt"
            requirements.write_text(inventory.stdout)
            checks["pip-audit"] = scan("pip-audit", [tool("pip-audit"), "-r", str(requirements),
                "--no-deps", "--disable-pip", "--format", "json"], directory)
        except (OSError, subprocess.SubprocessError) as exc:
            checks["pip-audit"] = {"status": "error", "findings": [], "error": type(exc).__name__}
        commands = {
            "npm-audit": ["npm", "audit", "--json", "--ignore-scripts"],
            "bandit": [tool("bandit"), "-q", "-r", "control-plane/app", "agent", "scripts", "deploy/audit-sink",
                       "-x", "agent/tests,scripts/tests", "-f", "json"],
            "ruff": [tool("ruff"), "check", "control-plane/app", "control-plane/main.py", "control-plane/worker_main.py",
                     "agent", "scripts", "deploy/audit-sink", "--exclude", "**/tests/**",
                     "--select", "F821,F822,F823,F811,B,ASYNC", "--ignore", "B008,B904,B009,B018,B905",
                     "--output-format", "json"],
            "shellcheck": [tool("shellcheck"), "--format=json", "scripts/check", "scripts/vpsagg",
                           *sorted(str(p.relative_to(ROOT)) for folder in ("agent", "scripts", "deploy")
                                   for p in (ROOT / folder).rglob("*.sh"))],
        }
        for name, command in commands.items():
            checks[name] = scan(name, command, directory, cwd=ROOT / "frontend" if name == "npm-audit" else ROOT)
            print(f'{name}: {checks[name]["status"]}', flush=True)
        for index, container in enumerate(args.container):
            name = "container:" + container
            try:
                resolved = subprocess.run(["docker", "inspect", "--type=container", "--format={{.Image}}", container],
                                          capture_output=True, text=True, timeout=15, check=True)
                image = resolved.stdout.strip()
                if not image.startswith("sha256:") or len(image) != 71:
                    raise ValueError("expected local image digest")
                checks[name] = scan(f"trivy-{index}", [tool("trivy"), "image", "--scanners", "vuln",
                    "--image-src", "docker", "--quiet", "--timeout", "5m", "--cache-dir", str(args.trivy_cache),
                    "--format", "json", image], directory, kind="trivy", timeout=330)
                checks[name]["image"] = image
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                checks[name] = {"status": "error", "findings": [], "error": type(exc).__name__}
            print(f'{name}: {checks[name]["status"]}', flush=True)
        if args.host_packages:
            try:
                snapshot = directory / "host-packages"
                # Ubuntu detection needs lsb-release; os-release alone is insufficient
                # with some Trivy versions. Never treat an unidentified OS as clean.
                for relative in ("etc/os-release", "etc/lsb-release", "etc/debian_version",
                                 "usr/lib/os-release", "var/lib/dpkg/status", "var/lib/dpkg/available"):
                    source = Path("/") / relative
                    if source.is_file():
                        target = snapshot / relative
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(source.read_bytes())
                checks["host-packages"] = scan("host-packages", [tool("trivy"), "rootfs", "--scanners", "vuln",
                    "--pkg-types", "os", "--quiet", "--timeout", "5m", "--cache-dir", str(args.trivy_cache),
                    "--format", "json", str(snapshot)], directory, kind="trivy", timeout=330)
            except OSError as exc:
                checks["host-packages"] = {"status": "error", "findings": [], "error": type(exc).__name__}
    report = {"schema_version": 1, "mode": args.mode, "started_at": started.isoformat(),
              "finished_at": datetime.now(timezone.utc).isoformat(),
              "scope": {"root": str(ROOT), "python": str(args.python), "base_url": args.base_url,
                        "containers": sorted(args.container), "host_packages": args.host_packages},
              "checks": checks, "changes": compare(previous, checks)}
    (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    lines = ["# 本机巡检", "", f"时间：{report['finished_at']}", "",
             "工具命中需要核对适用条件；error 表示未完成。结果仅覆盖本轮扫描范围。", "",
             "| 检查 | 状态 | 命中数 |", "| --- | --- | --- |"]
    lines.extend(f'| {name} | {check["status"]} | {len(check["findings"])} |' for name, check in checks.items())
    (directory / "report.md").write_text("\n".join(lines) + "\n")
    print(directory / "report.json")
    if any(c["status"] == "error" for c in checks.values()):
        return 2
    return int(any(c["status"] == "findings" for c in checks.values()))


if __name__ == "__main__":
    sys.exit(main())
