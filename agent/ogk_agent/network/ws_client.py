"""WebSocket client for receiving T08 emergency commands in near real time."""

from __future__ import annotations

from collections.abc import Callable
from http.client import HTTPException
import json
import logging
import random
import ssl
import time
import threading
from typing import Any
from urllib.error import HTTPError, URLError

from websockets.exceptions import (
    ConnectionClosed,
    InvalidStatus,
    InvalidStatusCode,
    WebSocketException,
)
from websockets.sync.client import connect as ws_connect

from agent.ogk_agent.network.device_client import DeviceClient
from agent.ogk_agent.network.tls import PinnedContext, transport_context
from contracts.command_protocol import CommandResult, valid_id

DEFAULT_WS_ENDPOINT = "/ws/device"
DEFAULT_OPEN_TIMEOUT_SEC = 5.0
DEFAULT_CLOSE_TIMEOUT_SEC = 2.0
DEFAULT_RECV_TIMEOUT_SEC = 0.2
DEFAULT_PING_INTERVAL_SEC = 12.0
DEFAULT_PING_TIMEOUT_SEC = 4.0
DEFAULT_BACKOFF_INITIAL_SEC = 1.0
DEFAULT_BACKOFF_MAX_SEC = 30.0
MAX_WS_MESSAGE_BYTES = 65536

logger = logging.getLogger(__name__)


def build_ws_headers(access_token: str) -> dict[str, str]:
    """Build WebSocket handshake headers without putting tokens in the URL."""
    if not isinstance(access_token, str) or not access_token.strip():
        raise ValueError("WebSocket access token must be a non-empty string")
    return {"Authorization": f"Bearer {access_token}"}


