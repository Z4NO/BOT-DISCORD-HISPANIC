"""Interfaz JSON sobre stdin/stdout para un invocador local de confianza."""

import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO, TextIO

from discord_approval import Approval, ApprovalLedger, RejectedApproval
from discord_text import (
    DEFAULT_READ_MESSAGES,
    MAX_READ_MESSAGES,
    DeliveryUnknown,
    DiscordError,
    DiscordText,
    RateLimited,
    valid_id,
)

MAX_REQUEST_BYTES = 16_384
MAX_SEARCH_UNITS = 100
MAX_CHANNELS = 50
KEY = re.compile(r"[0-9a-f]{64}")


class InvalidRequest(Exception):
    """La acción no coincide con el contrato."""


def configured_channels(raw: str) -> frozenset[str]:
    channels = frozenset(part.strip() for part in raw.split(",") if part.strip())
    if len(channels) > MAX_CHANNELS or not all(valid_id(part) for part in channels):
        raise ValueError("IDs de canal no válidos")
    return channels


@dataclass(frozen=True, slots=True)
class Settings:
    token: str = field(repr=False)
    key: bytes = field(repr=False)
    state_dir: Path
    read_channels: frozenset[str]
    send_channels: frozenset[str]

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.environ.get("DISCORD_BOT_TOKEN", "")
        raw_key = os.environ.get("DISCORD_BRIDGE_APPROVAL_KEY", "")
        state_dir = os.environ.get("DISCORD_BRIDGE_STATE_DIR", "")
        if not token or not KEY.fullmatch(raw_key) or not Path(state_dir).is_absolute():
            raise ValueError("Configuración incompleta")
        return cls(
            token,
            bytes.fromhex(raw_key),
            Path(state_dir),
            configured_channels(os.environ.get("DISCORD_TEXT_READ_CHANNELS", "")),
            configured_channels(os.environ.get("DISCORD_TEXT_SEND_CHANNELS", "")),
        )


def decode_request(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidRequest
    return result


def dispatch(
    request: object, settings: Settings, client: DiscordText, *, now: int
) -> dict[str, object]:
    if not isinstance(request, dict):
        raise InvalidRequest
    action = request.get("action")
    if action == "channels" and set(request) == {"action"}:
        return {"read": sorted(settings.read_channels), "send": sorted(settings.send_channels)}

    channel_id = request.get("channel_id")
    if not isinstance(channel_id, str) or not valid_id(channel_id):
        raise InvalidRequest
    if action == "channel" and set(request) == {"action", "channel_id"}:
        return {"untrusted": True, "channel": client.describe_channel(channel_id)}
    if action in ("read", "find"):
        keys = {"action", "channel_id", "limit"}
        query = request.get("query")
        if action == "find":
            keys.add("query")
            if not isinstance(query, str) or not query.strip() or len(query) > MAX_SEARCH_UNITS:
                raise InvalidRequest
        limit = request.get("limit", DEFAULT_READ_MESSAGES)
        if set(request) - keys or type(limit) is not int or not 1 <= limit <= MAX_READ_MESSAGES:
            raise InvalidRequest
        messages = client.read_recent(channel_id, limit=limit)
        if isinstance(query, str):
            needle = query.casefold()
            messages = tuple(message for message in messages if needle in message.text.casefold())
        return {"untrusted": True, "window_limit": limit, "messages": [asdict(m) for m in messages]}

    if action != "send" or set(request) != {"action", "channel_id", "text", "approval"}:
        raise InvalidRequest
    if channel_id not in settings.send_channels:
        raise PermissionError
    text = request.get("text")
    if not isinstance(text, str):
        raise InvalidRequest
    approval = Approval.parse(request["approval"])
    ApprovalLedger(settings.state_dir, settings.key).consume(
        approval, channel_id=channel_id, text=text, now=now
    )
    return {"id": client.send_confirmed(channel_id, text, nonce=approval.nonce)}


def run(source: BinaryIO, output: TextIO, settings: Settings) -> int:
    try:
        raw = source.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise InvalidRequest
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=decode_request)
        client = DiscordText(
            settings.token,
            read_channels=settings.read_channels,
            send_channels=settings.send_channels,
        )
        try:
            result = dispatch(request, settings, client, now=int(time.time()))
        finally:
            client.close()
    except (ValueError, RecursionError, InvalidRequest):
        code = "invalid_request"
    except PermissionError:
        code = "channel_denied"
    except RejectedApproval:
        code = "approval_rejected"
    except RateLimited:
        code = "rate_limited"
    except DeliveryUnknown:
        code = "delivery_unknown"
    except (DiscordError, OSError):
        code = "discord_unavailable"
    else:
        print(json.dumps({"ok": True, "result": result}), file=output)
        return 0
    print(json.dumps({"ok": False, "error": code}), file=output)
    return 1


def main() -> int:
    try:
        settings = Settings.from_env()
    except ValueError:
        print('{"ok":false,"error":"invalid_settings"}')
        return 2
    return run(sys.stdin.buffer, sys.stdout, settings)


if __name__ == "__main__":
    raise SystemExit(main())
