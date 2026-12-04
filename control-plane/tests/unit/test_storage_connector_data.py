"""Data-body acceptance tests for WebDAV and S3 connectors."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.models.storage_connector import StorageConnectorCredentials, StorageConnectorORM
from app.services.storage_connector_data import (
    StorageConnectorDataConfigurationError,
    StorageConnectorDataExecutor,
    StorageConnectorDataIntegrityError,
    StorageConnectorDataResponseError,
    connector_object_url,
)
from app.services.storage_connector_probe import (
    StorageConnectorAuthenticationError,
    StorageConnectorEgressDeniedError,
    StorageConnectorUpstreamError,
)


PUBLIC_TEST_IP = "93.184.216.34"


async def public_resolver(hostname: str, port: int) -> list[str]:
    return [PUBLIC_TEST_IP]


def connector(kind: str) -> StorageConnectorORM:
    return StorageConnectorORM(
        connector_id=f"storage_{kind}",
        name=f"Test {kind}",
        kind=kind,
        endpoint_url=f"https://{kind}.test/gateway",
        bucket="bucket-a" if kind == "s3" else None,
        base_path="archive",
        region="eu-west-2",
        enabled=True,
        verify_tls=True,
        egress_allow_cidrs_json="[]",
        egress_allow_hostnames_json="[]",
        status="healthy",
    )


class StorageConnectorDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_webdav_put_and_resumable_get_are_streamed_and_verified(self) -> None:
        payload = (b"webdav-body-" * 1024) + b"end"
        observed: list[dict[str, object]] = []
        object_present = False

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal object_present
            observed.append(
                {
                    "method": request.method,
                    "host": request.headers.get("Host"),
                    "authorization": request.headers.get("Authorization"),
                    "range": request.headers.get("Range"),
                    "path": request.url.path,
                    "sni": request.extensions.get("sni_hostname"),
                }
            )
            if request.method == "PUT":
                self.assertEqual(await request.aread(), payload)
                object_present = True
                return httpx.Response(201)
            if request.method == "GET":
                self.assertTrue(object_present)
                start = int(request.headers["Range"].removeprefix("bytes=").removesuffix("-"))
                body = payload[start:]
                return httpx.Response(
                    206,
                    headers={
                        "Content-Length": str(len(body)),
                        "Content-Range": f"bytes {start}-{len(payload) - 1}/{len(payload)}",
                    },
                    content=body,
                )
            if request.method == "DELETE":
                self.assertTrue(object_present)
                object_present = False
                return httpx.Response(204)
            if request.method == "HEAD":
                return httpx.Response(200 if object_present else 404)
            return httpx.Response(500)

        credentials = StorageConnectorCredentials(username="nas", password="dav-secret")
        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.bin"
            destination = root / "destination.bin"
            source.write_bytes(payload)
            destination.with_name("destination.bin.part").write_bytes(payload[:777])
            put = await executor.put(connector("webdav"), credentials, "acceptance.bin", source)
            get = await executor.get(
                connector("webdav"),
                credentials,
                "acceptance.bin",
                destination,
                expected_size=len(payload),
                expected_sha256=hashlib.sha256(payload).hexdigest(),
            )
            await executor.delete(
                connector("webdav"),
                credentials,
                "acceptance.bin",
                require_existing=True,
                verify_missing=True,
            )
            self.assertEqual(destination.read_bytes(), payload)

        self.assertEqual(put.bytes_transferred, len(payload))
        self.assertEqual(get.resumed_from_bytes, 777)
        self.assertEqual(get.bytes_transferred, len(payload) - 777)
        self.assertEqual(get.evidence_mode, "mock")
        self.assertEqual(
            [item["method"] for item in observed],
            ["PUT", "GET", "DELETE", "HEAD"],
        )
        self.assertTrue(all(item["host"] == "webdav.test" for item in observed))
        self.assertTrue(all(item["sni"] == "webdav.test" for item in observed))
        self.assertTrue(all(str(item["authorization"]).startswith("Basic ") for item in observed))
        self.assertEqual(observed[1]["range"], "bytes=777-")
        self.assertEqual(observed[0]["path"], "/gateway/archive/acceptance.bin")
        self.assertNotIn("dav-secret", json.dumps(get.as_dict()))

    async def test_s3_get_put_use_method_specific_sigv4_without_secret_evidence(self) -> None:
        payload = b"s3-body" * 2048
        observed: list[httpx.Request] = []
        object_present = False

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal object_present
            observed.append(request)
            if request.method == "PUT":
                self.assertEqual(await request.aread(), payload)
                object_present = True
                return httpx.Response(200)
            if request.method == "GET":
                self.assertTrue(object_present)
                return httpx.Response(
                    200,
                    headers={"Content-Length": str(len(payload))},
                    content=payload,
                )
            if request.method == "DELETE":
                self.assertTrue(object_present)
                object_present = False
                return httpx.Response(204)
            if request.method == "HEAD":
                return httpx.Response(200 if object_present else 404)
            return httpx.Response(500)

        fixed_now = datetime(2026, 7, 19, 10, 11, 12, tzinfo=timezone.utc)
        credentials = StorageConnectorCredentials(
            access_key_id="AKIDEXAMPLE",
            secret_access_key="secret-example",
            session_token="session-example",
        )
        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            now=lambda: fixed_now,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            destination = Path(directory) / "destination.bin"
            source.write_bytes(payload)
            put = await executor.put(connector("s3"), credentials, "safe/object.bin", source)
            get = await executor.get(
                connector("s3"),
                credentials,
                "safe/object.bin",
                destination,
                expected_size=len(payload),
                expected_sha256=f"sha256:{hashlib.sha256(payload).hexdigest()}",
            )
            await executor.delete(
                connector("s3"),
                credentials,
                "safe/object.bin",
                require_existing=True,
                verify_missing=True,
            )

        self.assertEqual(
            [request.method for request in observed],
            ["PUT", "GET", "DELETE", "HEAD"],
        )
        self.assertTrue(all(request.url.path == "/gateway/archive/bucket-a/safe/object.bin" for request in observed))
        self.assertTrue(all(request.headers["Authorization"].startswith("AWS4-HMAC-SHA256 ") for request in observed))
        self.assertEqual(
            observed[0].headers["X-Amz-Content-Sha256"],
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertEqual(observed[1].headers["X-Amz-Content-Sha256"], hashlib.sha256(b"").hexdigest())
        self.assertNotEqual(observed[0].headers["Authorization"], observed[1].headers["Authorization"])
        evidence = json.dumps({"put": put.as_dict(), "get": get.as_dict()})
        self.assertNotIn("AKIDEXAMPLE", evidence)
        self.assertNotIn("secret-example", evidence)
        self.assertNotIn("session-example", evidence)

    async def test_redirect_is_rejected_without_following_location(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(307, headers={"Location": "https://attacker.invalid/body"})

        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            source.write_bytes(b"secret-body")
            with self.assertRaises(StorageConnectorUpstreamError):
                await executor.put(
                    connector("webdav"),
                    StorageConnectorCredentials(),
                    "safe.bin",
                    source,
                )
        self.assertEqual(calls, 1)

    async def test_body_executor_pins_one_dns_answer_and_rejects_mixed_rebinding_set(self) -> None:
        payload = b"dns-pinning"
        resolver_calls = 0
        observed_urls: list[str] = []

        async def rebinding_resolver(hostname: str, port: int) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return [PUBLIC_TEST_IP] if resolver_calls == 1 else ["127.0.0.1"]

        async def handler(request: httpx.Request) -> httpx.Response:
            observed_urls.append(str(request.url))
            await request.aread()
            return httpx.Response(201)

        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=rebinding_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            source.write_bytes(payload)
            await executor.put(
                connector("webdav"),
                StorageConnectorCredentials(),
                "safe.bin",
                source,
            )
        self.assertEqual(resolver_calls, 1)
        self.assertEqual(observed_urls, [f"https://{PUBLIC_TEST_IP}/gateway/archive/safe.bin"])

        transport_calls = 0

        async def mixed_resolver(hostname: str, port: int) -> list[str]:
            return [PUBLIC_TEST_IP, "127.0.0.1"]

        def unreachable_handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(201)

        blocked = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(unreachable_handler),
            resolver=mixed_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            source.write_bytes(payload)
            with self.assertRaises(StorageConnectorEgressDeniedError):
                await blocked.put(
                    connector("webdav"),
                    StorageConnectorCredentials(),
                    "safe.bin",
                    source,
                )
        self.assertEqual(transport_calls, 0)

    async def test_body_permission_failure_is_normalized_without_secret_text(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, content=b"dav-secret upstream diagnostic")

        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            source.write_bytes(b"permission-check")
            with self.assertRaises(StorageConnectorAuthenticationError) as raised:
                await executor.put(
                    connector("webdav"),
                    StorageConnectorCredentials(username="nas", password="dav-secret"),
                    "safe.bin",
                    source,
                )
        self.assertNotIn("dav-secret", str(raised.exception))

    async def test_integrity_failure_removes_partial_output(self) -> None:
        payload = b"wrong-content"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(payload))},
                content=payload,
            )

        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with TemporaryDirectory() as directory:
            destination = Path(directory) / "destination.bin"
            with self.assertRaises(StorageConnectorDataIntegrityError):
                await executor.get(
                    connector("webdav"),
                    StorageConnectorCredentials(),
                    "safe.bin",
                    destination,
                    expected_size=len(payload),
                    expected_sha256=hashlib.sha256(b"other-content").hexdigest(),
                )
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("destination.bin.part").exists())

    async def test_strict_delete_requires_permission_and_absence_readback(self) -> None:
        observed: list[str] = []
        deleted = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal deleted
            observed.append(request.method)
            if request.method == "DELETE":
                deleted = True
                return httpx.Response(204)
            if request.method == "HEAD":
                return httpx.Response(404 if deleted else 200)
            return httpx.Response(500)

        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        await executor.delete(
            connector("webdav"),
            StorageConnectorCredentials(username="nas", password="dav-secret"),
            "safe.bin",
            require_existing=True,
            verify_missing=True,
        )
        self.assertEqual(observed, ["DELETE", "HEAD"])

        missing = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(404)
            ),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with self.assertRaises(StorageConnectorUpstreamError):
            await missing.delete(
                connector("webdav"),
                StorageConnectorCredentials(),
                "missing.bin",
                require_existing=True,
            )

        still_present = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    204 if request.method == "DELETE" else 200
                )
            ),
            resolver=public_resolver,
            evidence_mode="mock",
        )
        with self.assertRaises(StorageConnectorDataResponseError):
            await still_present.delete(
                connector("webdav"),
                StorageConnectorCredentials(),
                "undeleted.bin",
                require_existing=True,
                verify_missing=True,
            )

    def test_real_mode_rejects_mock_and_placeholder_and_keys_are_canonical(self) -> None:
        with self.assertRaises(StorageConnectorDataConfigurationError):
            StorageConnectorDataExecutor(
                transport=httpx.MockTransport(lambda request: httpx.Response(200)),
                evidence_mode="real",
            )
        with self.assertRaises(StorageConnectorDataConfigurationError):
            StorageConnectorDataExecutor(
                resolver=public_resolver,
                evidence_mode="real",
            )

        executor = StorageConnectorDataExecutor(evidence_mode="real")
        with self.assertRaises(StorageConnectorDataConfigurationError):
            executor._validate_connector(connector("webdav"))

        plaintext = connector("webdav")
        plaintext.endpoint_url = "http://nas.example.net/storage"
        with self.assertRaises(StorageConnectorDataConfigurationError):
            executor._validate_connector(plaintext)

        unverified = connector("webdav")
        unverified.endpoint_url = "https://nas.example.net/storage"
        unverified.verify_tls = False
        with self.assertRaises(StorageConnectorDataConfigurationError):
            executor._validate_connector(unverified)

        encrypted = connector("webdav")
        encrypted.endpoint_url = "https://nas.example.net/storage"
        executor._validate_connector(encrypted)
        with self.assertRaises(StorageConnectorDataConfigurationError):
            connector_object_url(connector("webdav"), "../secret")
        with self.assertRaises(StorageConnectorDataConfigurationError):
            connector_object_url(connector("webdav"), "%2e%2e/secret")

    def test_acceptance_cli_requires_mode_and_emits_only_redacted_evidence_fields(self) -> None:
        root = Path(__file__).resolve().parents[2]
        script = root / "scripts" / "verify_storage_connector_data.py"
        missing_mode = subprocess.run(
            [sys.executable, str(script), "--connector-id", "missing"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing_mode.returncode, 2)
        self.assertIn("--real", missing_mode.stderr)
        self.assertIn("--local", missing_mode.stderr)

        unsafe_real = subprocess.run(
            [
                sys.executable,
                str(script),
                "--connector-id",
                "missing",
                "--real",
                "--keep-object",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(unsafe_real.returncode, 2)
        self.assertIn("requires DELETE permission verification", unsafe_real.stderr)

        env = {
            **os.environ,
            "CP_ENVIRONMENT": "test",
            "CP_DB_URL": "sqlite+aiosqlite:///:memory:",
        }
        failed = subprocess.run(
            [sys.executable, str(script), "--connector-id", "missing", "--local"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(failed.stderr, "")
        evidence = json.loads(failed.stdout)
        self.assertEqual(
            set(evidence),
            {"connector_id", "kind", "bytes", "sha256", "duration_ms", "result", "evidence_mode"},
        )
        self.assertEqual(evidence["evidence_mode"], "local")
        self.assertTrue(evidence["result"].startswith("failed:"))


if __name__ == "__main__":
    unittest.main()
