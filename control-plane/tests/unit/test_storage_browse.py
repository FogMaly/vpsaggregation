"""Read-only NAS tree browsing through the WebDAV connector."""
from __future__ import annotations

import base64
import unicodedata
import unittest
from types import SimpleNamespace

import httpx
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes.desktop import browse_desktop_storage
from app.core.principal import NodePrincipal
from app.models.node import NodeORM
from app.models.resource_pool import NodeCapabilityORM
from app.models.storage_connector import StorageConnectorCredentials, StorageConnectorORM
from app.services.storage_browse import (
    StorageBrowseForbiddenError,
    StorageBrowseNotFoundError,
    StorageBrowsePathError,
    StorageBrowseUpstreamError,
    browse_url,
    configured_volumes,
    enforce_account_scope,
    extract_account_scope,
    list_directory,
    normalize_browse_path,
    parse_propfind,
)
from app.services.storage_connector_data import StorageConnectorDataExecutor

PUBLIC_TEST_IP = "93.184.216.34"
VOLUMES = ["volume1", "volume2", "volume3"]


async def public_resolver(hostname: str, port: int) -> list[str]:
    return [PUBLIC_TEST_IP]


def webdav_connector(endpoint_url: str = "https://nas.test/", base_path: str = "fognas") -> StorageConnectorORM:
    return StorageConnectorORM(
        connector_id="storage_nas",
        name="NAS",
        kind="webdav",
        endpoint_url=endpoint_url,
        base_path=base_path,
        enabled=True,
        verify_tls=True,
        egress_allow_cidrs_json="[]",
        egress_allow_hostnames_json="[]",
        status="healthy",
    )


def multistatus(base: str, items: list[tuple[str, bool, int | None]]) -> bytes:
    parts = [
        '<?xml version="1.0" encoding="utf-8"?><ns0:multistatus xmlns:ns0="DAV:">',
        f"<ns0:response><ns0:href>{base}</ns0:href><ns0:propstat><ns0:prop>"
        "<ns0:resourcetype><ns0:collection/></ns0:resourcetype></ns0:prop>"
        "<ns0:status>HTTP/1.1 200 OK</ns0:status></ns0:propstat></ns0:response>",
    ]
    for href, is_dir, size in items:
        kind = "<ns0:collection/>" if is_dir else ""
        length = "" if size is None else f"<ns0:getcontentlength>{size}</ns0:getcontentlength>"
        parts.append(
            f"<ns0:response><ns0:href>{href}</ns0:href><ns0:propstat><ns0:prop>"
            f"<ns0:resourcetype>{kind}</ns0:resourcetype>{length}"
            "<ns0:getlastmodified>Wed, 02 Dec 2026 16:12:00 GMT</ns0:getlastmodified>"
            "</ns0:prop><ns0:status>HTTP/1.1 200 OK</ns0:status></ns0:propstat></ns0:response>"
        )
    parts.append("</ns0:multistatus>")
    return "".join(parts).encode()


class StorageBrowsePathTests(unittest.TestCase):
    def test_volumes_are_parsed_and_deduplicated(self) -> None:
        self.assertEqual(configured_volumes(" volume1,volume2 ,,volume2, bad/name ,volume3"), VOLUMES)

    def test_root_and_nested_paths_normalize(self) -> None:
        self.assertEqual(normalize_browse_path("", VOLUMES), [])
        self.assertEqual(normalize_browse_path("/volume3/FogMaly/影视/", VOLUMES), ["volume3", "FogMaly", "影视"])

    def test_traversal_hidden_and_unknown_volume_are_rejected(self) -> None:
        for bad in ("volume3/../etc", "volume3/.cas", "volume3/@eaDir", "volume3/a\x00b", "volume3\\..\\x"):
            with self.subTest(bad=bad), self.assertRaises(StorageBrowsePathError):
                normalize_browse_path(bad, VOLUMES)
        with self.assertRaises(StorageBrowseNotFoundError):
            normalize_browse_path("fognas", VOLUMES)

    def test_account_scope_extraction_and_enforcement(self) -> None:
        self.assertEqual(extract_account_scope("desktop,account:FogMaly,win"), "FogMaly")
        self.assertEqual(extract_account_scope("desktop", "FogMaly"), "FogMaly")
        self.assertIsNone(extract_account_scope("desktop", ""))
        enforce_account_scope(["volume3", "FogMaly", "影视"], "FogMaly")
        enforce_account_scope(["volume3", "fogmaly"], "FogMaly")
        with self.assertRaises(StorageBrowseForbiddenError):
            enforce_account_scope(["volume3", "OtherUser", "secret"], "FogMaly")

    def test_browse_url_preserves_proxy_prefix_but_strips_base_path(self) -> None:
        self.assertEqual(
            browse_url(webdav_connector("https://nas.test/", "fognas"), ["volume3", "FogMaly"]),
            "https://nas.test/volume3/FogMaly/",
        )
        self.assertEqual(
            browse_url(webdav_connector("https://nas.test/fognas", "fognas"), ["volume3"]),
            "https://nas.test/volume3/",
        )
        self.assertEqual(
            browse_url(webdav_connector("https://nas.test/_dav_proxy/fognas", "fognas"), ["volume2", "FogMaly"]),
            "https://nas.test/_dav_proxy/volume2/FogMaly/",
        )


