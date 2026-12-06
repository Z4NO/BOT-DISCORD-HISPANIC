"""Transporte de texto para un bot oficial de Discord. No expone un servidor HTTP."""

import re
from dataclasses import dataclass

import httpx

API_ROOT = "https://discord.com/api/v10"
TIMEOUT_SECONDS = 8.0
MAX_READ_MESSAGES = 20
MAX_MESSAGE_UNITS = 2000
UTF16_BYTES_PER_UNIT = 2
DEFAULT_READ_MESSAGES = 10
SNOWFLAKE = re.compile(r"[1-9][0-9]{0,19}")
MAX_SNOWFLAKE = (1 << 64) - 1
NONCE = re.compile(r"[A-Za-z0-9_-]{1,25}")
PRINTABLE_ASCII = re.compile(r"[!-~]+")


class DiscordError(RuntimeError):
    """Error saneado; nunca incluye el token ni la respuesta remota."""


class DeliveryUnknown(DiscordError):
    """No se puede confirmar si Discord recibió un envío. No reenviar a ciegas."""


class RateLimited(DiscordError):
    """Discord ha limitado la frecuencia. No se reintenta automáticamente."""


def valid_id(value: object) -> bool:
    return (
        isinstance(value, str) and bool(SNOWFLAKE.fullmatch(value)) and int(value) <= MAX_SNOWFLAKE
    )


@dataclass(frozen=True, slots=True)
class UntrustedMessage:
    message_id: str
    text: str


class DiscordText:
    """Adaptador interno. Solo el llamante autorizado debe invocar send_confirmed."""

    def __init__(
        self,
        token: str,
        *,
        read_channels: frozenset[str],
        send_channels: frozenset[str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        # La configuración debe suministrar el secreto del bot, nunca un token de usuario.
        if not PRINTABLE_ASCII.fullmatch(token):
            raise ValueError("El token debe proporcionarse sin espacios ni caracteres de control")
        if not all(valid_id(value) for value in read_channels | send_channels):
            raise ValueError("Lista de canales inválida")
        self._read_channels = frozenset(read_channels)
        self._send_channels = frozenset(send_channels)
        self._client = httpx.Client(
            headers={"Authorization": f"Bot {token}"},
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def describe_channel(self, channel_id: str) -> dict[str, str]:
        self._check_channel(channel_id, self._read_channels | self._send_channels)
        try:
            result = self._request("GET", channel_id, messages=False)
        except httpx.RequestError:
            raise DiscordError("No se pudo consultar el canal") from None
        if not isinstance(result, dict) or result.get("id") != channel_id:
            raise DiscordError("Canal de Discord inesperado")
        guild_id, name = result.get("guild_id"), result.get("name")
        if not isinstance(guild_id, str) or not valid_id(guild_id) or not isinstance(name, str):
            raise DiscordError("El canal no pertenece a un servidor accesible")
        return {"id": channel_id, "server_id": guild_id, "name": name}

    def read_recent(
        self, channel_id: str, *, limit: int = DEFAULT_READ_MESSAGES
    ) -> tuple[UntrustedMessage, ...]:
        self._check_channel(channel_id, self._read_channels)
        if type(limit) is not int or not 1 <= limit <= MAX_READ_MESSAGES:
            raise ValueError("Límite de historial inválido")
        try:
            result = self._request("GET", channel_id, params={"limit": limit})
        except httpx.RequestError:
            raise DiscordError("No se pudo consultar Discord") from None
        if not isinstance(result, list) or len(result) > limit:
            raise DiscordError("Respuesta de historial inesperada")
        messages = []
        for item in result:
            if not isinstance(item, dict):
                raise DiscordError("Mensaje de Discord inesperado")
            message_id, text = item.get("id"), item.get("content")
            if (
                not isinstance(message_id, str)
                or not valid_id(message_id)
                or not isinstance(text, str)
            ):
                raise DiscordError("Mensaje de Discord inesperado")
            if text:
                messages.append(UntrustedMessage(message_id, text[:MAX_MESSAGE_UNITS]))
        return tuple(messages)

    def send_confirmed(self, channel_id: str, text: str, *, nonce: str) -> str:
        """Envía el texto exacto. El flujo de confirmación humano vive fuera del adaptador."""
        self._check_channel(channel_id, self._send_channels)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("El texto no puede estar vacío")
        try:
            length = len(text.encode("utf-16-le")) // UTF16_BYTES_PER_UNIT
        except UnicodeEncodeError:
            raise ValueError("El texto contiene caracteres Unicode inválidos") from None
        if length > MAX_MESSAGE_UNITS:
            raise ValueError("El mensaje excede el límite de Discord")
        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            raise ValueError("El identificador de ejecución no es válido")
        try:
            result = self._request(
                "POST",
                channel_id,
                payload={
                    "content": text,
                    "allowed_mentions": {"parse": [], "replied_user": False},
                    "nonce": nonce,
                    "enforce_nonce": True,
                },
            )
        except (httpx.RequestError, ValueError):
            raise DeliveryUnknown(
                "Estado del envío incierto. Comprueba el canal antes de repetir"
            ) from None
        if not isinstance(result, dict) or result.get("channel_id") != channel_id:
            raise DeliveryUnknown("Discord no confirmó el canal del envío")
        if result.get("content") != text:
            raise DeliveryUnknown("Discord no confirmó el texto exacto; comprueba el canal")
        message_id = result.get("id")
        if not isinstance(message_id, str) or not valid_id(message_id):
            raise DeliveryUnknown("Discord no confirmó el ID del mensaje")
        return message_id

    @staticmethod
    def _check_channel(channel_id: str, allowed: frozenset[str]) -> None:
        if not valid_id(channel_id) or channel_id not in allowed:
            raise PermissionError("Canal no autorizado para esta operación")

    def _request(
        self,
        method: str,
        channel_id: str,
        *,
        params: dict[str, int] | None = None,
        payload: dict[str, object] | None = None,
        messages: bool = True,
    ) -> object:
        resource = f"channels/{channel_id}/messages" if messages else f"channels/{channel_id}"
        response = self._client.request(
            method, f"{API_ROOT}/{resource}", params=params, json=payload
        )
        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise RateLimited("Discord limitó la frecuencia; no se ha reintentado")
        if not response.is_success:
            if method == "POST" and response.is_server_error:
                raise DeliveryUnknown("Discord no confirmó el envío; comprueba el canal")
            raise DiscordError(f"Discord devolvió HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            if method == "POST":
                raise DeliveryUnknown("Discord devolvió un recibo ilegible") from None
            raise DiscordError("Discord devolvió un historial ilegible") from None
