import asyncio
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import discord_voice
from discord_voice import VoiceError, VoiceSettings, load_pcm, play_once, speak

TEST_FRAME = bytes(discord_voice.VOICE_FRAME_BYTES)


class WaveTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.wav"

    def make_wav(
        self, *, rate: int = discord_voice.SAMPLE_RATE, frames: bytes = TEST_FRAME
    ) -> None:
        with wave.open(str(self.path), "wb") as writer:
            writer.setnchannels(discord_voice.CHANNELS)
            writer.setsampwidth(discord_voice.SAMPLE_WIDTH)
            writer.setframerate(rate)
            writer.writeframes(frames)

    def test_padding_for_partial_discord_frame(self) -> None:
        self.make_wav(frames=b"\x01\x00\x01\x00")
        self.assertEqual(load_pcm(self.path), b"\x01\x00\x01\x00" + TEST_FRAME[4:])

    def test_rejects_nonconforming_format_or_duration(self) -> None:
        self.make_wav(rate=44_100)
        with self.assertRaises(VoiceError):
            load_pcm(self.path)
        self.make_wav(frames=bytes(discord_voice.MAX_PCM_BYTES + 4))
        with self.assertRaises(VoiceError):
            load_pcm(self.path)

    def test_truncated_file(self) -> None:
        self.make_wav()
        self.path.write_bytes(self.path.read_bytes()[:-4])
        with self.assertRaisesRegex(VoiceError, "incompleto"):
            load_pcm(self.path)

    def test_cli_requires_confirmation(self) -> None:
        with patch("sys.stderr"), self.assertRaises(SystemExit) as result:
            discord_voice.main(["41", str(self.path)])
        self.assertEqual(result.exception.code, 2)


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_client_created_for_unauthorized_channel(self) -> None:
        with patch("discord_voice.discord.Client") as client, self.assertRaises(VoiceError):
            await speak(VoiceSettings("fake", "41"), "42", TEST_FRAME)
        client.assert_not_called()

    async def test_self_deaf_plays_then_disconnects(self) -> None:
        voice = Mock(disconnect=AsyncMock())
        channel = Mock(connect=AsyncMock(return_value=voice))
        voice.play.side_effect = lambda _source, *, after: after(None)
        await play_once(channel, TEST_FRAME)
        channel.connect.assert_awaited_once_with(
            timeout=discord_voice.CONNECT_TIMEOUT, reconnect=False, self_deaf=True
        )
        voice.stop.assert_called_once()
        voice.disconnect.assert_awaited_once_with(force=True)

    async def test_disconnects_on_playback_error(self) -> None:
        voice = Mock(disconnect=AsyncMock())
        channel = Mock(connect=AsyncMock(return_value=voice))
        voice.play.side_effect = lambda _source, *, after: after(RuntimeError("detalle remoto"))
        with self.assertRaisesRegex(VoiceError, "no confirmó"):
            await play_once(channel, TEST_FRAME)
        voice.disconnect.assert_awaited_once_with(force=True)

    async def test_disconnects_on_cancellation(self) -> None:
        started = asyncio.Event()
        voice = Mock(disconnect=AsyncMock())
        channel = Mock(connect=AsyncMock(return_value=voice))
        voice.play.side_effect = lambda _source, *, after: started.set()
        task = asyncio.create_task(play_once(channel, TEST_FRAME))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        voice.stop.assert_called_once()
        voice.disconnect.assert_awaited_once_with(force=True)
