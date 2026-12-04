from __future__ import annotations

import pytest

from app.services.transfer_planner import MIB, SizeAwareTransferPlanner, TransferProvider


def providers(count: int, *, supports_range: bool = True) -> list[TransferProvider]:
    return [TransferProvider(f"provider-{index}", supports_range=supports_range) for index in range(count)]


def test_small_transfer_stays_single_and_unchunked() -> None:
    plan = SizeAwareTransferPlanner().plan(file_size=2 * MIB, providers=providers(3))

    assert plan.strategy == "single_provider"
    assert plan.parallelism == 1
    assert len(plan.providers) == 1
    assert [(chunk.offset, chunk.length) for chunk in plan.chunks] == [(0, 2 * MIB)]


@pytest.mark.parametrize("file_size", [2 * MIB, 8 * MIB])
def test_small_single_primary_plan_retains_explicit_fallbacks(
    file_size: int,
) -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=file_size,
        providers=providers(3),
        primary_provider_limit=1,
    )

    assert plan.strategy == "single_provider"
    assert [provider.provider_id for provider in plan.providers] == [
        "provider-0",
        "provider-1",
        "provider-2",
    ]
    assert plan.chunks[0].provider_id == "provider-0"
    assert plan.chunks[0].alternate_provider_ids == (
        "provider-1",
        "provider-2",
    )


def test_medium_transfer_is_resumable_on_one_provider() -> None:
    plan = SizeAwareTransferPlanner().plan(file_size=20 * MIB, providers=providers(3))

    assert plan.strategy == "single_provider_range"
    assert len(plan.providers) == 1
    assert len(plan.chunks) == 5
    assert all(chunk.provider_id == "provider-0" for chunk in plan.chunks)
    assert sum(chunk.length for chunk in plan.chunks) == 20 * MIB


def test_large_transfer_is_distributed_with_alternates() -> None:
    plan = SizeAwareTransferPlanner().plan(file_size=256 * MIB, providers=providers(3))

    assert plan.strategy == "multi_provider_range"
    assert plan.parallelism == 4
    assert len(plan.chunks) == 32
    assert {chunk.provider_id for chunk in plan.chunks} == {"provider-0", "provider-1", "provider-2"}
    assert all(len(chunk.alternate_provider_ids) == 2 for chunk in plan.chunks)
    assert plan.chunks[-1].end_offset == 256 * MIB


def test_large_transfer_can_keep_one_primary_and_fallback_only_providers() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=1024 * MIB,
        providers=providers(3),
        primary_provider_limit=1,
    )

    assert plan.strategy == "single_provider_range"
    assert [provider.provider_id for provider in plan.providers] == [
        "provider-0",
        "provider-1",
        "provider-2",
    ]
    assert {chunk.provider_id for chunk in plan.chunks} == {"provider-0"}
    assert all(
        chunk.alternate_provider_ids == ("provider-1", "provider-2")
        for chunk in plan.chunks
    )


def test_large_transfer_falls_back_when_only_one_range_provider_exists() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=128 * MIB,
        providers=[TransferProvider("plain", False), TransferProvider("range", True)],
    )

    assert plan.strategy == "single_provider_range"
    assert [provider.provider_id for provider in plan.providers] == ["range"]


def test_requested_range_drives_strategy_and_exact_boundaries() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=1_000 * MIB,
        requested_offset=100 * MIB,
        requested_length=6 * MIB,
        providers=providers(2),
    )

    assert plan.strategy == "single_provider_range"
    assert plan.requested_offset == 100 * MIB
    assert plan.requested_length == 6 * MIB
    assert plan.chunks[0].offset == 100 * MIB
    assert plan.chunks[0].end_offset == 106 * MIB


def test_small_partial_range_skips_non_range_provider() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=100 * MIB,
        requested_offset=10 * MIB,
        requested_length=2 * MIB,
        providers=[TransferProvider("plain", False), TransferProvider("range", True)],
    )

    assert plan.strategy == "single_provider_range"
    assert [provider.provider_id for provider in plan.providers] == ["range"]