class StorageBrowseParseTests(unittest.TestCase):
    def test_lists_children_hides_internal_and_sorts_dirs_first(self) -> None:
        body = multistatus(
            "/volume3/",
            [
                ("/volume3/.cas/", True, None),
                ("/volume3/%40eaDir/", True, None),
                ("/volume3/zeta.bin", False, 42),
                ("/volume3/FogMaly/", True, None),
                ("/volume3/Alpha%20Film.mkv", False, 7),
            ],
        )
        entries = parse_propfind(body, "/volume3/")
        self.assertEqual([e.name for e in entries], ["FogMaly", "Alpha Film.mkv", "zeta.bin"])
        self.assertTrue(entries[0].is_dir)
        self.assertEqual(entries[1].size_bytes, 7)
        self.assertEqual(entries[1].modified_at.isoformat(), "2026-12-02T16:12:00+00:00")

    def test_entity_payload_is_rejected_across_utf16_and_padded_comments(self) -> None:
        ascii_xxe = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>'
        utf16_xxe = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY a "b">]><x/>'.encode("utf-16")
        padded_xxe = (b'<?xml version="1.0"?>' + (b"<!--" + b"A" * 5000 + b"-->") + b'<!DOCTYPE x><x/>')
        for payload in (ascii_xxe, utf16_xxe, padded_xxe):
            with self.subTest(size=len(payload)), self.assertRaises(StorageBrowseUpstreamError):
                parse_propfind(payload, "/volume3/")

    def test_merges_multiple_200_propstat_blocks_and_handles_nfd_and_hash_names(self) -> None:
        nfd_name = unicodedata.normalize("NFD", "Cafe\u0301 #1.txt")
        body = (
            '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">'
            "<d:response><d:href>/volume3/FogMaly/</d:href>"
            "<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            f"<d:response><d:href>/volume3/FogMaly/{nfd_name}</d:href>"
            "<d:propstat><d:prop><d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
            "<d:propstat><d:prop><d:getcontentlength>1234</d:getcontentlength>"
            "<d:getlastmodified>Wed, 02 Dec 2026 16:12:00 GMT</d:getlastmodified></d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            "</d:multistatus>"
        ).encode("utf-8")
        entries = parse_propfind(body, "/volume3/FogMaly/")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, unicodedata.normalize("NFC", nfd_name))
        self.assertEqual(entries[0].size_bytes, 1234)
        self.assertIsNotNone(entries[0].modified_at)


