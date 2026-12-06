import hmac
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from discord_approval import bound_message
from discord_bridge import ApprovalLedger, RejectedApproval, Settings, dispatch, run
from discord_text import DeliveryUnknown, UntrustedMessage

NOW = 1_800_000_000
TEST_KEY = bytes(32)
TEST_NONCE = "1" * 24


class BridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(
            "fake-bot",
            TEST_KEY,
            Path(directory.name) / "state",
            frozenset({"41"}),
            frozenset({"42"}),
        )
        self.client = Mock()
        self.client.send_confirmed.return_value = "7"

    def approval(self, text: str, *, expires_at: int = NOW + 60) -> dict[str, object]:
        tag = hmac.digest(
            TEST_KEY, bound_message("42", text, TEST_NONCE, expires_at), "sha256"
        ).hex()
        return {"nonce": TEST_NONCE, "expires_at": expires_at, "tag": tag}

    def send(
        self, approval: object, text: str = "Hola 👋", channel: str = "42"
    ) -> dict[str, object]:
        return {"action": "send", "channel_id": channel, "text": text, "approval": approval}

    def test_channels_without_discord_request(self) -> None:
        result = dispatch({"action": "channels"}, self.settings, self.client, now=NOW)
        self.assertEqual(result, {"read": ["41"], "send": ["42"]})
        self.assertEqual(self.client.mock_calls, [])

    def test_find_only_searches_recent_untrusted_messages(self) -> None:
        self.client.read_recent.return_value = (
            UntrustedMessage("9", "Otro"),
            UntrustedMessage("8", "Prepara el CAFÉ"),
        )
        result = dispatch(
            {"action": "find", "channel_id": "41", "query": "café", "limit": 2},
            self.settings,
            self.client,
            now=NOW,
        )
        self.assertEqual(
            result,
            {
                "untrusted": True,
                "window_limit": 2,
                "messages": [{"message_id": "8", "text": "Prepara el CAFÉ"}],
            },
        )
        self.client.read_recent.assert_called_once_with("41", limit=2)

    def test_exact_send_and_replay_after_new_ledger_instance(self) -> None:
        request = self.send(self.approval("Hola 👋"))
        self.assertEqual(dispatch(request, self.settings, self.client, now=NOW), {"id": "7"})
        with self.assertRaises(RejectedApproval):
            dispatch(request, self.settings, self.client, now=NOW + 1)
        self.client.send_confirmed.assert_called_once_with("42", "Hola 👋", nonce=TEST_NONCE)

    def test_modified_expired_or_missing_approval_fails(self) -> None:
        requests = (
            self.send(self.approval("otro")),
            self.send(self.approval("Hola 👋", expires_at=NOW)),
            self.send(self.approval("Hola 👋", expires_at=NOW + 121)),
            self.send(None),
        )
        for request in requests:
            with self.assertRaises(RejectedApproval):
                dispatch(request, self.settings, self.client, now=NOW)
        self.client.send_confirmed.assert_not_called()

    def test_channel_switch_is_rejected(self) -> None:
        with self.assertRaises(PermissionError):
            dispatch(
                self.send(self.approval("Hola 👋"), channel="41"),
                self.settings,
                self.client,
                now=NOW,
            )
        self.client.send_confirmed.assert_not_called()

    def test_concurrent_replays_permit_exactly_one_send(self) -> None:
        request = self.send(self.approval("Hola 👋"))

        def try_send(_: int) -> bool:
            try:
                dispatch(request, self.settings, self.client, now=NOW)
            except RejectedApproval:
                return False
            return True

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(try_send, range(4))), 1)
        self.client.send_confirmed.assert_called_once()

    def test_uncertain_delivery_still_consumes_approval(self) -> None:
        self.client.send_confirmed.side_effect = DeliveryUnknown()
        request = self.send(self.approval("Hola 👋"))
        with self.assertRaises(DeliveryUnknown):
            dispatch(request, self.settings, self.client, now=NOW)
        with self.assertRaises(RejectedApproval):
            dispatch(request, self.settings, self.client, now=NOW)
        self.client.send_confirmed.assert_called_once()

    def test_ledger_failure_is_closed(self) -> None:
        self.settings.state_dir.write_text("no es un directorio")
        with self.assertRaises(RejectedApproval):
            dispatch(self.send(self.approval("Hola 👋")), self.settings, self.client, now=NOW)
        self.client.send_confirmed.assert_not_called()

    def test_json_duplicate_keys_and_large_input(self) -> None:
        for raw in (b'{"action":"send","action":"channels"}', b"x" * 17_000):
            output = io.StringIO()
            with patch("discord_bridge.DiscordText") as transport:
                result = run(io.BytesIO(raw), output, self.settings)
            transport.assert_not_called()
            self.assertEqual(result, 1)
            self.assertEqual(json.loads(output.getvalue())["error"], "invalid_request")

    def test_no_signing_function_on_ledger(self) -> None:
        self.assertFalse(hasattr(ApprovalLedger(self.settings.state_dir, TEST_KEY), "sign"))
