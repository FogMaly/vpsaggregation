#!/usr/bin/env python3
"""Sign an enterprise evidence manifest without exposing the signing key."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
from typing import Sequence

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from validate_enterprise_evidence import IDENTIFIER, canonical_payload


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--key-id", required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not IDENTIFIER.fullmatch(args.key_id):
        raise SystemExit("key-id must be a bounded identifier")
    mode = args.private_key.stat().st_mode & 0o777
    if mode & 0o077:
        raise SystemExit("private key must not be readable by group or others")
    password = os.environ.get("VPSAGG_EVIDENCE_KEY_PASSWORD")
    key = serialization.load_pem_private_key(
        args.private_key.read_bytes(),
        password=password.encode() if password else None,
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("private key must be Ed25519")
    bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict):
        raise SystemExit("bundle root must be an object")
    signature = key.sign(canonical_payload(bundle))
    bundle["signature"] = {
        "algorithm": "ed25519",
        "key_id": args.key_id,
        "value": base64.b64encode(signature).decode("ascii"),
    }
    args.bundle.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