def test_small_partial_range_requires_range_capability() -> None:
    with pytest.raises(ValueError, match="partial transfer"):
        SizeAwareTransferPlanner().plan(
            file_size=100 * MIB,
            requested_offset=1,
            requested_length=1024,
            providers=[TransferProvider("plain", False)],
        )


def test_unlimited_providers_and_parallelism_scales_to_all_eligible_nodes() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=256 * MIB,
        providers=providers(15),
    )

    assert plan.strategy == "multi_provider_range"
    assert len(plan.providers) == 15
    assert plan.parallelism == 15
    assert len({chunk.provider_id for chunk in plan.chunks}) == 15
    assert sum(chunk.length for chunk in plan.chunks) == 256 * MIB


def test_unlimited_planner_scales_chunk_count_when_providers_exceed_target() -> None:
    plan = SizeAwareTransferPlanner(target_chunk_count=32).plan(
        file_size=512 * MIB,
        providers=providers(40),
    )

    assert plan.strategy == "multi_provider_range"
    assert len(plan.providers) == 40
    assert plan.parallelism == 40
    assert len(plan.chunks) >= 40
    assert len({chunk.provider_id for chunk in plan.chunks}) == 40


def test_aligned_manifest_only_selects_providers_with_a_verified_chunk() -> None:
    plan = SizeAwareTransferPlanner().plan(
        file_size=64 * MIB,
        providers=providers(40),
        manifest_chunk_size=8 * MIB,
        manifest_chunk_hashes=["a" * 64] * 8,
    )

    assert len(plan.providers) == plan.parallelism == len(plan.chunks) == 8
    assert {provider.provider_id for provider in plan.providers} == {chunk.provider_id for chunk in plan.chunks}
    assert all(chunk.sha256 == "a" * 64 for chunk in plan.chunks)


def test_manifest_hash_is_used_only_for_an_exact_manifest_chunk() -> None:
    planner = SizeAwareTransferPlanner(direct_max_bytes=1, multi_source_min_bytes=32 * MIB)
    hashes = ["a" * 64, "b" * 64, "c" * 64]
    plan = planner.plan(
        file_size=12 * MIB,
        providers=providers(1),
        manifest_chunk_size=4 * MIB,
        manifest_chunk_hashes=hashes,
    )

    assert [chunk.sha256 for chunk in plan.chunks] == hashes


def test_manifest_hash_covers_the_short_final_chunk() -> None:
    planner = SizeAwareTransferPlanner(direct_max_bytes=1, multi_source_min_bytes=32 * MIB)
    hashes = ["a" * 64, "b" * 64, "c" * 64]
    plan = planner.plan(
        file_size=10 * MIB,
        providers=providers(1),
        manifest_chunk_size=4 * MIB,
        manifest_chunk_hashes=hashes,
    )

    assert [(chunk.length, chunk.sha256) for chunk in plan.chunks] == [
        (4 * MIB, hashes[0]),
        (4 * MIB, hashes[1]),
        (2 * MIB, hashes[2]),
    ]


def test_malformed_manifest_chunk_hashes_fail_closed() -> None:
    with pytest.raises(ValueError, match="count does not match"):
        SizeAwareTransferPlanner().plan(
            file_size=12 * MIB,
            providers=providers(1),
            manifest_chunk_size=4 * MIB,
            manifest_chunk_hashes=["a" * 64],
        )
    with pytest.raises(ValueError, match="SHA-256"):
        SizeAwareTransferPlanner().plan(
            file_size=4 * MIB,
            providers=providers(1),
            manifest_chunk_size=4 * MIB,
            manifest_chunk_hashes=["not-a-hash"],
        )


@pytest.mark.parametrize(
    ("offset", "length"),
    [(-1, None), (11, None), (4, -1), (4, 7)],
)
def test_invalid_requested_ranges_are_rejected(offset: int, length: int | None) -> None:
    with pytest.raises(ValueError):
        SizeAwareTransferPlanner().plan(
            file_size=10,
            requested_offset=offset,
            requested_length=length,
            providers=providers(1),
        )


def test_non_range_provider_cannot_serve_resumable_transfer() -> None:
    with pytest.raises(ValueError, match="range-capable"):
        SizeAwareTransferPlanner().plan(file_size=20 * MIB, providers=providers(1, supports_range=False))
