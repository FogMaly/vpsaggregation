"""ORM and Pydantic schemas for platform-to-client command queue (D8)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

CLIENT_COMMAND_KINDS = frozenset(
    {
        "status",
        "pause_receive",
        "resume_receive",
        "set_limits",
        "send",
    }
)
CLIENT_ACTION_KINDS = frozenset(
    {
        "transfer",
        "relay_drain",
        "relay_undrain",
    }
)
CLIENT_COMMAND_STATUSES = frozenset({"queued", "claimed", "done", "failed", "expired"})

ClientCommandKind = Literal[
    "status",
    "pause_receive",
    "resume_receive",
    "set_limits",
    "send",
]
ClientCommandStatus = Literal["queued", "claimed", "done", "failed", "expired"]


class ClientCommandORM(Base):
    """Durable platform -> client command record (NAS consumer pulls via long-poll)."""

    __tablename__ = "client_commands"
    __table_args__ = (
        Index("ix_client_commands_node_status_created", "node_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    args_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    result_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class ClientCommandCreate(BaseModel):
    """Admin request to enqueue one platform -> client command."""

    model_config = ConfigDict(extra="forbid")

    kind: ClientCommandKind
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_args(self) -> "ClientCommandCreate":
        args = self.args or {}
        if self.kind in {"status", "pause_receive", "resume_receive"}:
            return self
        if self.kind == "set_limits":
            max_sessions = args.get("max_sessions")
            lane_cap = args.get("lane_cap")
            if max_sessions is None and lane_cap is None:
                raise ValueError("set_limits requires at least one of max_sessions or lane_cap")
            cleaned: dict[str, Any] = {}
            if max_sessions is not None:
                if isinstance(max_sessions, bool) or not isinstance(max_sessions, int) or not (1 <= max_sessions <= 32):
                    raise ValueError("max_sessions must be an integer between 1 and 32")
                cleaned["max_sessions"] = max_sessions
            if lane_cap is not None:
                if isinstance(lane_cap, bool) or not isinstance(lane_cap, int) or not (1 <= lane_cap <= 16):
                    raise ValueError("lane_cap must be an integer between 1 and 16")
                cleaned["lane_cap"] = lane_cap
            self.args = cleaned
            return self
        if self.kind == "send":
            target_node_id = str(args.get("target_node_id") or "").strip()
            path = str(args.get("path") or "").strip()
            if not target_node_id or len(target_node_id) > 64:
                raise ValueError("send requires a valid target_node_id")
            if not path or "\x00" in path or len(path) > 1024:
                raise ValueError("send requires a valid non-empty path")
            cleaned = {"target_node_id": target_node_id, "path": path}
            if args.get("target_folder"):
                cleaned["target_folder"] = str(args["target_folder"]).strip()
            self.args = cleaned
            return self
        return self


class ClientCommandResultSubmit(BaseModel):
    """Client completion report for a claimed command."""

    model_config = ConfigDict(extra="forbid")

    status: Optional[Literal["done", "failed"]] = None
    success: Optional[bool] = None
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def _resolve_status(self) -> "ClientCommandResultSubmit":
        if self.status is None:
            if self.success is None:
                self.status = "failed" if self.error else "done"
            else:
                self.status = "done" if self.success else "failed"
        return self


class ClientCommandResponse(BaseModel):
    id: str
    node_id: str
    kind: str
    args: dict[str, Any] = Field(default_factory=dict)
    status: str
    created_by: str
    created_at: datetime
    claimed_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    result: Optional[dict[str, Any]] = None

    @classmethod
    def from_orm_row(cls, row: ClientCommandORM) -> "ClientCommandResponse":
        try:
            args = json.loads(row.args_json or "{}")
            if not isinstance(args, dict):
                args = {}
        except Exception:
            args = {}
        result: Optional[dict[str, Any]] = None
        if row.result_json:
            try:
                parsed = json.loads(row.result_json)
                result = parsed if isinstance(parsed, dict) else {"value": parsed}
            except Exception:
                result = {"raw": row.result_json}
        return cls(
            id=row.id,
            node_id=row.node_id,
            kind=row.kind,
            args=args,
            status=row.status,
            created_by=row.created_by,
            created_at=row.created_at,
            claimed_at=row.claimed_at,
            finished_at=row.finished_at,
            result=result,
        )
