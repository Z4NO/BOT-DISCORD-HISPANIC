"""Prueba local de una locución con un bot oficial. No recibe audio."""

import argparse
import asyncio
import io
import os
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import discord

from discord_text import valid_id

SAMPLE_RATE = 48_000
CHANNELS = 2
SAMPLE_WIDTH = 2
MAX_SECONDS = 12
VOICE_FRAME_BYTES = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH // 50
MAX_PCM_BYTES = MAX_SECONDS * SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH
MAX_WAV_BYTES = MAX_PCM_BYTES + 4096
CONNECT_TIMEOUT = 10.0
DISCONNECT_TIMEOUT = 5.0
PLAYBACK_MARGIN = 3.0


class VoiceError(RuntimeError):
    """Error público sin credenciales ni datos de terceros."""


@dataclass(frozen=True)
class VoiceSettings:
    token: str = field(repr=False)
    allowed_channel: str

    @classmethod
    def from_env(cls) -> "VoiceSettings":
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        channel = os.environ.get("DISCORD_VOICE_TEST_CHANNEL", "").strip()
        if not token or not valid_id(channel):
            raise VoiceError("Configura el token del bot y el canal de voz de pruebas")
        return cls(token=token, allowed_channel=channel)


def load_pcm(path: Path) -> bytes:
    """Solo lee WAV local acotado y con formato fijo; no interpreta URLs ni ejecuta binarios."""
    try:
        if not path.is_file():
            raise VoiceError("El clip debe ser un archivo WAV local")
        with path.open("rb") as file:
            data = file.read(MAX_WAV_BYTES + 1)
        if len(data) > MAX_WAV_BYTES:
            raise VoiceError("El clip supera el tamaño permitido")
        with wave.open(io.BytesIO(data), "rb") as source:
            if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (
                SAMPLE_RATE,
                CHANNELS,
                SAMPLE_WIDTH,
            ):
                raise VoiceError("Usa WAV PCM estéreo de 48 kHz y 16 bits")
            frames = source.getnframes()
            if not 0 < frames <= MAX_SECONDS * SAMPLE_RATE:
                raise VoiceError("El clip está vacío o supera la duración permitida")
            pcm = source.readframes(frames)
    except (OSError, EOFError, wave.Error):
        raise VoiceError("No se pudo leer el WAV") from None
    if len(pcm) != frames * CHANNELS * SAMPLE_WIDTH:
        raise VoiceError("El WAV está incompleto")
    return pcm + bytes((-len(pcm)) % VOICE_FRAME_BYTES)


async def play_once(channel: discord.VoiceChannel, pcm: bytes) -> None:
    voice: discord.VoiceClient = await channel.connect(
        timeout=CONNECT_TIMEOUT, reconnect=False, self_deaf=True
    )
    loop = asyncio.get_running_loop()
    played: asyncio.Future[None] = loop.create_future()

    def finish(error: Exception | None) -> None:
        if not played.done():
            if error is None:
                played.set_result(None)
            else:
                played.set_exception(VoiceError("Discord no confirmó la reproducción"))

    def after(error: Exception | None) -> None:
        loop.call_soon_threadsafe(finish, error)

    source = discord.PCMAudio(io.BytesIO(pcm))
    started = False
    try:
        voice.play(source, after=after)
        started = True
        await asyncio.wait_for(played, timeout=MAX_SECONDS + PLAYBACK_MARGIN)
    finally:
        try:
            if started:
                voice.stop()
            else:
                source.cleanup()
        finally:
            if not played.done():
                played.cancel()
            await asyncio.wait_for(voice.disconnect(force=True), timeout=DISCONNECT_TIMEOUT)


async def speak(settings: VoiceSettings, channel_id: str, pcm: bytes) -> None:
    if not valid_id(channel_id) or channel_id != settings.allowed_channel:
        raise VoiceError("El canal no está autorizado para esta prueba")
    if not 0 < len(pcm) <= MAX_PCM_BYTES or len(pcm) % VOICE_FRAME_BYTES:
        raise VoiceError("Audio PCM fuera del formato o duración permitidos")
    intents = discord.Intents.none()
    intents.guilds = True
    intents.voice_states = True
    client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
    async with client:
        await asyncio.wait_for(client.login(settings.token), timeout=CONNECT_TIMEOUT)
        gateway = asyncio.create_task(client.connect(reconnect=False))
        ready = asyncio.create_task(client.wait_until_ready())
        try:
            finished, _ = await asyncio.wait(
                (ready, gateway), timeout=CONNECT_TIMEOUT, return_when=asyncio.FIRST_COMPLETED
            )
            if gateway in finished:
                gateway.result()
                raise VoiceError("La conexión de Discord se cerró antes de arrancar")
            if ready not in finished:
                raise VoiceError("Discord no quedó listo a tiempo")
            ready.result()
            channel = client.get_channel(int(channel_id))
            if not isinstance(channel, discord.VoiceChannel):
                raise VoiceError("El canal no es un canal de voz accesible")
            if channel.guild.voice_client is not None:
                raise VoiceError("El bot ya tiene una sesión de voz en este servidor")
            await play_once(channel, pcm)
        finally:
            ready.cancel()
            gateway.cancel()
            await asyncio.gather(ready, gateway, return_exceptions=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproduce un WAV aprobado en un canal de prueba")
    parser.add_argument("channel_id")
    parser.add_argument("wav", type=Path)
    parser.add_argument(
        "--confirm", action="store_true", help="Confirma el canal y el WAV indicados"
    )
    args = parser.parse_args(argv)
    if not args.confirm:
        parser.error("Confirma explícitamente el canal y el archivo antes de reproducir")
    try:
        settings = VoiceSettings.from_env()
        if args.channel_id != settings.allowed_channel:
            raise VoiceError("El canal no está autorizado para esta prueba")
        asyncio.run(speak(settings, args.channel_id, load_pcm(args.wav)))
    except VoiceError as error:
        parser.exit(1, f"{error}\n")
    except (discord.DiscordException, TimeoutError, OSError, RuntimeError):
        parser.exit(
            1, "No se pudo completar la prueba de voz. Comprueba el canal antes de repetir.\n"
        )
    print("El clip se reprodujo y el bot salió del canal.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
