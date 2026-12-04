"""入库确认: verified full-file deliveries become durable landings the drive can show."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.consumer_downloader import _file_verified_report, report_payload
from app.agent.library_path import TargetFolderError, file_into_library, normalize_target_folder
from app.api.routes.desktop import (
    DesktopDispatchRequest,
    get_desktop_file_landing,
    list_desktop_files,
)
from app.models.file import FileManifestORM, ProviderInventoryORM
from app.models.landing import FileLandingORM
from app.models.node import NodeORM
from app.models.transfer import TransferReportCreate, TransferRequestCreate, TransferRequestORM
from app.repositories.landing_repo import FileLandingRepository
from app.repositories.transfer_repo import TransferRequestRepository
from app.services.transfer_service import TransferService

CONTENT_HASH = "sha256:" + "c" * 64
NAS_ID = "fs-cn-synology-sa6400"


# --- target folder validation -------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("  /  ", None),
        ("影视/2026", "影视/2026"),
        ("影视\\2026\\", "影视/2026"),
        ("a//b/ c ", "a/b/c"),
    ],
)
def test_target_folder_normalizes_safe_values(raw, expected) -> None:
    assert normalize_target_folder(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["../etc", "a/../b", "/volume1/x", "~/x", "a/./b", ".cas", "a/.hidden", "@eaDir", "#recycle/x", "a:b", "con", "x\x00y", "trail.", "a/" * 9],
)
def test_target_folder_rejects_unsafe_values(raw) -> None:
    with pytest.raises(TargetFolderError):
        normalize_target_folder(raw)


def test_request_and_dispatch_models_reject_traversal() -> None:
    with pytest.raises(ValidationError):
        TransferRequestCreate(consumer_id=NAS_ID, content_hash=CONTENT_HASH, target_folder="../x")
    with pytest.raises(ValidationError):
        DesktopDispatchRequest(content_hash=CONTENT_HASH, target_folder="/abs")
    assert DesktopDispatchRequest(content_hash=CONTENT_HASH, target_folder="影视\\").target_folder == "影视"


# --- consumer-side filing -------------------------------------------------------


def _verified_file(tmp_path: Path) -> Path:
    output = tmp_path / CONTENT_HASH.replace(":", "_")
    output.write_bytes(b"verified payload")
    return output


def test_file_into_library_hard_links_and_is_idempotent(tmp_path: Path) -> None:
    output = _verified_file(tmp_path)
    first = file_into_library(output, tmp_path, "电影.mkv", "影视/2026")
    assert first == str(tmp_path.resolve() / "library" / "影视" / "2026" / "电影.mkv")
    assert os.path.samefile(first, output)
    # A retried report must not create "电影 (1).mkv" for the same bytes.
    assert file_into_library(output, tmp_path, "电影.mkv", "影视/2026") == first


def test_file_into_library_never_overwrites_a_different_file(tmp_path: Path) -> None:
    output = _verified_file(tmp_path)
    folder = tmp_path / "library" / "docs"
    folder.mkdir(parents=True)
    (folder / "a.pdf").write_bytes(b"someone else's file")
    filed = file_into_library(output, tmp_path, "a.pdf", "docs")
    assert filed == str(folder.resolve() / "a (1).pdf")
    assert (folder / "a.pdf").read_bytes() == b"someone else's file"


def test_file_into_library_without_folder_is_a_no_op(tmp_path: Path) -> None:
    assert file_into_library(_verified_file(tmp_path), tmp_path, "a.bin", None) is None
    assert not (tmp_path / "library").exists()


def _success_report(output: Path, **overrides) -> dict:
    report = {
        "plan_id": "plan-1",
        "success": True,
        "output_path": str(output),
        "content_hash": CONTENT_HASH,
        "actual_hash": CONTENT_HASH,
        "full_hash_verified": True,
        "partial_range": False,
        "verification": "full_hash",
        "requested_offset": 0,
        "requested_length": 16,
        "total_bytes": 16,
    }
    report.update(overrides)
    return report


def test_downloader_files_verified_report_and_reports_library_path(tmp_path: Path) -> None:
    output = _verified_file(tmp_path)
    plan = {"file_name": "../报告.pdf", "target_folder": "文档"}
    report = _file_verified_report(plan, tmp_path, _success_report(output))
    # The original name is sanitized to its basename; the folder stays inside library/.
    assert report["library_path"] == str(tmp_path.resolve() / "library" / "文档" / "报告.pdf")
    metadata = json.loads(report_payload(report)["metadata_json"])
    assert metadata["library_path"] == report["library_path"]


@pytest.mark.parametrize(
    "overrides",
    [{"partial_range": True}, {"success": False}, {"verification": "length_only"}],
)
def test_downloader_does_not_file_unverified_or_partial_results(tmp_path: Path, overrides) -> None:
    output = _verified_file(tmp_path)
    plan = {"file_name": "a.bin", "target_folder": "x"}
    report = _file_verified_report(plan, tmp_path, _success_report(output, **overrides))
    assert "library_path" not in report
    assert not (tmp_path / "library").exists()


# --- control plane: landing record ---------------------------------------------


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        for table in (FileLandingORM, TransferRequestORM, FileManifestORM, ProviderInventoryORM, NodeORM):
            await connection.run_sync(table.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session
    await engine.dispose()


def _plan(**overrides):
    values = dict(
        plan_id="plan-1",
        request_id="req-1",
        consumer_id=NAS_ID,
        content_hash=CONTENT_HASH,
        requested_offset=0,
        requested_length=16,
        total_bytes=16,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _report(**metadata) -> TransferReportCreate:
    body = {
        "content_hash": CONTENT_HASH,
        "actual_hash": CONTENT_HASH,
        "full_hash_verified": True,
        "output_path": "/volume1/fognas/received/" + CONTENT_HASH.replace(":", "_"),
        "library_path": "/volume1/fognas/received/library/影视/电影.mkv",
    }
    body.update(metadata)
    return TransferReportCreate(
        plan_id="plan-1",
        participant_id=NAS_ID,
        bytes_transferred=16,
        success=True,
        metadata_json=json.dumps(body, ensure_ascii=False),
    )


def _service(db_session, roles: str = "storage,nas,consumer") -> TransferService:
    service = object.__new__(TransferService)
    service.request_repo = TransferRequestRepository(db_session)
    service.node_repo = SimpleNamespace(
        get_by_node_id=lambda node_id: _async(SimpleNamespace(node_id=node_id, role=None, roles=roles))
    )
    return service


async def _async(value):
    return value


async def _add_request(db_session, target_folder="影视") -> None:
    db_session.add(
        TransferRequestORM(
            request_id="req-1",
            consumer_id=NAS_ID,
            content_hash=CONTENT_HASH,
            requested_offset=0,
            requested_length=16,
            target_folder=target_folder,
            status="completed",
        )
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_verified_full_file_on_storage_node_lands(session) -> None:
    await _add_request(session)
    landed_at = datetime(2026, 12, 2, 12, 0, 0)
    await _service(session)._record_landing(_plan(), _report(), landed_at)
    rows = await FileLandingRepository(session).list_for_content(CONTENT_HASH)
    assert len(rows) == 1
    row = rows[0]
    assert (row.node_id, row.storage_node, row.size_bytes, row.verification) == (NAS_ID, True, 16, "full_hash")
    assert row.stored_path.endswith(CONTENT_HASH.replace(":", "_"))
    assert row.library_path.endswith("电影.mkv")
    assert row.target_folder == "影视"
    assert row.landed_at == landed_at

    # A replayed success report for the same plan records nothing new.
    await _service(session)._record_landing(_plan(), _report(), datetime.utcnow())
    assert len(await FileLandingRepository(session).list_for_content(CONTENT_HASH)) == 1


@pytest.mark.asyncio
async def test_partial_range_never_lands(session) -> None:
    await _add_request(session, target_folder=None)
    await _service(session)._record_landing(_plan(requested_length=8), _report(), datetime.utcnow())
    assert await FileLandingRepository(session).list_for_content(CONTENT_HASH) == []


@pytest.mark.asyncio
async def test_non_storage_consumer_lands_but_is_not_a_drive_copy(session) -> None:
    await _add_request(session, target_folder=None)
    await _service(session, roles="relay,provider")._record_landing(_plan(), _report(), datetime.utcnow())
    rows = await FileLandingRepository(session).list_for_content(CONTENT_HASH)
    assert [row.storage_node for row in rows] == [False]
    assert await FileLandingRepository(session).latest_storage_landings([CONTENT_HASH]) == {}


def test_reported_path_accepts_plain_absolute_paths() -> None:
    assert TransferService._reported_path("/volume1/fognas/a b.mkv") == "/volume1/fognas/a b.mkv"
    assert TransferService._reported_path("D:\\FogNAS\\a.mkv") == "D:\\FogNAS\\a.mkv"


@pytest.mark.parametrize(
    "bad",
    ["relative/path", "/a/../etc/passwd", "C:\\x\\..\\y", "C:x", "/x\n/y", 42, "/" + "a" * 2000],
)
@pytest.mark.asyncio
async def test_untrusted_reported_paths_are_dropped(session, bad) -> None:
    await _add_request(session, target_folder=None)
    await _service(session)._record_landing(
        _plan(), _report(output_path=bad, library_path=bad), datetime.utcnow()
    )
    row = (await FileLandingRepository(session).list_for_content(CONTENT_HASH))[0]
    assert row.stored_path is None and row.library_path is None


# --- drive API -----------------------------------------------------------------


async def _seed_drive(db_session) -> None:
    db_session.add_all(
        [
            NodeORM(node_id=NAS_ID, name="群晖 SA6400", ip_address="10.0.0.2", region="cn", role="nas", roles="storage,nas,consumer"),
            FileManifestORM(content_hash=CONTENT_HASH, size_bytes=16, file_name="电影.mkv"),
            FileManifestORM(content_hash="sha256:" + "d" * 64, size_bytes=8, file_name="未入库.zip"),
        ]
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_drive_lists_landed_location_and_landing_detail(session) -> None:
    await _seed_drive(session)
    await _add_request(session)
    await _service(session)._record_landing(_plan(), _report(), datetime(2026, 12, 2, 12, 0, 0))
    session.add(
        TransferRequestORM(request_id="req-2", consumer_id=NAS_ID, content_hash=CONTENT_HASH, status="planned")
    )
    await session.flush()
    admin = SimpleNamespace(subject="admin")

    files = {item.file_name: item for item in await list_desktop_files(q=None, limit=100, principal=admin, session=session)}
    landed = files["电影.mkv"]
    assert landed.landed and landed.available
    assert landed.stored_on_label == "群晖 SA6400"
    assert landed.landed_node_id == NAS_ID
    assert landed.landed_at == "2026-12-02T12:00:00Z"
    assert landed.library_path.endswith("电影.mkv")
    pending = files["未入库.zip"]
    assert not pending.landed and not pending.available and pending.landed_at is None

    detail = await get_desktop_file_landing(content_hash=CONTENT_HASH, principal=admin, session=session)
    assert detail.landed is True
    assert [(item.node_id, item.device_name, item.target_folder) for item in detail.landings] == [
        (NAS_ID, "群晖 SA6400", "影视")
    ]
    assert detail.pending_request_ids == ["req-2"]


@pytest.mark.asyncio
async def test_landing_detail_hides_unknown_files(session) -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await get_desktop_file_landing(
            content_hash="sha256:" + "e" * 64, principal=SimpleNamespace(subject="admin"), session=session
        )
    assert exc_info.value.status_code == 404


def test_multi_volume_account_placement_moves_atomically_and_routes_volumes(tmp_path: Path, monkeypatch) -> None:
    vol2 = tmp_path / "volume2" / "FogNAS"
    vol3 = tmp_path / "volume3" / "FogNAS"
    (vol2 / ".cas").mkdir(parents=True)
    (vol3 / ".cas").mkdir(parents=True)
    monkeypatch.setenv("VPSAGG_VOLUME_ROOTS", f"volume3={vol3},volume2={vol2}")
    monkeypatch.setenv("VPSAGG_DEFAULT_VOLUME", "volume3")
    monkeypatch.setenv("VPSAGG_DEFAULT_ACCOUNT", "FogMaly")
    monkeypatch.setenv("VPSAGG_VOLUME_RESERVE_BYTES", "0")

    # 1. Default volume placement even when target_folder is None (direct into FogMaly/)
    staged1 = vol3 / ".cas" / CONTENT_HASH.replace(":", "_")
    staged1.write_bytes(b"verified payload")
    plan1 = {"file_name": "番剧01.mkv", "target_folder": None, "requested_length": 16}
    report1 = _file_verified_report(plan1, vol3 / ".cas", _success_report(staged1))
    expected1 = vol3.resolve() / "FogMaly" / "番剧01.mkv"
    assert report1["library_path"] == str(expected1)
    assert report1["output_path"] == str(expected1)
    assert report1["target_volume"] == "volume3"
    assert expected1.read_bytes() == b"verified payload"
    assert not staged1.exists()  # Atomic move leaves no orphan .cas space leak

    # 2. Explicit volume2/FogMaly/动漫 routing
    staged2 = vol2 / ".cas" / CONTENT_HASH.replace(":", "_")
    staged2.write_bytes(b"anime episode 2")
    plan2 = {"file_name": "ep02.mkv", "target_folder": "volume2/FogMaly/动漫", "requested_length": 15}
    report2 = _file_verified_report(plan2, vol2 / ".cas", _success_report(staged2))
    expected2 = vol2.resolve() / "FogMaly" / "动漫" / "ep02.mkv"
    assert report2["library_path"] == str(expected2)
    assert report2["target_volume"] == "volume2"
    assert expected2.read_bytes() == b"anime episode 2"

    # 3. Non-overlapping collision dedup never overwrites an existing file
    staged3 = vol2 / ".cas" / ("sha256_" + "f" * 64)
    staged3.write_bytes(b"different ep02")
    report3 = _file_verified_report(plan2, vol2 / ".cas", _success_report(staged3))
    expected3 = vol2.resolve() / "FogMaly" / "动漫" / "ep02 (1).mkv"
    assert report3["library_path"] == str(expected3)
    assert expected2.read_bytes() == b"anime episode 2"
    assert expected3.read_bytes() == b"different ep02"


def test_desktop_upload_init_and_store_preserve_target_folder(tmp_path: Path) -> None:
    from app.api.routes.desktop import DesktopUploadInitRequest
    from app.services.desktop_upload_service import DesktopUploadStore

    req = DesktopUploadInitRequest(
        file_name="ep01.mkv",
        size_bytes=1024,
        content_hash=CONTENT_HASH,
        target_folder="volume2\\FogMaly\\动漫\\",
    )
    assert req.target_folder == "volume2/FogMaly/动漫"

    with pytest.raises(ValidationError):
        DesktopUploadInitRequest(
            file_name="ep01.mkv",
            size_bytes=1024,
            content_hash=CONTENT_HASH,
            target_folder="../etc",
        )

    store = DesktopUploadStore(root_dir=tmp_path)
    state = store.create_session(
        file_name=req.file_name,
        size_bytes=req.size_bytes,
        content_hash=req.content_hash,
        uploader_node_id="fs-win-fogmaly",
        target_node_id=NAS_ID,
        skip_storage_reservation=True,
        target_folder=req.target_folder,
    )
    reloaded = store.get_session(state.upload_id)
    assert reloaded.target_folder == "volume2/FogMaly/动漫"
