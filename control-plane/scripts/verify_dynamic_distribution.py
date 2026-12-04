#!/usr/bin/env python3
"""Generate on an enrolled controller-side source, dispatch twice, verify receipts.

Requires an existing MFA owner session in a protected file and explicitly named
candidate participants. Does not enroll nodes, fetch their credentials, change
global scheduling, or execute remote shell commands.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import time
import urllib.error
import urllib.parse
import urllib.request


class VerificationError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def run(args):
    parsed = urllib.parse.urlsplit(args.control_url)
    if (
        (
            parsed.scheme != "https"
            and not (
                parsed.scheme == "http"
                and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
            )
        )
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise VerificationError(
            "control URL must be verified HTTPS (loopback allowed for labs)"
        )
    base = args.control_url.rstrip("/")
    if not base.endswith("/api"):
        base += "/api"
    fd = os.open(args.owner_token_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r") as f:
        mode = os.fstat(f.fileno())
        if not stat.S_ISREG(mode.st_mode) or mode.st_mode & 0o077:
            raise VerificationError(
                "owner session file must be a private regular file, mode 0600"
            )
        token = f.read(8193).strip()
    if not token or len(token) > 8192 or any(ord(c) <= 32 for c in token):
        raise VerificationError("invalid owner session file")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def api(method, path, payload=None, approval=None):
        headers = {"Authorization": "Bearer " + token}
        if approval:
            headers["X-Approval-ID"] = approval
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        try:
            with opener.open(
                urllib.request.Request(
                    base + path, data=data, headers=headers, method=method
                ),
                timeout=20,
            ) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise VerificationError(
                f'{method} {path.split("?")[0]} returned HTTP {exc.code}'
            ) from None

    session = api("GET", "/auth/session")
    if (
        not session.get("mfa")
        or not session.get("step_up")
        or not session.get("is_owner")
    ):
        raise VerificationError(
            "a current MFA owner session is required for exact content grants"
        )
    # Preflight the installed API before generating any source content or grants.
    origin = base[:-4]
    with opener.open(origin + "/openapi.json", timeout=20) as response:
        schema = json.load(response)
    if "/api/distributions" not in schema.get("paths", {}):
        raise VerificationError(
            "installed control plane does not support distribution tasks"
        )
    root = args.source_root
    if (
        not root.is_absolute()
        or not root.is_dir()
        or root.is_symlink()
        or root.resolve() != root
    ):
        raise VerificationError(
            "source root must be an existing canonical managed export directory"
        )
    candidates = sorted(set(args.candidate))
    if len(candidates) < 2 or set(candidates) & {args.source_node_id, args.consumer_id}:
        raise VerificationError(
            "name at least two candidate VPS nodes distinct from source and NAS"
        )
    for node_id in [args.source_node_id, args.consumer_id, *candidates]:
        if (
            not node_id
            or len(node_id) > 64
            or any(
                c
                not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:@-"
                for c in node_id
            )
        ):
            raise VerificationError("invalid node ID")
    if not 1 <= args.size_mib <= 32:
        raise VerificationError("size must be 1-32 MiB")
    run_id = "distribution-" + secrets.token_hex(12)
    evidence = {
        "run_id": run_id,
        "scope": "real_registered_nodes_receipt_verification",
        "runs": [],
    }

    def save():
        descriptor = os.open(
            args.evidence, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "w") as f:
            json.dump(evidence, f, indent=2)
            f.flush()
            os.fsync(f.fileno())

    def wait(label, fn):
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(2)
        raise VerificationError("timed out: " + label)

    previous = None
    try:
        for iteration in range(2):
            source = root / f"{run_id}-{iteration}.bin"
            digest = hashlib.sha256()
            with source.open("xb") as f:
                os.fchmod(f.fileno(), 0o644)
                for _ in range(args.size_mib):
                    block = os.urandom(1024 * 1024)
                    digest.update(block)
                    f.write(block)
                f.flush()
                os.fsync(f.fileno())
            content = "sha256:" + digest.hexdigest()
            size = args.size_mib * 1024 * 1024
            item = {
                "source_file": str(source),
                "content_hash": content,
                "size_bytes": size,
                "status": "source_prepared",
            }
            evidence["runs"].append(item)
            save()
            wait(
                "source inventory",
                lambda: any(
                    x["content_hash"] == content and x["status"] == "available"
                    for x in api("GET", f"/providers/{args.source_node_id}/inventory")
                ),
            )
            manifest = api("GET", f"/files/{content}/manifest")
            if (
                manifest["created_by"] != args.source_node_id
                or manifest["size_bytes"] != size
            ):
                raise VerificationError(
                    "source identity or size does not match generated object"
                )
            for node_id in [*candidates, args.consumer_id]:
                approval = api(
                    "POST",
                    "/iam/approvals",
                    {
                        "action": "file_manifest.access.grant",
                        "resource_type": "file_manifest",
                        "resource_id": content,
                        "payload": {
                            "content_hash": content,
                            "consumer_id": node_id,
                            "trust_domain": manifest["trust_domain"],
                        },
                        "reason": "Bounded controller to VPS to NAS acceptance",
                        "idempotency_key": f"{run_id}-{iteration}-{node_id}",
                        "expires_in_seconds": 900,
                    },
                )
                approval_id = approval.get("approval_id")
                if not approval_id:
                    raise VerificationError("owner approval did not return an ID")
                api(
                    "POST",
                    f"/files/{content}/access/grants",
                    {"consumer_id": node_id},
                    approval_id,
                )
            task = api(
                "POST",
                "/distributions",
                {
                    "source_node_id": args.source_node_id,
                    "consumer_id": args.consumer_id,
                    "content_hash": content,
                    "idempotency_key": f"{run_id}-{iteration}",
                    "exclude_node_ids": [] if previous is None else [previous],
                },
            )
            if (
                task["primary_node_id"] not in candidates
                or task["primary_node_id"] == previous
            ):
                raise VerificationError("unexpected primary selection")
            item.update(
                task_id=task["task_id"],
                primary_node_id=task["primary_node_id"],
                status=task["status"],
            )
            save()

            def finished():
                current = api("GET", "/distributions/" + task["task_id"])
                if current["status"] == "failed":
                    raise VerificationError(
                        "distribution failed: " + str(current.get("error_code"))
                    )
                return current if current["status"] == "completed" else None

            wait("NAS verified completion", finished)
            item["hops"] = []
            for key, sender in [
                ("seed_request_id", args.source_node_id),
                ("delivery_request_id", task["primary_node_id"]),
            ]:
                plans = api("GET", "/transfers/requests/" + task[key] + "/plans")
                completed = [p for p in plans if p["status"] == "completed"]
                if len(completed) != 1:
                    raise VerificationError("missing unique completed hop")
                plan = completed[0]
                chunks = api("GET", "/transfers/plans/" + plan["plan_id"] + "/chunks")
                if {x["provider_id"] for x in chunks} != {sender}:
                    raise VerificationError("hop used an unexpected sender")
                reports = api("GET", "/transfers/plans/" + plan["plan_id"] + "/reports")
                valid = False
                for report in reports:
                    metadata = json.loads(report.get("metadata_json") or "{}")
                    if (
                        report["success"]
                        and report["bytes_transferred"] == size
                        and metadata.get("full_hash_verified") is True
                        and metadata.get("actual_hash") == content
                    ):
                        valid = True
                if not valid:
                    raise VerificationError("missing full hash receipt")
                item["hops"].append(
                    {
                        "plan_id": plan["plan_id"],
                        "sender": sender,
                        "bytes": size,
                        "full_hash_verified": True,
                    }
                )
            item["status"] = "completed"
            previous = task["primary_node_id"]
            save()
        evidence["success"] = True
        evidence["changed_primary"] = True
        save()
        return evidence
    except Exception:
        evidence["success"] = False
        save()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--owner-token-file", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-node-id", required=True)
    parser.add_argument("--consumer-id", required=True)
    parser.add_argument("--candidate", action="append", required=True)
    parser.add_argument("--size-mib", type=int, default=32)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    if args.timeout < 1 or args.timeout > 3600:
        parser.error("timeout must be 1-3600 seconds")
    if args.evidence.exists():
        parser.error("evidence path must not already exist")
    try:
        result = run(args)
        print(
            json.dumps(
                {
                    "success": result["success"],
                    "changed_primary": True,
                    "evidence": str(args.evidence),
                }
            )
        )
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "success": False,
                    "error": (
                        str(exc)
                        if isinstance(exc, VerificationError)
                        else type(exc).__name__
                    ),
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
