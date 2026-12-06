"""Validación de confirmaciones de envío procedentes de un proceso de confianza."""

import hmac
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

APPROVAL_TTL_SECONDS = 120
REPLAY_RETENTION_SECONDS = 86_400
APPROVAL_ID = re.compile(r"[0-9a-f]{24}")
APPROVAL_TAG = re.compile(r"[0-9a-f]{64}")
CONTEXT = b"discord-bridge/send/v1\x00"
PRIVATE_MODE = 0o700
OTHER_USER_BITS = 0o077


class RejectedApproval(Exception):
    """La autorización no se puede usar; no se contacta con Discord."""


@dataclass(frozen=True, slots=True)
class Approval:
    nonce: str
    expires_at: int
    tag: str

    @classmethod
    def parse(cls, raw: object) -> "Approval":
        if not isinstance(raw, dict) or set(raw) != {"nonce", "expires_at", "tag"}:
            raise RejectedApproval
        nonce, expires_at, tag = raw["nonce"], raw["expires_at"], raw["tag"]
        if (
            not isinstance(nonce, str)
            or not APPROVAL_ID.fullmatch(nonce)
            or type(expires_at) is not int
            or not isinstance(tag, str)
            or not APPROVAL_TAG.fullmatch(tag)
        ):
            raise RejectedApproval
        return cls(nonce, expires_at, tag)


def bound_message(channel_id: str, text: str, nonce: str, expires_at: int) -> bytes:
    return CONTEXT + json.dumps(
        [channel_id, text, nonce, expires_at], ensure_ascii=True, separators=(",", ":")
    ).encode("ascii")


class ApprovalLedger:
    def __init__(self, state_dir: Path, key: bytes) -> None:
        self._state_dir = state_dir
        self._key = key

    def consume(self, approval: Approval, *, channel_id: str, text: str, now: int) -> None:
        if not now < approval.expires_at <= now + APPROVAL_TTL_SECONDS:
            raise RejectedApproval
        expected = hmac.digest(
            self._key,
            bound_message(channel_id, text, approval.nonce, approval.expires_at),
            "sha256",
        ).hex()
        if not hmac.compare_digest(expected, approval.tag):
            raise RejectedApproval
        try:
            self._state_dir.mkdir(mode=PRIVATE_MODE, exist_ok=True)
            if self._state_dir.is_symlink() or self._state_dir.stat().st_mode & OTHER_USER_BITS:
                raise RejectedApproval
            path = self._state_dir / "approvals.sqlite3"
            if path.is_symlink():
                raise RejectedApproval
            with closing(sqlite3.connect(path)) as database, database:
                database.execute(
                    "CREATE TABLE IF NOT EXISTS used (nonce TEXT PRIMARY KEY, expires_at INTEGER)"
                )
                database.execute(
                    "DELETE FROM used WHERE expires_at < ?", (now - REPLAY_RETENTION_SECONDS,)
                )
                result = database.execute(
                    "INSERT OR IGNORE INTO used VALUES (?, ?)",
                    (approval.nonce, approval.expires_at),
                )
                if not result.rowcount:
                    raise RejectedApproval
        except (OSError, sqlite3.Error):
            raise RejectedApproval from None