class StorageBrowseListTests(unittest.IsolatedAsyncioTestCase):
    async def test_propfind_uses_connector_credentials_and_depth_one(self) -> None:
        seen: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.update(method=request.method, path=request.url.raw_path.decode(), depth=request.headers.get("Depth"),
                        auth=request.headers.get("Authorization"))
            return httpx.Response(207, content=multistatus("/volume3/FogMaly/", [
                ("/volume3/FogMaly/%E5%BD%B1%E8%A7%86/", True, None),
            ]))

        executor = StorageConnectorDataExecutor(transport=httpx.MockTransport(handler), resolver=public_resolver)
        credentials = StorageConnectorCredentials(username="nas-ingest", password="s3cret")
        entries = await list_directory(executor, webdav_connector(), credentials, ["volume3", "FogMaly"])

        self.assertEqual([e.name for e in entries], ["影视"])
        self.assertEqual(seen["method"], "PROPFIND")
        self.assertEqual(seen["path"], "/volume3/FogMaly/")
        self.assertEqual(seen["depth"], "1")
        self.assertEqual(seen["auth"], "Basic " + base64.b64encode(b"nas-ingest:s3cret").decode())

    async def test_account_scope_filters_volume_listing_and_blocks_other_accounts(self) -> None:
        body = multistatus("/volume3/", [
            ("/volume3/FogMaly/", True, None),
            ("/volume3/Alice/", True, None),
        ])
        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(lambda request: httpx.Response(207, content=body)),
            resolver=public_resolver,
        )
        entries = await list_directory(
            executor, webdav_connector(), StorageConnectorCredentials(), ["volume3"], allowed_account="FogMaly"
        )
        self.assertEqual([e.name for e in entries], ["FogMaly"])
        with self.assertRaises(StorageBrowseForbiddenError):
            await list_directory(
                executor, webdav_connector(), StorageConnectorCredentials(), ["volume3", "Alice"], allowed_account="FogMaly"
            )

    async def test_missing_folder_maps_to_not_found(self) -> None:
        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(lambda request: httpx.Response(404)), resolver=public_resolver
        )
        with self.assertRaises(StorageBrowseNotFoundError):
            await list_directory(executor, webdav_connector(), StorageConnectorCredentials(), ["volume2", "nope"])

    async def test_disabled_connector_is_refused_before_any_request(self) -> None:
        connector = webdav_connector()
        connector.enabled = False
        executor = StorageConnectorDataExecutor(
            transport=httpx.MockTransport(lambda request: self.fail("no request expected")), resolver=public_resolver
        )
        with self.assertRaises(StorageBrowseUpstreamError):
            await list_directory(executor, connector, StorageConnectorCredentials(), ["volume1"])


class StorageBrowseRouteAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            for table in (NodeORM, NodeCapabilityORM):
                await conn.run_sync(table.__table__.create)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_provider_vps_is_blocked_and_user_device_gets_volume_capacities(self) -> None:
        async with self.factory() as session:
            session.add_all([
                NodeORM(
                    node_id="fs-us-sad-33",
                    name="US Relay",
                    ip_address="1.2.3.4",
                    region="us",
                    role="provider",
                    roles="relay,provider",
                ),
                NodeORM(
                    node_id="fs-win-fogmaly",
                    name="Desktop PC",
                    ip_address="10.0.0.5",
                    region="cn",
                    role="consumer",
                    roles="consumer",
                    tags="desktop,account:FogMaly",
                ),
                NodeORM(
                    node_id="fs-cn-synology-sa6400",
                    name="SA6400",
                    ip_address="10.0.0.2",
                    region="cn",
                    role="nas",
                    roles="storage,nas,consumer",
                ),
                NodeCapabilityORM(
                    node_id="fs-cn-synology-sa6400",
                    capability_type="storage",
                    capability_key="volume3",
                    capacity_value=42000.0,
                    available_value=13000.0,
                    unit="GiB",
                    enabled=True,
                ),
            ])
            await session.flush()

            vps_principal = NodePrincipal(node_id="fs-us-sad-33", auth_method="node_token")
            with self.assertRaises(HTTPException) as ctx:
                await browse_desktop_storage(path="", principal=vps_principal, session=session)
            self.assertEqual(ctx.exception.status_code, 403)

            user_principal = NodePrincipal(node_id="fs-win-fogmaly", auth_method="node_token")
            listing = await browse_desktop_storage(path="", principal=user_principal, session=session)
            vol3 = next(e for e in listing.entries if e.name == "volume3")
            self.assertEqual(vol3.capacity_total_bytes, 42000 * (1024**3))
            self.assertEqual(vol3.capacity_available_bytes, 13000 * (1024**3))

            with self.assertRaises(HTTPException) as ctx2:
                await browse_desktop_storage(path="volume3/Alice", principal=user_principal, session=session)
            self.assertEqual(ctx2.exception.status_code, 403)

            admin = SimpleNamespace(subject="admin")
            admin_listing = await browse_desktop_storage(path="", principal=admin, session=session)
            self.assertEqual([e.name for e in admin_listing.entries], ["volume1", "volume2", "volume3"])


if __name__ == "__main__":
    unittest.main()