def parse_server_message(raw: str | bytes, *, signed_commands: bool = False) -> dict[str, Any]:
    """Validate and decode a JSON text frame sent by the T08 WebSocket server."""
    if not isinstance(raw, str):
        raise ValueError("WebSocket message must be a UTF-8 text frame")
    if len(raw.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
        raise ValueError("WebSocket message exceeds maximum allowed size")

    try:
        message = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("WebSocket message is not valid JSON") from exc

    if not isinstance(message, dict):
        raise ValueError("WebSocket message must be a JSON object")

    msg_type = message.get("type")
    if not isinstance(msg_type, str) or not msg_type.strip():
        raise ValueError("WebSocket message is missing a valid type")

    if msg_type == "command":
        cmd_id = message.get("command_id")
        if not valid_id(cmd_id):
            raise ValueError("Command message requires a positive integer command_id")
        if signed_commands or "signature" in message:
            return message  # Leave the exact signed fields for the verifier.

        cmd_type = message.get("command_type")
        if not isinstance(cmd_type, str) or not cmd_type.strip():
            raise ValueError("Command message requires a non-empty command_type")

        payload = message.get("payload")
        if payload is None and "payload" not in message:
            message = {**message, "payload": {}}
        elif not isinstance(payload, dict):
            raise ValueError("Command payload must be a JSON object")

        created_at = message.get("created_at")
        if created_at is not None and (not isinstance(created_at, str) or not created_at.strip()):
            raise ValueError("Command created_at must be a non-empty string")

    return message


def compute_reconnect_delay(
    attempt: int,
    *,
    base: float = DEFAULT_BACKOFF_INITIAL_SEC,
    cap: float = DEFAULT_BACKOFF_MAX_SEC,
    jitter_ratio: float = 0.2,
    rand: Callable[[], float] = random.random,
) -> float:
    """Compute bounded exponential backoff delay with symmetric jitter."""
    if attempt < 0:
        raise ValueError("attempt must be non-negative")
    if base <= 0 or cap < base:
        raise ValueError("Invalid backoff bounds")
    if not 0.0 <= jitter_ratio <= 1.0:
        raise ValueError("jitter_ratio must be between 0.0 and 1.0")

    raw_delay = min(cap, base * (2 ** min(attempt, 16)))
    if jitter_ratio == 0.0:
        return raw_delay
    factor = 1.0 + jitter_ratio * (2.0 * rand() - 1.0)
    return max(0.05, min(cap, raw_delay * factor))


def is_auth_rejection(exc: BaseException) -> bool:
    """Return True when the server closed or rejected WebSocket due to auth failure."""
    if isinstance(exc, InvalidStatus):
        return exc.response.status_code in (401, 403)
    if isinstance(exc, InvalidStatusCode):
        return exc.status_code in (401, 403)
    if isinstance(exc, ConnectionClosed):
        return exc.rcvd is not None and exc.rcvd.code == 1008
    return False


class DeviceWebSocketClient:
    """Persistent WebSocket client that receives T08 commands and sends pings/acks."""

    def __init__(
        self,
        device: DeviceClient,
        on_command: Callable[[dict[str, Any]], bool | CommandResult | None],
        *,
        endpoint: str = DEFAULT_WS_ENDPOINT,
        ssl_context: ssl.SSLContext | None = None,
        open_timeout: float = DEFAULT_OPEN_TIMEOUT_SEC,
        close_timeout: float = DEFAULT_CLOSE_TIMEOUT_SEC,
        recv_timeout: float = DEFAULT_RECV_TIMEOUT_SEC,
        ping_interval: float = DEFAULT_PING_INTERVAL_SEC,
        ping_timeout: float = DEFAULT_PING_TIMEOUT_SEC,
        backoff_initial: float = DEFAULT_BACKOFF_INITIAL_SEC,
        backoff_max: float = DEFAULT_BACKOFF_MAX_SEC,
        max_message_bytes: int = MAX_WS_MESSAGE_BYTES,
        connect_fn: Callable[..., Any] = ws_connect,
        monotonic: Callable[[], float] = time.monotonic,
        on_ack_ok: Callable[[int], None] | None = None,
        on_state_change: Callable[[str], None] | None = None,
        signed_commands: bool = False,
        on_policy_changed: Callable[[int], None] | None = None,
        applied_version: Callable[[], int | None] | None = None,
        on_server_time: Callable[[str], None] | None = None,
    ) -> None:
        if ping_interval <= 0 or ping_timeout <= 0 or recv_timeout <= 0:
            raise ValueError("WebSocket timeouts and ping interval must be positive")
        ws_url = device.websocket_url(endpoint)
        if ssl_context is not None and not ws_url.startswith("wss://"):
            raise ValueError("ssl_context requires a wss:// WebSocket URL")
        self._device = device
        self._on_command = on_command
        self._endpoint = endpoint
        if ssl_context is not None and not isinstance(ssl_context, PinnedContext):
            raise ValueError("WSS requires an Agent pinned context")
        self._ssl_context = ssl_context
        self._open_timeout = open_timeout
        self._close_timeout = close_timeout
        self._recv_timeout = recv_timeout
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._max_message_bytes = max_message_bytes
        self._connect_fn = connect_fn
        self._monotonic = monotonic
        self._on_ack_ok = on_ack_ok
        self._on_state_change = on_state_change
        self._signed_commands = signed_commands
        self._on_policy_changed = on_policy_changed
        self._applied_version = applied_version
        self._on_server_time = on_server_time
        self._force_ping = False
        self._measure_version = None
        self._sent_at = {}
        self._state = "disconnected"

    def _notify_server_time(self, value: Any) -> None:
        if self._on_server_time is not None and isinstance(value, str) and value.strip():
            try:
                self._on_server_time(value)
            except Exception:
                logger.debug("Server time observer failed", exc_info=True)

    @property
    def state(self) -> str:
        return self._state

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        if self._on_state_change is not None:
            try:
                self._on_state_change(state)
            except Exception:
                logger.exception("WebSocket state listener failed")

    def _open_connection(self, token: str):
        url = self._device.websocket_url(self._endpoint)
        headers = build_ws_headers(token)
        if self._on_policy_changed is not None:
            headers["X-OGK-Policy-Changed"] = "1"
            if self._applied_version:
                headers["X-OGK-Apply-Timing"] = "1"
        kwargs: dict[str, Any] = {
            "additional_headers": headers,
            "open_timeout": self._open_timeout,
            "close_timeout": self._close_timeout,
            "max_size": self._max_message_bytes,
        }
        context = self._ssl_context or transport_context(url)
        if context is not None:
            kwargs["ssl_context"] = context
        return self._connect_fn(url, **kwargs)

    def _handle_message(self, conn: Any, message: dict[str, Any]) -> None:
        msg_type = message["type"]
        if msg_type == "policy_changed":
            version = message.get("version")
            if self._on_policy_changed is not None and valid_id(version):
                self._on_policy_changed(version)
                if message.get("measure_apply") is True and self._applied_version:
                    self._measure_version = max(self._measure_version or 0, version)
            return

        if msg_type == "command":
            cmd_id = message["command_id"]
            if "signature" in message and not self._signed_commands:
                logger.warning("Ignoring signed command id=%s without a command processor", cmd_id)
                return
            logger.info("Received WebSocket command id=%s", cmd_id)
            result = None
            received = time.monotonic()
            try:
                result = self._on_command(message)
            except Exception as error:
                logger.warning("Command handler failed for command_id=%s (%s)", cmd_id, type(error).__name__)
                if self._signed_commands:
                    result = CommandResult(cmd_id, "temporary_failure")

            if isinstance(result, CommandResult) and result.command_id == cmd_id:
                if result.reason == "not_yet_valid" and self._on_server_time is not None:
                    self._force_ping = True
                conn.send(json.dumps(result.message()))
                sent = time.monotonic()
                if len(self._sent_at) >= 128:
                    self._sent_at.pop(next(iter(self._sent_at)))
                self._sent_at[cmd_id] = sent
                logger.info("Command id=%s result=%s sent process_ms=%.1f", cmd_id,
                            result.reason or "ack", (sent-received)*1000)
            elif result is True and not self._signed_commands:
                conn.send(json.dumps({"type": "ack", "command_id": cmd_id}))
            return

        if msg_type in ("ack_ok", "nack_ok") and type(message.get("command_id")) is int:
            sent = self._sent_at.pop(message["command_id"], None)
            if sent is not None:
                logger.info("Command id=%s %s roundtrip_ms=%.1f", message["command_id"], msg_type,
                            (time.monotonic() - sent)*1000)
        if msg_type == "ack_ok":
            cmd_id = message.get("command_id")
            if type(cmd_id) is int and self._on_ack_ok is not None:
                self._on_ack_ok(cmd_id)
            logger.info("Server confirmed command ACK id=%s", cmd_id)
            return
        if msg_type == "nack_ok":
            logger.info("Server confirmed command NACK id=%s", message.get("command_id"))
            return

        if msg_type == "error":
            logger.warning("WebSocket server reported error: %s", message.get("detail"))
            return

        if msg_type != "pong":
            logger.debug("Ignoring unrecognized WebSocket message type=%s", msg_type)

    def _serve_connection(self, conn: Any, stop_event: threading.Event) -> None:
        self._sent_at.clear()
        self._measure_version = None
        self._force_ping = False
        self._set_state("connected")
        response = getattr(conn, "response", None)
        headers = getattr(response, "headers", None)
        if headers is not None:
            self._notify_server_time(headers.get("x-ogk-server-time"))
        logger.info("WebSocket connected for device_id=%s", self._device.device_id)
        now = self._monotonic()
        next_ping_at = now + self._ping_interval
        awaiting_pong = False
        ping_sent_at = 0.0

        while not stop_event.is_set():
            now = self._monotonic()
            if self._measure_version is not None:
                applied = self._applied_version()
                if applied is not None and applied >= self._measure_version:
                    conn.send(json.dumps({"type": "policy_applied", "version": self._measure_version}))
                    logger.info("Policy components ready version=%s applied=%s", self._measure_version, applied)
                    self._measure_version = None
            if awaiting_pong:
                remaining = (ping_sent_at + self._ping_timeout) - now
                if remaining <= 0:
                    raise TimeoutError("WebSocket pong timed out")
                step_timeout = min(self._recv_timeout, remaining)
            else:
                if self._force_ping:
                    self._force_ping = False
                    remaining = 0.0
                else:
                    remaining = next_ping_at - now
                if remaining <= 0:
                    ping_msg: dict[str, Any] = {"type": "ping"}
                    if self._applied_version is not None:
                        current_applied = self._applied_version()
                        if type(current_applied) is int and current_applied > 0:
                            ping_msg["applied_policy_version"] = current_applied
                    conn.send(json.dumps(ping_msg))
                    awaiting_pong = True
                    ping_sent_at = now
                    step_timeout = min(self._recv_timeout, self._ping_timeout)
                else:
                    step_timeout = min(self._recv_timeout, remaining)

            try:
                raw = conn.recv(timeout=max(0.01, step_timeout))
            except TimeoutError:
                continue

            try:
                message = parse_server_message(raw, signed_commands=self._signed_commands)
            except ValueError as exc:
                logger.warning("Ignored invalid WebSocket message: %s", exc)
                continue

            now = self._monotonic()
            if message["type"] == "pong":
                self._notify_server_time(message.get("server_time"))
                awaiting_pong = False
                next_ping_at = now + self._ping_interval
                continue

            if not awaiting_pong:
                next_ping_at = now + self._ping_interval
            self._handle_message(conn, message)

    def _try_refresh_after_auth_error(self, failed_token: str) -> str | None:
        try:
            return self._device.refresh_access_token(failed_token=failed_token)
        except HTTPError as exc:
            exc.close()
            logger.warning("WebSocket token refresh rejected (HTTP %s)", exc.code)
            self._set_state("auth_failed" if exc.code in (401, 403) else "disconnected")
        except (OSError, HTTPException, URLError, ValueError) as exc:
            logger.warning("WebSocket token refresh failed (%s)", type(exc).__name__)
            self._set_state("disconnected")
        return None

    def run_forever(self, stop_event: threading.Event) -> None:
        """Maintain the WebSocket session until stop_event is set."""
        attempt = 0
        fresh_token_from_refresh: str | None = None

        while not stop_event.is_set():
            self._set_state("connecting")
            token = self._device.get_access_token()
            try:
                with self._open_connection(token) as conn:
                    attempt = 0
                    fresh_token_from_refresh = None
                    self._serve_connection(conn, stop_event)
                    if stop_event.is_set():
                        break
            except Exception as exc:
                if stop_event.is_set():
                    break
                if is_auth_rejection(exc):
                    self._set_state("auth_failed")
                    if token != fresh_token_from_refresh:
                        new_token = self._try_refresh_after_auth_error(token)
                        if new_token is not None and new_token != token:
                            fresh_token_from_refresh = new_token
                            attempt = 0
                            continue
                    logger.warning("WebSocket authentication rejected (%s)", type(exc).__name__)
                elif isinstance(exc, (OSError, TimeoutError, WebSocketException, EOFError)):
                    self._set_state("disconnected")
                    fresh_token_from_refresh = None
                    logger.warning("WebSocket connection error (%s)", type(exc).__name__)
                else:
                    raise

            if stop_event.is_set():
                break
            delay = compute_reconnect_delay(
                attempt,
                base=self._backoff_initial,
                cap=self._backoff_max,
            )
            attempt += 1
            if stop_event.wait(delay):
                break

        self._set_state("stopped")


def run_ws_client(
    device: DeviceClient,
    stop_event: threading.Event,
    on_command: Callable[[dict[str, Any]], bool | CommandResult | None],
    **kwargs: Any,
) -> None:
    """Run DeviceWebSocketClient until stop_event is signaled."""
    DeviceWebSocketClient(device, on_command=on_command, **kwargs).run_forever(stop_event)
