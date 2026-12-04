"""Deterministic size-aware planning for resumable file transfers."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence


MIB = 1024 * 1024
MAX_HASHED_PLAN_CHUNKS = 4096


@dataclass(frozen=True)
class TransferProvider:
    provider_id: str
    supports_range: bool = True


@dataclass(frozen=True)
class PlannedChunk:
    ordinal: int
    offset: int
    length: int
    provider_id: str
    alternate_provider_ids: tuple[str, ...]
    sha256: str | None = None

    @property
    def end_offset(self) -> int:
        """Exclusive end offset."""
        return self.offset + self.length


@dataclass(frozen=True)
class TransferPlan:
    strategy: str
    requested_offset: int
    requested_length: int
    chunk_size: int
    parallelism: int
    providers: tuple[TransferProvider, ...]
    chunks: tuple[PlannedChunk, ...]
    reason: str


class SizeAwareTransferPlanner:
    """Select a transfer strategy and stable byte ranges from request size."""

    def __init__(
        self,
        *,
        direct_max_bytes: int = 8 * MIB,
        multi_source_min_bytes: int = 64 * MIB,
        min_chunk_bytes: int = 4 * MIB,
        max_chunk_bytes: int = 32 * MIB,
        target_chunk_count: int = 32,
        max_providers: int | None = None,
        max_parallelism: int | None = None,
    ) -> None:
        if direct_max_bytes < 0:
            raise ValueError("direct_max_bytes must be non-negative")
        if multi_source_min_bytes <= direct_max_bytes:
            raise ValueError("multi_source_min_bytes must exceed direct_max_bytes")
        if min_chunk_bytes <= 0 or max_chunk_bytes < min_chunk_bytes:
            raise ValueError("invalid chunk size bounds")
        if (
            target_chunk_count <= 0
            or (max_providers is not None and max_providers <= 0)
            or (max_parallelism is not None and max_parallelism <= 0)
        ):
            raise ValueError("planner limits must be positive")
        self.direct_max_bytes = direct_max_bytes
        self.multi_source_min_bytes = multi_source_min_bytes
        self.min_chunk_bytes = min_chunk_bytes
        self.max_chunk_bytes = max_chunk_bytes
        self.target_chunk_count = target_chunk_count
        self.max_providers = max_providers
        self.max_parallelism = max_parallelism

    def plan(
        self,
        *,
        file_size: int,
        providers: Iterable[TransferProvider],
        requested_offset: int = 0,
        requested_length: int | None = None,
        requested_parallelism: int | None = None,
        manifest_chunk_size: int | None = None,
        manifest_chunk_hashes: Sequence[str] | None = None,
        primary_provider_limit: int | None = None,
    ) -> TransferPlan:
        if primary_provider_limit is not None and primary_provider_limit <= 0:
            raise ValueError("primary_provider_limit must be positive")
        offset, length = self._effective_range(file_size, requested_offset, requested_length)
        validated_manifest_hashes = self._validated_manifest_hashes(
            file_size=file_size,
            manifest_chunk_size=manifest_chunk_size,
            manifest_chunk_hashes=manifest_chunk_hashes,
        )
        ranked = self._deduplicate_providers(providers)
        if not ranked:
            raise ValueError("at least one provider is required")

        range_capable = tuple(provider for provider in ranked if provider.supports_range)
        selected: tuple[TransferProvider, ...]
        primary: tuple[TransferProvider, ...]
        def _limit_providers(items: tuple[TransferProvider, ...]) -> tuple[TransferProvider, ...]:
            return items if self.max_providers is None else items[: self.max_providers]

        is_whole_file = offset == 0 and length == file_size
        if length <= self.direct_max_bytes and is_whole_file:
            strategy = "single_provider"
            selected = (
                _limit_providers(ranked)
                if primary_provider_limit is not None
                else ranked[:1]
            )
            primary = selected[:1]
            chunk_size = max(length, 1)
            reason = f"{length} bytes is within the direct-transfer threshold"
        elif length <= self.direct_max_bytes:
            if not range_capable:
                raise ValueError("a range-capable provider is required for a partial transfer")
            strategy = "single_provider_range"
            selected = (
                _limit_providers(range_capable)
                if primary_provider_limit is not None
                else range_capable[:1]
            )
            primary = selected[:1]
            chunk_size = max(length, 1)
            reason = f"{length} requested bytes use a range-capable provider"
        elif length >= self.multi_source_min_bytes and len(range_capable) >= 2:
            selected = _limit_providers(range_capable)
            primary = (
                selected
                if primary_provider_limit is None
                else selected[:primary_provider_limit]
            )
            strategy = (
                "multi_provider_range"
                if len(primary) >= 2
                else "single_provider_range"
            )
            chunk_size = self._chunk_size(length, provider_count=len(primary))
            if len(primary) >= 2:
                reason = f"{length} bytes uses {len(primary)} range-capable providers"
            else:
                reason = (
                    f"{length} bytes uses one primary range provider and "
                    f"{max(len(selected) - 1, 0)} fallback providers"
                )
        else:
            if not range_capable:
                raise ValueError("a range-capable provider is required for resumable transfer")
            strategy = "single_provider_range"
            selected = (
                _limit_providers(range_capable)
                if primary_provider_limit is not None
                else range_capable[:1]
            )
            primary = selected[:1]
            chunk_size = self._chunk_size(length)
            reason = f"{length} bytes uses resumable ranges on one provider"

        if validated_manifest_hashes and strategy != "single_provider":
            manifest_size = int(manifest_chunk_size or 0)
            range_end = offset + length
            range_is_hash_aligned = (
                offset % manifest_size == 0
                and (range_end % manifest_size == 0 or range_end == file_size)
            )
            hashed_chunk_count = max(1, math.ceil(length / manifest_size))
            if range_is_hash_aligned and hashed_chunk_count <= MAX_HASHED_PLAN_CHUNKS:
                # Prefer the Provider-published hash boundary over a locally
                # estimated chunk size.  This makes persisted checkpoints
                # independently verifiable after a crash.
                chunk_size = manifest_size

        chunk_count = max(1, math.ceil(length / chunk_size)) if length else 1
        if strategy == "multi_provider_range" and len(primary) > chunk_count:
            primary = primary[:chunk_count]
            if primary_provider_limit is None:
                selected = primary
            if len(primary) == 1:
                strategy = "single_provider_range"
            reason = f"{length} bytes uses {len(primary)} provider(s) with verifiable chunks"
        parallelism = self._parallelism(
            strategy=strategy,
            chunk_count=chunk_count,
            provider_count=len(primary),
            requested=requested_parallelism,
        )
        chunks = self._chunks(
            requested_offset=offset,
            requested_length=length,
            chunk_size=chunk_size,
            providers=primary,
            alternate_providers=selected,
            manifest_chunk_size=manifest_chunk_size,
            manifest_chunk_hashes=validated_manifest_hashes,
            file_size=file_size,
        )
        return TransferPlan(
            strategy=strategy,
            requested_offset=offset,
            requested_length=length,
            chunk_size=chunk_size,
            parallelism=parallelism,
            providers=selected,
            chunks=chunks,
            reason=reason,
        )

    @staticmethod
    def _effective_range(file_size: int, offset: int, length: int | None) -> tuple[int, int]:
        if file_size < 0:
            raise ValueError("file_size must be non-negative")
        if offset < 0 or offset > file_size:
            raise ValueError("requested_offset is outside the file")
        effective_length = file_size - offset if length is None else length
        if effective_length < 0:
            raise ValueError("requested_length must be non-negative")
        if offset + effective_length > file_size:
            raise ValueError("requested range exceeds the file")
        return offset, effective_length

    @staticmethod
    def _deduplicate_providers(providers: Iterable[TransferProvider]) -> tuple[TransferProvider, ...]:
        result: list[TransferProvider] = []
        seen: set[str] = set()
        for provider in providers:
            provider_id = provider.provider_id.strip()
            if not provider_id or provider_id in seen:
                continue
            seen.add(provider_id)
            result.append(TransferProvider(provider_id=provider_id, supports_range=provider.supports_range))
        return tuple(result)

    def _chunk_size(self, length: int, *, provider_count: int = 1) -> int:
        if length <= 0:
            return self.min_chunk_bytes
        effective_target = max(self.target_chunk_count, provider_count)
        ideal = math.ceil(length / effective_target)
        bounded = min(max(ideal, self.min_chunk_bytes), self.max_chunk_bytes)
        # MiB alignment makes ranges predictable without allowing a zero size.
        return max(MIB, math.ceil(bounded / MIB) * MIB)

    def _parallelism(
        self,
        *,
        strategy: str,
        chunk_count: int,
        provider_count: int = 1,
        requested: int | None,
    ) -> int:
        default = 1 if strategy != "multi_provider_range" else min(max(4, provider_count), chunk_count)
        desired = default if requested is None else requested
        if desired <= 0:
            raise ValueError("requested_parallelism must be positive")
        if strategy == "single_provider":
            return 1
        if self.max_parallelism is None:
            return min(desired, chunk_count)
        return min(desired, self.max_parallelism, chunk_count)

    @staticmethod
    def _chunks(
        *,
        requested_offset: int,
        requested_length: int,
        chunk_size: int,
        providers: tuple[TransferProvider, ...],
        alternate_providers: tuple[TransferProvider, ...] | None,
        manifest_chunk_size: int | None,
        manifest_chunk_hashes: Sequence[str] | None,
        file_size: int,
    ) -> tuple[PlannedChunk, ...]:
        available_providers = alternate_providers or providers
        if requested_length == 0:
            primary = providers[0].provider_id
            return (
                PlannedChunk(
                    0,
                    requested_offset,
                    0,
                    primary,
                    tuple(
                        item.provider_id
                        for item in available_providers
                        if item.provider_id != primary
                    ),
                    SizeAwareTransferPlanner._manifest_hash(
                        offset=requested_offset,
                        length=0,
                        manifest_chunk_size=manifest_chunk_size,
                        manifest_chunk_hashes=manifest_chunk_hashes,
                        file_size=file_size,
                    ),
                ),
            )

        chunks: list[PlannedChunk] = []
        remaining = requested_length
        offset = requested_offset
        ordinal = 0
        while remaining:
            length = min(chunk_size, remaining)
            provider = providers[ordinal % len(providers)]
            alternates = tuple(
                item.provider_id
                for item in available_providers
                if item.provider_id != provider.provider_id
            )
            sha256 = SizeAwareTransferPlanner._manifest_hash(
                offset=offset,
                length=length,
                manifest_chunk_size=manifest_chunk_size,
                manifest_chunk_hashes=manifest_chunk_hashes,
                file_size=file_size,
            )
            chunks.append(
                PlannedChunk(
                    ordinal=ordinal,
                    offset=offset,
                    length=length,
                    provider_id=provider.provider_id,
                    alternate_provider_ids=alternates,
                    sha256=sha256,
                )
            )
            remaining -= length
            offset += length
            ordinal += 1
        return tuple(chunks)

    @staticmethod
    def _manifest_hash(
        *,
        offset: int,
        length: int,
        manifest_chunk_size: int | None,
        manifest_chunk_hashes: Sequence[str] | None,
        file_size: int,
    ) -> str | None:
        if not manifest_chunk_size or not manifest_chunk_hashes:
            return None
        if offset % manifest_chunk_size:
            return None
        index = offset // manifest_chunk_size
        if index >= len(manifest_chunk_hashes):
            return None
        expected_length = min(manifest_chunk_size, max(file_size - offset, 0))
        if length != expected_length:
            return None
        value = str(manifest_chunk_hashes[index]).strip()
        return value or None

    @staticmethod
    def _validated_manifest_hashes(
        *,
        file_size: int,
        manifest_chunk_size: int | None,
        manifest_chunk_hashes: Sequence[str] | None,
    ) -> tuple[str, ...] | None:
        if not manifest_chunk_hashes:
            return None
        if not manifest_chunk_size or manifest_chunk_size <= 0:
            raise ValueError("manifest chunk hashes require a positive chunk size")
        expected_count = max(1, math.ceil(file_size / manifest_chunk_size))
        if len(manifest_chunk_hashes) != expected_count:
            raise ValueError("manifest chunk hash count does not match file size")
        normalized: list[str] = []
        for value in manifest_chunk_hashes:
            digest = str(value).strip().lower()
            if digest.startswith("sha256:"):
                digest = digest.removeprefix("sha256:")
            if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
                raise ValueError("manifest chunk hashes must be SHA-256 digests")
            normalized.append(digest)
        return tuple(normalized)
