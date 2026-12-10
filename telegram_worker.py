"""Telethon userbot worker running on a dedicated background asyncio thread."""

from __future__ import annotations

import asyncio
import queue
import random
import threading
import uuid
from pathlib import Path
from typing import Any

from telethon import TelegramClient, events
from telethon.errors import (
    FloodWaitError,
    MediaCaptionTooLongError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl import types

from config_manager import ConfigManager
from database import DealDatabase
from link_engine import process_deal_message

BASE_DIR = Path(__file__).resolve().parent
SESSION_PATH = BASE_DIR / "ak_pixel_deals"
TMP_MEDIA_DIR = BASE_DIR / "tmp_media"


class EventBroadcaster:
    """Thread-safe pub/sub queue for Server-Sent Events (SSE) on the dashboard."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event_type: str, payload: Any) -> None:
        msg = {"type": event_type, "payload": payload}
        with self._lock:
            dead: list[queue.Queue[dict[str, Any]]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)


class TelegramAutomationManager:
    """Coordinates Telethon session authentication, channel monitoring, and deal reposting."""

    def __init__(
        self,
        config_manager: ConfigManager,
        database: DealDatabase,
        broadcaster: EventBroadcaster,
    ) -> None:
        self.config_manager = config_manager
        self.db = database
        self.broadcaster = broadcaster

        TMP_MEDIA_DIR.mkdir(parents=True, exist_ok=True)

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="TelethonWorker")
        self._thread.start()

        self._state_lock = threading.Lock()
        self._status = "stopped"  # stopped | connecting | running | auth_required | error
        self._status_message = "Idle"
        self._client: TelegramClient | None = None
        self._client_creds: tuple[int, str] | None = None
        self._handler_ref: Any = None
        self._target_entity: Any = None
        self._channel_names: dict[int, str] = {}
        self._stop_event: asyncio.Event | None = None

        # Pending interactive login state
        self._pending_phone: str = ""
        self._phone_code_hash: str = ""
        self._code_requested: bool = False
        self._needs_2fa: bool = False
        self._authorized_user: dict[str, Any] | None = None

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._stop_event = asyncio.Event()
        self._loop.run_forever()

    def _run_coro(self, coro: Any, timeout: float = 30.0) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    def _set_status(self, status: str, message: str) -> None:
        with self._state_lock:
            self._status = status
            self._status_message = message
        self.broadcaster.publish("status", self.get_status_snapshot())

    def _log_event(
        self,
        source_channel: str,
        title_or_link: str,
        original_link: str,
        converted_link: str,
        status: str,
        details: str = "",
    ) -> None:
        entry = self.db.add_log(
            source_channel=source_channel,
            title_or_link=title_or_link,
            original_link=original_link,
            converted_link=converted_link,
            status=status,
            details=details,
        )
        self.broadcaster.publish("log", entry)
        self.broadcaster.publish("stats", self.db.get_stats())

    def get_status_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "status": self._status,
                "status_message": self._status_message,
                "authorized": self._authorized_user is not None,
                "user": self._authorized_user,
                "code_requested": self._code_requested,
                "needs_2fa": self._needs_2fa,
                "pending_phone": self._pending_phone,
                "session_exists": Path(f"{SESSION_PATH}.session").exists(),
            }

    async def _ensure_client(self, api_id: int, api_hash: str) -> TelegramClient:
        if self._client is not None and self._client_creds == (api_id, api_hash):
            if not self._client.is_connected():
                await self._client.connect()
            return self._client

        if self._client is not None:
            try:
                if self._handler_ref is not None:
                    self._client.remove_event_handler(self._handler_ref)
                    self._handler_ref = None
                await self._client.disconnect()
            except Exception:
                pass

        client = TelegramClient(str(SESSION_PATH), api_id, api_hash, loop=self._loop)
        await client.connect()
        self._client = client
        self._client_creds = (api_id, api_hash)
        return client

    @staticmethod
    def _parse_api_creds(api_id_raw: Any, api_hash_raw: Any) -> tuple[int, str]:
        try:
            api_id = int(str(api_id_raw).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("API ID must be a valid integer from my.telegram.org") from exc
        api_hash = str(api_hash_raw or "").strip()
        if not api_hash or len(api_hash) < 16:
            raise ValueError("API Hash is missing or invalid")
        return api_id, api_hash

    @staticmethod
    def _user_dict(me: types.User | None) -> dict[str, Any] | None:
        if me is None:
            return None
        return {
            "id": me.id,
            "username": f"@{me.username}" if me.username else "",
            "first_name": me.first_name or "",
            "phone": me.phone or "",
        }

    def check_auth(self) -> dict[str, Any]:
        cfg = self.config_manager.get()
        if not cfg.get("api_id") or not cfg.get("api_hash"):
            with self._state_lock:
                self._authorized_user = None
            return self.get_status_snapshot()
        try:
            return self._run_coro(self._check_auth_async(cfg), timeout=20.0)
        except Exception as exc:
            return {**self.get_status_snapshot(), "auth_error": str(exc)}

    async def _check_auth_async(self, cfg: dict[str, Any]) -> dict[str, Any]:
        api_id, api_hash = self._parse_api_creds(cfg.get("api_id"), cfg.get("api_hash"))
        client = await self._ensure_client(api_id, api_hash)
        if await client.is_user_authorized():
            me = await client.get_me()
            with self._state_lock:
                self._authorized_user = self._user_dict(me)
                self._code_requested = False
                self._needs_2fa = False
        else:
            with self._state_lock:
                self._authorized_user = None
        return self.get_status_snapshot()

    def send_login_code(self, api_id_raw: Any, api_hash_raw: Any, phone_raw: str) -> dict[str, Any]:
        api_id, api_hash = self._parse_api_creds(api_id_raw, api_hash_raw)
        phone = (phone_raw or "").strip()
        if not phone:
            raise ValueError("Phone number is required (e.g. +919876543210)")
        return self._run_coro(self._send_login_code_async(api_id, api_hash, phone), timeout=25.0)

    async def _send_login_code_async(self, api_id: int, api_hash: str, phone: str) -> dict[str, Any]:
        client = await self._ensure_client(api_id, api_hash)
        if await client.is_user_authorized():
            me = await client.get_me()
            with self._state_lock:
                self._authorized_user = self._user_dict(me)
                self._code_requested = False
                self._needs_2fa = False
            return {"ok": True, "already_authorized": True, "state": self.get_status_snapshot()}

        sent = await client.send_code_request(phone)
        with self._state_lock:
            self._pending_phone = phone
            self._phone_code_hash = sent.phone_code_hash
            self._code_requested = True
            self._needs_2fa = False
        self.broadcaster.publish("status", self.get_status_snapshot())
        return {
            "ok": True,
            "already_authorized": False,
            "message": f"Verification code sent to {phone}",
            "state": self.get_status_snapshot(),
        }

    def verify_login_code(self, code: str, password: str = "") -> dict[str, Any]:
        return self._run_coro(self._verify_login_code_async(code.strip(), password), timeout=25.0)

    async def _verify_login_code_async(self, code: str, password: str) -> dict[str, Any]:
        if self._client is None:
            raise ValueError("Request a login code first.")
        client = self._client
        if not client.is_connected():
            await client.connect()

        try:
            if self._needs_2fa:
                if not password:
                    raise ValueError("Two-Step Verification (2FA) password is required.")
                await client.sign_in(password=password)
            else:
                if not code:
                    raise ValueError("Enter the OTP code sent to your Telegram app.")
                await client.sign_in(
                    phone=self._pending_phone,
                    code=code,
                    phone_code_hash=self._phone_code_hash,
                )
        except SessionPasswordNeededError:
            with self._state_lock:
                self._needs_2fa = True
            self.broadcaster.publish("status", self.get_status_snapshot())
            return {
                "ok": False,
                "needs_2fa": True,
                "message": "2FA enabled on this account. Enter your Telegram cloud password.",
                "state": self.get_status_snapshot(),
            }
        except (PhoneCodeInvalidError, PhoneCodeExpiredError) as exc:
            raise ValueError(f"Telegram rejected the code: {exc}") from exc

        me = await client.get_me()
        with self._state_lock:
            self._authorized_user = self._user_dict(me)
            self._code_requested = False
            self._needs_2fa = False
            if self._status == "auth_required":
                self._status = "stopped"
                self._status_message = "Authenticated. Ready to start."
        self._log_event("System", "Telegram Session", "", "", "System", "Userbot session authenticated")
        self.broadcaster.publish("status", self.get_status_snapshot())
        return {"ok": True, "message": "Signed in successfully!", "state": self.get_status_snapshot()}

    def logout(self) -> dict[str, Any]:
        if self._status == "running":
            self.stop()
        return self._run_coro(self._logout_async(), timeout=20.0)

    async def _logout_async(self) -> dict[str, Any]:
        if self._client is not None:
            try:
                if not self._client.is_connected():
                    await self._client.connect()
                await self._client.log_out()
            except Exception:
                await self._client.disconnect()
            self._client = None
            self._client_creds = None

        with self._state_lock:
            self._authorized_user = None
            self._code_requested = False
            self._needs_2fa = False
            self._status = "stopped"
            self._status_message = "Logged out"
        self.broadcaster.publish("status", self.get_status_snapshot())
        return {"ok": True, "state": self.get_status_snapshot()}

    def start(self) -> dict[str, Any]:
        with self._state_lock:
            if self._status in {"running", "connecting"}:
                return {"ok": True, "message": "Automation is already active.", "state": self.get_status_snapshot()}
        return self._run_coro(self._start_async(), timeout=40.0)

    async def _start_async(self) -> dict[str, Any]:
        cfg = self.config_manager.get()
        try:
            api_id, api_hash = self._parse_api_creds(cfg.get("api_id"), cfg.get("api_hash"))
        except ValueError as exc:
            self._set_status("error", str(exc))
            return {"ok": False, "error": str(exc), "state": self.get_status_snapshot()}

        sources = cfg.get("source_channels") or []
        target = cfg.get("target_channel") or ""
        if not sources:
            msg = "Add at least one Source Channel before starting."
            self._set_status("error", msg)
            return {"ok": False, "error": msg, "state": self.get_status_snapshot()}
        if not target:
            msg = "Target Channel is required."
            self._set_status("error", msg)
            return {"ok": False, "error": msg, "state": self.get_status_snapshot()}

        self._set_status("connecting", "Connecting to Telegram...")

        try:
            client = await self._ensure_client(api_id, api_hash)
            if not await client.is_user_authorized():
                with self._state_lock:
                    self._authorized_user = None
                self._set_status("auth_required", "Sign in with your phone OTP in the Telegram Auth panel.")
                return {
                    "ok": False,
                    "error": "Telegram session not authorized yet. Complete OTP login first.",
                    "state": self.get_status_snapshot(),
                }

            me = await client.get_me()
            with self._state_lock:
                self._authorized_user = self._user_dict(me)

            # Resolve target channel
            target_ref: Any = int(target) if target.lstrip("-").isdigit() else target
            self._target_entity = await client.get_entity(target_ref)

            # Resolve source channels
            resolved_chats: list[Any] = []
            channel_names: dict[int, str] = {}
            for src in sources:
                try:
                    src_ref: Any = int(src) if src.lstrip("-").isdigit() else src
                    entity = await client.get_entity(src_ref)
                    resolved_chats.append(entity)
                    username = getattr(entity, "username", None)
                    title = getattr(entity, "title", None)
                    label = f"@{username}" if username else (title or src)
                    channel_names[entity.id] = label
                except Exception as exc:
                    self._log_event(src, "Channel Resolve", "", "", "Error", f"Could not access {src}: {exc}")

            if not resolved_chats:
                msg = "None of the configured source channels could be resolved."
                self._set_status("error", msg)
                return {"ok": False, "error": msg, "state": self.get_status_snapshot()}

            if self._handler_ref is not None:
                client.remove_event_handler(self._handler_ref)

            if self._stop_event is not None:
                self._stop_event.clear()

            self._channel_names = channel_names

            async def _on_new_message(event: events.NewMessage.Event) -> None:
                await self._handle_new_message(event)

            self._handler_ref = _on_new_message
            client.add_event_handler(_on_new_message, events.NewMessage(chats=resolved_chats))

            watched = ", ".join(channel_names.values())
            self._set_status("running", f"Monitoring {len(resolved_chats)} channel(s) -> {target}")
            self._log_event("System", f"Monitoring started ({watched})", "", target, "System", "Userbot online")
            return {"ok": True, "state": self.get_status_snapshot()}

        except Exception as exc:
            self._set_status("error", f"Failed to start: {exc}")
            self._log_event("System", "Startup", "", "", "Error", str(exc))
            return {"ok": False, "error": str(exc), "state": self.get_status_snapshot()}

    def stop(self) -> dict[str, Any]:
        return self._run_coro(self._stop_async(), timeout=15.0)

    async def _stop_async(self) -> dict[str, Any]:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._client is not None and self._handler_ref is not None:
            try:
                self._client.remove_event_handler(self._handler_ref)
            except Exception:
                pass
            self._handler_ref = None
        self._set_status("stopped", "Automation stopped")
        self._log_event("System", "Monitoring stopped", "", "", "System", "Stopped by user")
        return {"ok": True, "state": self.get_status_snapshot()}

    async def _handle_new_message(self, event: events.NewMessage.Event) -> None:
        if self._status != "running":
            return

        chat_id = getattr(event.chat_id, "real_id", None) or abs(event.chat_id or 0)
        # Telethon PeerChannel entity.id matches positive chat id while event.chat_id can be -100...
        source_label = (
            self._channel_names.get(event.chat_id)
            or self._channel_names.get(chat_id)
            or self._channel_names.get(int(str(abs(event.chat_id or 0)).removeprefix("100")) if event.chat_id else 0)
            or str(event.chat_id)
        )
        if hasattr(event, "chat") and event.chat is not None:
            uname = getattr(event.chat, "username", None)
            if uname:
                source_label = f"@{uname}"
            elif getattr(event.chat, "title", None):
                source_label = event.chat.title

        msg = event.message
        raw_text = msg.raw_text or ""
        entities = msg.entities or []

        if not raw_text and not msg.media:
            return

        cfg = self.config_manager.get()

        try:
            result = await asyncio.to_thread(process_deal_message, raw_text, cfg, entities)
        except Exception as exc:
            self._log_event(source_label, "(Processing Error)", "", "", "Error", str(exc))
            return

        if not result.should_post:
            self._log_event(
                source_label,
                result.title_preview or "(Filtered Message)",
                result.primary_original_link,
                result.primary_converted_link,
                "Skipped",
                result.skip_reason,
            )
            return

        dedupe_hours = int(cfg.get("dedupe_hours", 72))
        for deal_key, _, orig_url, conv_url in result.deal_keys:
            if self.db.is_duplicate(deal_key, dedupe_hours):
                self._log_event(
                    source_label,
                    result.title_preview,
                    orig_url,
                    conv_url,
                    "Skipped",
                    f"Duplicate deal ({deal_key})",
                )
                return

        # Natural random delay before posting (cancellable on Stop)
        delay_min = int(cfg.get("delay_min", 5))
        delay_max = int(cfg.get("delay_max", 15))
        if delay_max > 0:
            delay = random.uniform(delay_min, max(delay_min, delay_max))
            if self._stop_event is not None and delay > 0:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    return  # Stopped while waiting
                except asyncio.TimeoutError:
                    pass

        if self._status != "running":
            return

        # Re-check deduplication after delay to prevent cross-channel race duplicates
        for deal_key, _, orig_url, conv_url in result.deal_keys:
            if self.db.is_duplicate(deal_key, dedupe_hours):
                self._log_event(
                    source_label,
                    result.title_preview,
                    orig_url,
                    conv_url,
                    "Skipped",
                    f"Duplicate deal ({deal_key})",
                )
                return

        downloaded_path: str | None = None
        try:
            has_media = bool(
                msg.photo
                or msg.video
                or (msg.document and not isinstance(msg.media, types.MessageMediaWebPage))
            )

            if has_media:
                target_file = TMP_MEDIA_DIR / f"deal_{uuid.uuid4().hex}"
                downloaded_path = await self._client.download_media(msg, file=str(target_file))

            if downloaded_path:
                try:
                    await self._client.send_file(
                        self._target_entity,
                        downloaded_path,
                        caption=result.cleaned_text,
                    )
                except MediaCaptionTooLongError:
                    await self._client.send_file(self._target_entity, downloaded_path)
                    if result.cleaned_text:
                        await self._client.send_message(
                            self._target_entity,
                            result.cleaned_text,
                            link_preview=False,
                        )
            else:
                await self._client.send_message(
                    self._target_entity,
                    result.cleaned_text,
                    link_preview=True,
                )

            for deal_key, deal_type, orig_url, conv_url in result.deal_keys:
                self.db.record_deal(deal_key, deal_type, source_label, orig_url, conv_url)

            self._log_event(
                source_label,
                result.title_preview,
                result.primary_original_link,
                result.primary_converted_link,
                "Posted",
                f"Reposted to {cfg.get('target_channel')}",
            )
        except FloodWaitError as exc:
            self._log_event(
                source_label,
                result.title_preview,
                result.primary_original_link,
                result.primary_converted_link,
                "Error",
                f"Telegram FloodWait: retry after {exc.seconds}s",
            )
        except Exception as exc:
            self._log_event(
                source_label,
                result.title_preview,
                result.primary_original_link,
                result.primary_converted_link,
                "Error",
                str(exc),
            )
        finally:
            if downloaded_path:
                try:
                    Path(downloaded_path).unlink(missing_ok=True)
                except OSError:
                    pass
