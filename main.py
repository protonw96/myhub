#!/usr/bin/env python3
"""AniVox Monitor v4.6.0 (Anti-Freeze Architecture & Direct Anime ID Links & Force Bridge Chat)."""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import logging
import os
import re
import signal
import socket
import socketserver
import ssl
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

APP_NAME = "AniVox Monitor"
VERSION = "4.6.0"
CONFIG_PATH = Path(__file__).with_name("anivox_monitor.json")
LOG_PATH = Path(__file__).with_name("anivox_monitor.log")
PROFILE_RE = re.compile(
    r"^https?://(?:www\.)?anivox\.fun/profile/([0-9]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
ALLOWED_INTERVALS = (1, 5, 10, 15, 20, 25, 30)
DEFAULT_INTERVAL = 10
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10; Mobile) AppleWebKit/537.36 "
    "Chrome/124.0 Mobile Safari/537.36 AniVoxMonitor/4.5"
)

logger = logging.getLogger(APP_NAME)

TELEGRAM_KEYBOARD = {
    "keyboard": [
        ["📊 Проверить всех", "🌐 Открыть сайт-отчет"],
        ["👥 Мои профили", "➕ Добавить", "🗑 Удалить"],
        ["📌 Панель", "🗓 Сегодня", "🔔 Серии"],
        ["📈 История", "🎭 Друзья"],
        ["⚙️ Настройки", "🔕 Уведомления"],
        ["💬 Связать всех в чат", "🚪 Завершить чат"],
        ["⏸ Пауза", "▶️ Продолжить"]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": False,
}

def almaty_tz() -> timezone:
    return timezone(timedelta(hours=5), name="ALMT")

def almaty_now() -> str:
    return datetime.now(almaty_tz()).isoformat(timespec="seconds")

def compact(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()

def mask_secret(value: str) -> str:
    return "не задан" if not value else f"{value[:4]}…{value[-4:]}"

def save_json(path: Path, data: dict[str, Any]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass

def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать настройки: %s", exc)
        return {}

def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in {"1", "true", "yes", "да", "д"}
    return default

def normalize_profile_url(value: str) -> tuple[str, str]:
    candidate = value.strip()
    if not candidate.startswith(("http://", "https://")):
        candidate = "https://" + candidate
    parsed = urllib.parse.urlparse(candidate)
    normalized = urllib.parse.urlunparse(
        ("https", parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", "")
    )
    match = PROFILE_RE.match(normalized)
    if not match:
        raise ValueError(
            "Нужна ссылка вида https://anivox.fun/profile/27788"
        )
    return normalized, match.group(1)

def parse_bool(value: Any, default: bool = False) -> bool:
    return as_bool(value, default)

def fetch_anime_info(title: str) -> dict[str, Any]:
    """Запрашивает жанры и ID аниме через открытый API Shikimori (без зависаний)."""
    if not title or title.lower() in ["неизвестно", "тайтл"]:
        return {"genres": [], "id": ""}
    try:
        time.sleep(1) # Защита от бана по IP от Shikimori
        search_url = f"https://shikimori.one/api/animes?search={urllib.parse.quote(title)}&limit=1"
        req = urllib.request.Request(search_url, headers={"User-Agent": DEFAULT_USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not data:
                return {"genres": [], "id": ""}
            anime_id = str(data[0]["id"])
            
        detail_url = f"https://shikimori.one/api/animes/{anime_id}"
        req2 = urllib.request.Request(detail_url, headers={"User-Agent": DEFAULT_USER_AGENT})
        with urllib.request.urlopen(req2, timeout=10) as resp2:
            detail_data = json.loads(resp2.read().decode("utf-8"))
            genres = [g.get("russian") or g.get("name") for g in detail_data.get("genres", [])]
            return {"genres": genres, "id": anime_id}
    except Exception as e:
        logger.warning(f"Ошибка Shikimori API для '{title}': {e}")
        return {"genres": [], "id": ""}

def background_fetch_info(title: str, anime_cache: dict, store_path: Path) -> None:
    """Фоновая функция для поиска жанров и ID без лагов бота."""
    if title in anime_cache and isinstance(anime_cache[title], dict) and anime_cache[title].get("id"):
        return
        
    info = fetch_anime_info(title)
    anime_cache[title] = info
    raw = load_json(store_path)
    raw["anime_cache"] = anime_cache
    save_json(store_path, raw)

def get_anime_data(title: str, cache: dict) -> tuple[str, str]:
    """Возвращает (строка_жанров, прямая_ссылка_anivox_через_id)"""
    cached = cache.get(title)
    genres_str = "-"
    link = "https://anivox.fun" # Резервная ссылка, если ничего не найдено
    
    if isinstance(cached, dict):
        genres_str = ", ".join(cached.get("genres", [])) or "-"
        if cached.get("id"):
            link = f"https://anivox.fun/anime/{cached['id']}"
    elif isinstance(cached, list):
        genres_str = ", ".join(cached) or "-"
        
    return genres_str, link

@dataclass
class Profile:
    url: str
    profile_id: str
    label: str = ""
    last_signature: str = ""
    last_check: str = ""
    last_ok: bool = False
    last_error: str = ""
    last_status: str = ""
    avatar: str = ""
    nickname: str = ""
    last_level: str = ""
    notify_enabled: bool = True
    last_active_ts: float = 0.0
    absent_alerted: bool = False
    marathon_start: float = 0.0

@dataclass
class Settings:
    interval_minutes: int = DEFAULT_INTERVAL
    auto_cleanup_days: int = 15
    notify_on_change: bool = True
    notify_on_online: bool = True
    notify_on_offline: bool = True
    notify_on_title: bool = True
    notify_on_errors: bool = False
    request_timeout: int = 20
    min_request_gap_seconds: int = 5
    quiet_enabled: bool = False
    quiet_start: int = 0
    quiet_end: int = 8
    daily_digest: bool = True
    digest_hour: int = 21
    notify_on_watch: bool = True
    notify_on_level: bool = True
    notify_on_nick: bool = True
    notify_on_avatar: bool = False
    notify_on_new_title: bool = False
    notify_on_session_end: bool = False
    notify_on_marathon: bool = False
    marathon_hours: int = 3
    notify_on_return: bool = True
    notify_on_absent: bool = False
    absent_days: int = 7
    notify_on_group: bool = False
    notify_on_episode: bool = True
    notify_on_other_dub: bool = True
    notify_on_outage: bool = True
    weekly_digest: bool = False

class Store:
    def __init__(self, path: Path) -> None:
        raw = load_json(path)
        self.path = path
        self.token = (os.environ.get("ANIVOX_BOT_TOKEN") or str(raw.get("token", ""))).strip()
        self.chat_id = str(raw.get("chat_id", "")).strip()
        
        self.allowed_users: list[str] = raw.get("allowed_users", [])
        if self.chat_id and self.chat_id not in self.allowed_users:
            self.allowed_users.append(self.chat_id)
            
        self.anime_cache: dict[str, Any] = raw.get("anime_cache", {})

        raw_settings = raw.get("settings", {})
        raw_settings = raw_settings if isinstance(raw_settings, dict) else {}
        interval = int(raw_settings.get("interval_minutes", DEFAULT_INTERVAL))
        if interval not in ALLOWED_INTERVALS:
            interval = DEFAULT_INTERVAL
            
        self.settings = Settings(
            interval_minutes=interval,
            auto_cleanup_days=int(raw_settings.get("auto_cleanup_days", 15)),
            notify_on_change=as_bool(raw_settings.get("notify_on_change"), True),
            notify_on_online=as_bool(raw_settings.get("notify_on_online"), True),
            notify_on_offline=as_bool(raw_settings.get("notify_on_offline"), True),
            notify_on_title=as_bool(raw_settings.get("notify_on_title"), True),
            notify_on_errors=as_bool(raw_settings.get("notify_on_errors"), False),
            request_timeout=max(5, min(90, int(raw_settings.get("request_timeout", 20)))),
            quiet_enabled=as_bool(raw_settings.get("quiet_enabled"), False),
            quiet_start=int(raw_settings.get("quiet_start", 0)) % 24,
            quiet_end=int(raw_settings.get("quiet_end", 8)) % 24,
            daily_digest=as_bool(raw_settings.get("daily_digest"), True),
            digest_hour=int(raw_settings.get("digest_hour", 21)) % 24,
            notify_on_watch=as_bool(raw_settings.get("notify_on_watch"), True),
            notify_on_level=as_bool(raw_settings.get("notify_on_level"), True),
            notify_on_nick=as_bool(raw_settings.get("notify_on_nick"), True),
            notify_on_avatar=as_bool(raw_settings.get("notify_on_avatar"), False),
            notify_on_new_title=as_bool(raw_settings.get("notify_on_new_title"), False),
            notify_on_session_end=as_bool(raw_settings.get("notify_on_session_end"), False),
            notify_on_marathon=as_bool(raw_settings.get("notify_on_marathon"), False),
            marathon_hours=max(1, min(24, int(raw_settings.get("marathon_hours", 3)))),
            notify_on_return=as_bool(raw_settings.get("notify_on_return"), True),
            notify_on_absent=as_bool(raw_settings.get("notify_on_absent"), False),
            absent_days=max(1, min(90, int(raw_settings.get("absent_days", 7)))),
            notify_on_group=as_bool(raw_settings.get("notify_on_group"), False),
            notify_on_episode=as_bool(raw_settings.get("notify_on_episode"), True),
            notify_on_other_dub=as_bool(raw_settings.get("notify_on_other_dub"), True),
            notify_on_outage=as_bool(raw_settings.get("notify_on_outage"), True),
            weekly_digest=as_bool(raw_settings.get("weekly_digest"), False),
            min_request_gap_seconds=max(
                1, min(300, int(raw_settings.get("min_request_gap_seconds", 5)))
            ),
        )
        
        self.profiles: dict[str, Profile] = {}
        raw_profiles = raw.get("profiles", [])
        if isinstance(raw_profiles, list):
            for item in raw_profiles:
                if not isinstance(item, dict):
                    continue
                try:
                    profile = Profile(
                        url=str(item["url"]),
                        profile_id=str(item["profile_id"]),
                        label=str(item.get("label", "")),
                        last_signature=str(item.get("last_signature", "")),
                        last_check=str(item.get("last_check", "")),
                        last_ok=as_bool(item.get("last_ok"), False),
                        last_error=str(item.get("last_error", "")),
                        last_status=str(item.get("last_status", "")),
                        avatar=str(item.get("avatar", "")),
                        nickname=str(item.get("nickname", "")),
                        last_level=str(item.get("last_level", "")),
                        notify_enabled=as_bool(item.get("notify_enabled"), True),
                        last_active_ts=float(item.get("last_active_ts", 0) or 0),
                        absent_alerted=as_bool(item.get("absent_alerted"), False),
                        marathon_start=float(item.get("marathon_start", 0) or 0),
                    )
                except (KeyError, TypeError):
                    continue
                self.profiles[profile.profile_id] = profile
                
        self.history: dict[str, list[dict[str, Any]]] = {}
        raw_history = raw.get("history", {})
        if isinstance(raw_history, dict):
            for profile_id, entries in raw_history.items():
                if isinstance(entries, list):
                    cleaned_entries = []
                    for item in entries:
                        if not isinstance(item, dict):
                            continue
                        if not cleaned_entries:
                            cleaned_entries.append(item)
                        else:
                            last_item = cleaned_entries[-1]
                            if (last_item.get("presence") != item.get("presence") or
                                last_item.get("nickname") != item.get("nickname") or
                                last_item.get("level") != item.get("level") or
                                last_item.get("title") != item.get("title")):
                                cleaned_entries.append(item)
                    self.history[str(profile_id)] = cleaned_entries[-500:]

        panel = raw.get("panel", {})
        self.panel: dict[str, Any] = panel if isinstance(panel, dict) else {}
        mutes = raw.get("mutes", {})
        self.mutes: dict[str, float] = {
            str(k): float(v) for k, v in mutes.items() if isinstance(v, (int, float))
        } if isinstance(mutes, dict) else {}
        tracked = raw.get("tracked", {})
        self.tracked: dict[str, dict[str, Any]] = {
            str(k): v for k, v in tracked.items() if isinstance(v, dict)
        } if isinstance(tracked, dict) else {}
        pending = raw.get("pending_quiet", [])
        self.pending_quiet: list[str] = [str(x) for x in pending] if isinstance(pending, list) else []
        self.last_digest_date: str = str(raw.get("last_digest_date", ""))
        self.last_weekly_date: str = str(raw.get("last_weekly_date", ""))

    def save(self) -> None:
        save_json(
            self.path,
            {
                "panel": self.panel,
                "mutes": self.mutes,
                "tracked": self.tracked,
                "pending_quiet": self.pending_quiet[-50:],
                "last_digest_date": self.last_digest_date,
                "last_weekly_date": self.last_weekly_date,
                "token": self.token,
                "chat_id": self.chat_id,
                "allowed_users": self.allowed_users,
                "anime_cache": self.anime_cache,
                "settings": asdict(self.settings),
                "profiles": [asdict(p) for p in self.profiles.values()],
                "history": self.history,
            },
        )

    def add_history(
        self,
        profile_id: str,
        result: "FetchResult",
        changes: list[str],
    ) -> None:
        if not result.ok:
            return
            
        if not changes:
            return

        entries = self.history.setdefault(profile_id, [])
        if entries:
            last_entry = entries[-1]
            if (last_entry.get("presence") == result.presence and 
                last_entry.get("nickname") == result.nickname and 
                last_entry.get("level") == result.level and
                last_entry.get("title") == result.title):
                return

        # Запускаем фоновый поиск ID, если тайтла нет в кэше
        if result.title:
            cached = self.anime_cache.get(result.title)
            if not cached or (isinstance(cached, dict) and not cached.get("id")) or isinstance(cached, list):
                if not isinstance(cached, dict):
                    self.anime_cache[result.title] = {"genres": [], "id": ""}
                threading.Thread(target=background_fetch_info, args=(result.title, self.anime_cache, self.path), daemon=True).start()

        entries.append(
            {
                "checked_at": result.checked_at,
                "ok": result.ok,
                "nickname": result.nickname,
                "level": result.level,
                "presence": result.presence,
                "title": result.title,
                "signature": result.signature,
                "changes": changes,
                "error": result.error,
            }
        )
        self.history[profile_id] = entries[-500:]

class TelegramError(RuntimeError):
    pass

class TelegramClient:
    def __init__(self, token: str, timeout: int = 30) -> None:
        self.token = token.strip()
        self.timeout = timeout
        self.base_url = f"https://api.telegram.org/bot{self.token}/"
        self.offset = 0

    def request(self, method: str, payload: Optional[dict[str, Any]] = None) -> Any:
        body = urllib.parse.urlencode(payload or {}).encode()
        request = urllib.request.Request(
            self.base_url + method,
            data=body,
            headers={"User-Agent": f"{APP_NAME}/{VERSION}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise TelegramError(f"HTTP {exc.code}: {detail[:300]}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ConnectionError) as exc:
            raise TelegramError(f"Network error (Telegram): {exc}") from exc
            
        if not result.get("ok"):
            raise TelegramError(str(result.get("description", "ошибка Telegram")))
        return result.get("result")

    def get_me(self) -> dict[str, Any]:
        result = self.request("getMe")
        return result if isinstance(result, dict) else {}

    def send_message(
        self, chat_id: str, text: str, reply_markup: Optional[dict[str, Any]] = None
    ) -> None:
        self.request(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text[:4096],
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
                "reply_markup": json.dumps(
                    reply_markup or TELEGRAM_KEYBOARD, ensure_ascii=False
                ),
            },
        )

    def edit_message_text(
        self, chat_id: str, text: str, message_id: int, reply_markup: Optional[dict[str, Any]] = None
    ) -> None:
        self.request(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text[:4096],
                "parse_mode": "HTML",
                "reply_markup": json.dumps(reply_markup, ensure_ascii=False) if reply_markup else ""
            },
        )

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        try:
            self.request("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text})
        except Exception:
            pass

    def send_document(self, chat_id: str, path: Path, caption: str = "") -> None:
        boundary = f"----AniVoxMonitor{os.urandom(8).hex()}"
        file_bytes = path.read_bytes()
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.extend(
                [
                    f"--{boundary}\r\n".encode(),
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                    value.encode("utf-8"),
                    b"\r\n",
                ]
            )

        field("chat_id", chat_id)
        if caption:
            field("caption", caption[:1024])
            
        content_type = b"Content-Type: text/html\r\n\r\n" if path.name.endswith(".html") else b"Content-Type: application/json\r\n\r\n"
        
        parts.extend(
            [
                f"--{boundary}\r\n".encode(),
                (
                    'Content-Disposition: form-data; name="document"; '
                    f'filename="{path.name}"\r\n'
                ).encode(),
                content_type,
                file_bytes,
                b"\r\n",
                f"--{boundary}--\r\n".encode(),
            ]
        )
        request = urllib.request.Request(
            self.base_url + "sendDocument",
            data=b"".join(parts),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": f"{APP_NAME}/{VERSION}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            err_details = exc.read().decode() if isinstance(exc, urllib.error.HTTPError) else str(exc)
            raise TelegramError(f"не удалось отправить файл: {err_details}") from exc
        if not result.get("ok"):
            raise TelegramError(str(result.get("description", "ошибка отправки файла")))

    def get_updates(self, timeout: int = 5) -> list[dict[str, Any]]:
        result = self.request(
            "getUpdates",
            {
                "offset": str(self.offset),
                "timeout": str(max(0, min(25, timeout))),
                "allowed_updates": json.dumps(["message", "callback_query"]),
            },
        )
        updates = result if isinstance(result, list) else []
        for item in updates:
            if isinstance(item, dict) and isinstance(item.get("update_id"), int):
                self.offset = item["update_id"] + 1
        return updates

class FetchResult:
    def __init__(
        self,
        ok: bool,
        profile_id: str,
        url: str,
        nickname: str = "неизвестно",
        level: str = "неизвестно",
        presence: str = "неизвестно",
        title: str = "",
        error: str = "",
        source: str = "AniVox WebSocket /api",
        last_seen_timestamp: float = 0,
        avatar: str = "",
    ) -> None:
        self.ok = ok
        self.profile_id = profile_id
        self.url = url
        self.nickname = nickname or "неизвестно"
        self.level = level or "неизвестно"
        self.presence = presence or "неизвестно"
        self.title = title
        self.error = error
        self.source = source
        self.last_seen_timestamp = last_seen_timestamp
        self.avatar = avatar
        self.checked_at = almaty_now()

    @property
    def signature(self) -> str:
        if self.presence.startswith("Смотрит:"):
            state = "watching:" + self.title.lower()
        elif self.presence.startswith("Онлайн"):
            state = "online"
        else:
            state = "offline"
        return "|".join(
            (self.nickname.lower(), self.level, state, self.title.lower())
        ).lower()

def recv_exact(sock: socket.socket, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("AniVox WebSocket закрыл соединение")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)

def ws_send_text(sock: socket.socket, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    mask = os.urandom(4)
    masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
    length = len(data)
    if length < 126:
        header = bytes((0x81, 0x80 | length))
    elif length < 65536:
        header = bytes((0x81, 0x80 | 126)) + struct.pack("!H", length)
    else:
        header = bytes((0x81, 0x80 | 127)) + struct.pack("!Q", length)
    sock.sendall(header + mask + masked)

def ws_read_message(sock: socket.socket) -> Optional[str]:
    fragments: list[bytes] = []
    while True:
        header = recv_exact(sock, 2)
        opcode = header[0] & 0x0F
        masked = bool(header[1] & 0x80)
        length = header[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", recv_exact(sock, 8))[0]
        mask = recv_exact(sock, 4) if masked else b""
        data = recv_exact(sock, length)
        if masked:
            data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
        if opcode == 8:
            return None
        if opcode == 9:  # ping
            pong = bytes((0x8A, len(data))) + data
            sock.sendall(pong)
            continue
        if opcode == 10:
            continue
        if opcode in (1, 0):
            fragments.append(data)
            if header[0] & 0x80:
                return b"".join(fragments).decode("utf-8", errors="replace")

def anivox_websocket_profile(
    profile_id: str, timeout: int = 20
) -> dict[str, Any]:
    host = "anivox.fun"
    raw_socket = socket.create_connection((host, 443), timeout=timeout)
    context = ssl.create_default_context()
    sock = context.wrap_socket(raw_socket, server_hostname=host)
    sock.settimeout(timeout)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    handshake = (
        f"GET /api HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Origin: https://{host}\r\n"
        f"User-Agent: {DEFAULT_USER_AGENT}\r\n\r\n"
    ).encode("ascii")
    try:
        sock.sendall(handshake)
        response = b""
        while b"\r\n\r\n" not in response:
            response += sock.recv(4096)
            if len(response) > 65536:
                raise ConnectionError("слишком длинный WebSocket handshake")
        header_text = response.decode("latin1", errors="replace")
        status_line = header_text.splitlines()[0] if header_text else ""
        if " 101 " not in status_line:
            raise ConnectionError(f"AniVox WebSocket: {status_line}")
        ws_send_text(sock, {"type": "get_profile", "id": int(profile_id)})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = ws_read_message(sock)
            if not message:
                continue
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue
            if data.get("type") == "get_profile":
                return data
        raise TimeoutError("AniVox не прислал ответ get_profile")
    finally:
        try:
            sock.close()
        except OSError:
            pass

def anivox_ws_request(
    payload: dict[str, Any], expect_type: str, timeout: int = 20
) -> dict[str, Any]:
    host = "anivox.fun"
    raw_socket = socket.create_connection((host, 443), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw_socket, server_hostname=host)
    sock.settimeout(timeout)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    handshake = (
        f"GET /api HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\nOrigin: https://{host}\r\n"
        f"User-Agent: {DEFAULT_USER_AGENT}\r\n\r\n"
    ).encode("ascii")
    try:
        sock.sendall(handshake)
        response = b""
        while b"\r\n\r\n" not in response:
            part = sock.recv(4096)
            if not part:
                raise ConnectionError("AniVox закрыл соединение при рукопожатии")
            response += part
        status_line = response.decode("latin1", errors="replace").splitlines()[0]
        if " 101 " not in status_line:
            raise ConnectionError(f"AniVox WebSocket: {status_line}")
        ws_send_text(sock, payload)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = ws_read_message(sock)
            if not message:
                continue
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue
            if data.get("type") == expect_type:
                return data
            if data.get("type") == "notification":
                inner = data.get("data")
                if isinstance(inner, dict) and inner.get("type") == "error":
                    raise ValueError(str(inner.get("message", "ошибка AniVox")))
        raise TimeoutError(f"AniVox не прислал ответ {expect_type}")
    finally:
        try:
            sock.close()
        except OSError:
            pass

def anivox_get_anime(anime_id: str, timeout: int = 20) -> dict[str, Any]:
    data = anivox_ws_request({"type": "get_anime", "id": int(anime_id)}, "get_anime", timeout)
    info = data.get("data")
    if not isinstance(info, dict):
        raise ValueError("AniVox ответил get_anime без данных")
    return info

def anime_dubs(info: dict[str, Any]) -> list[tuple[str, str, int]]:
    """[(id озвучки, название, последняя доступная серия)] — свежие сверху."""
    out = []
    translations = info.get("translations")
    if isinstance(translations, dict):
        for key, tr in translations.items():
            if not isinstance(tr, dict):
                continue
            eps = tr.get("episodes") if isinstance(tr.get("episodes"), dict) else {}
            nums = [int(k) for k, v in eps.items() if str(k).isdigit() and episode_available(v)]
            name = str(tr.get("name") or key) + (" (суб)" if tr.get("subtitles") else "")
            out.append((str(tr.get("id", key)), name, max(nums, default=0)))
    return sorted(out, key=lambda x: x[2], reverse=True)

def anime_latest_episode(info: dict[str, Any], dub_id: str = "") -> int:
    dubs = anime_dubs(info)
    if dub_id:
        return next((n for d, _, n in dubs if d == str(dub_id)), 0)
    if dubs:
        return max(n for _, _, n in dubs)
    eps = info.get("episodes") if isinstance(info.get("episodes"), dict) else {}
    try:
        return int(eps.get("aired") or 0)
    except (TypeError, ValueError):
        return 0

def format_next_episode(info: dict[str, Any]) -> str:
    eps = info.get("episodes") if isinstance(info.get("episodes"), dict) else {}
    nxt = eps.get("next")
    if isinstance(nxt, (int, float)) and nxt > 1_000_000_000:
        dt = datetime.fromtimestamp(nxt, tz=almaty_tz())
        return "следующая серия: " + dt.strftime("%d.%m %H:%M Алматы")
    if isinstance(nxt, (int, float)) and nxt > 0:
        return f"следующая серия: №{int(nxt)}"
    return "дата следующей серии неизвестна"

def format_last_seen(timestamp: float) -> str:
    if timestamp <= 0:
        return "Был в сети: время неизвестно"
    dt = datetime.fromtimestamp(timestamp, tz=almaty_tz())
    age = max(0, int(time.time() - timestamp))
    if age < 60:
        relative = "только что"
    elif age < 3600:
        relative = f"{age // 60} мин. назад"
    elif age < 86400:
        relative = f"{age // 3600} ч. назад"
    else:
        relative = f"{age // 86400} дн. назад"
    return f"Был в сети: {relative} ({dt.strftime('%H:%M Алматы')})"

def result_from_ws(data: dict[str, Any], profile_id: str, url: str) -> FetchResult:
    if not isinstance(data, dict):
        return FetchResult(
            False, profile_id, url,
            error="AniVox ответил некорректным форматом данных",
        )
    container = data.get("data")
    user = container.get("user") if isinstance(container, dict) else None
    if not isinstance(user, dict):
        return FetchResult(
            False, profile_id, url,
            error="AniVox ответил без объекта data.user",
        )
    online_value = user.get("online", 0)
    try:
        online_timestamp = float(online_value or 0)
    except (TypeError, ValueError):
        online_timestamp = 0
    online_status = container.get("online_status", "")
    if online_timestamp == 0:
        title = ""
        if isinstance(online_status, dict):
            title = compact(online_status.get("text", ""))
        else:
            title = compact(online_status)
        title = re.sub(
            r"^(?:смотрит|watching)\s*[:：-]?\s*",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        presence = f"Смотрит: {title}" if title else "Онлайн"
    else:
        title = ""
        presence = format_last_seen(online_timestamp)
    avatar_url = str(user.get("avatar") or "").strip()
    if avatar_url.startswith("/"):
        avatar_url = "https://anistorage.su" + avatar_url
    if not avatar_url.startswith("https://"):
        avatar_url = ""
    return FetchResult(
        True,
        profile_id,
        url,
        nickname=compact(user.get("username")) or "неизвестно",
        level=str(user.get("level", "неизвестно")),
        presence=presence,
        title=title,
        last_seen_timestamp=online_timestamp,
        avatar=avatar_url,
    )

def fetch_profile(profile: Profile, timeout: int = 20) -> FetchResult:
    try:
        data = anivox_websocket_profile(profile.profile_id, timeout)
        return result_from_ws(data, profile.profile_id, profile.url)
    except (ConnectionError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        return FetchResult(
            False,
            profile.profile_id,
            profile.url,
            error=f"не удалось получить данные через AniVox WebSocket: {exc}",
        )

def format_profile(result: FetchResult, cache: dict, label: str = "") -> str:
    name = html.escape(result.nickname + (f" ({label})" if label else ""))
    lines = [
        f"<b>👤 Профиль:</b> {name}",
        f"<b>⭐ Лвл:</b> {html.escape(str(result.level))}",
    ]
    
    if result.presence.startswith("Смотрит:"):
        escaped_title = html.escape(result.title)
        _, link = get_anime_data(result.title, cache)
        lines.append(f"🍿 <b>Смотрит:</b> <a href='{link}'>{escaped_title}</a>")
    else:
        status_ico = "🟢" if result.presence.startswith("Онлайн") else "🔴"
        lines.append(f"{status_ico} <b>Статус:</b> {html.escape(result.presence)}")
        
    try:
        dt = datetime.fromisoformat(result.checked_at).strftime('%H:%M')
    except:
        dt = result.checked_at
        
    lines.extend([
        f"<i>⏱ Проверено: {dt} (Алматы)</i>",
        f"<a href='{result.url}'>🌐 Открыть профиль</a>"
    ])
    return "\n".join(lines)

def calc_stats(entries: list[dict], anime_cache: dict) -> tuple[float, float, float, dict, dict]:
    w_time = 0.0
    on_time = 0.0
    off_time = 0.0
    titles = {}
    genres_time = {}
    now = datetime.now(almaty_tz()).timestamp()

    for i in range(len(entries)):
        curr = entries[i]
        try:
            t1 = datetime.fromisoformat(curr["checked_at"]).timestamp()
            t2 = datetime.fromisoformat(entries[i+1]["checked_at"]).timestamp() if i + 1 < len(entries) else now
            dur_hours = max(0, (t2 - t1) / 3600.0)
            pres = curr.get("presence", "")

            if "Смотрит" in pres:
                w_time += dur_hours
                t = curr.get("title", "Неизвестно")
                titles[t] = titles.get(t, 0) + dur_hours
                
                cached = anime_cache.get(t)
                g_list = cached.get("genres", []) if isinstance(cached, dict) else (cached if isinstance(cached, list) else [])
                for genre in g_list:
                    genres_time[genre] = genres_time.get(genre, 0) + dur_hours
                    
            elif "Онлайн" in pres:
                on_time += dur_hours
            else:
                off_time += dur_hours
        except (ValueError, TypeError):
            continue
            
    return round(w_time, 1), round(on_time, 1), round(off_time, 1), titles, genres_time

NOTIFY_PAGES: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "friends": ("👀 Друзья", [
        ("watch", "notify_on_watch", "▶ Начал смотреть"),
        ("onl", "notify_on_online", "🟢 Зашёл онлайн"),
        ("off", "notify_on_offline", "⚪ Ушёл офлайн"),
        ("ttl", "notify_on_title", "🔄 Сменил тайтл"),
        ("new", "notify_on_new_title", "🆕 Впервые начал тайтл"),
        ("end", "notify_on_session_end", "⏹ Закончил смотреть"),
        ("lvl", "notify_on_level", "⭐ Новый уровень"),
        ("nick", "notify_on_nick", "✏️ Сменил ник"),
        ("ava", "notify_on_avatar", "🖼 Сменил аватарку"),
    ]),
    "series": ("🎬 Серии", [
        ("ep", "notify_on_episode", "🎬 Серия вышла на AniVox"),
        ("dub", "notify_on_other_dub", "🎙 Серия есть в другой озвучке"),
    ]),
    "group": ("👥 Компания", [
        ("grp", "notify_on_group", "👥 Собралась компания (2+ онлайн)"),
        ("mar", "notify_on_marathon", "🏃 Марафон ({mar}+ ч подряд)"),
        ("ret", "notify_on_return", "👋 Вернулся после {abs}+ дн."),
        ("abs", "notify_on_absent", "💤 Давно не заходил ({abs}+ дн.)"),
    ]),
    "system": ("🛠 Служебные", [
        ("err", "notify_on_errors", "⚠️ Ошибки проверки профиля"),
        ("out", "notify_on_outage", "🔌 AniVox недоступен / вернулся"),
        ("dg", "daily_digest", "🗞 Итоги дня в {dgh}:00"),
        ("wk", "weekly_digest", "📅 Итоги недели (вс)"),
    ]),
}
NOTIFY_ATTR = {key: attr for _, items in NOTIFY_PAGES.values() for key, attr, _ in items}
NOTIFY_MODE_EXEMPT = {"notify_on_errors", "notify_on_outage", "daily_digest", "weekly_digest"}
NOTIFY_CYCLES = {"mar": ("marathon_hours", (2, 3, 4, 6)), "abs": ("absent_days", (3, 7, 14, 30)), "dgh": ("digest_hour", (18, 20, 21, 22))}

def episode_available(value: Any) -> bool:
    """Серия считается вышедшей, когда у неё есть хотя бы один рабочий источник видео."""
    if isinstance(value, dict):
        flags = [v for v in value.values() if isinstance(v, bool)]
        return any(flags) if flags else True
    return True

def fmt_hours(hours: float) -> str:
    if hours < 1:
        return f"{max(1, round(hours * 60))} мин" if hours > 0 else "0 мин"
    return f"{round(hours, 1)} ч"

def status_class(status: str) -> str:
    """CSS-класс рамки аватарки: watch (фиолетовая), online (зелёная), off (серая)."""
    if status.startswith("Смотрит"):
        return "watch"
    if status.startswith("Онлайн"):
        return "online"
    return "off"

def profile_level(profile: "Profile") -> str:
    if profile.last_level and profile.last_level != "неизвестно":
        return profile.last_level
    parts = profile.last_signature.split("|")
    if len(parts) > 1 and parts[1] != "неизвестно":
        return parts[1]
    return "?"

def calc_title_stats(entries: list[dict]) -> dict[str, dict]:
    """По каждому тайтлу: часы просмотра, первая и последняя дата."""
    result: dict[str, dict] = {}
    now = datetime.now(almaty_tz()).timestamp()
    for i, curr in enumerate(entries):
        if "Смотрит" not in str(curr.get("presence", "")):
            continue
        try:
            t1 = datetime.fromisoformat(curr["checked_at"]).timestamp()
            t2 = (
                datetime.fromisoformat(entries[i + 1]["checked_at"]).timestamp()
                if i + 1 < len(entries) else now
            )
        except (ValueError, TypeError, KeyError):
            continue
        title = curr.get("title") or "Неизвестно"
        item = result.setdefault(title, {"h": 0.0, "first": t1, "last": t1})
        item["h"] += max(0.0, (t2 - t1) / 3600.0)
        item["first"] = min(item["first"], t1)
        item["last"] = max(item["last"], t1)
    return result

WEEKDAYS_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")

def presence_slices(
    entries: list[dict], since_ts: float = 0.0, until_ts: Optional[float] = None
) -> list[tuple[float, float, str, str]]:
    """Интервалы истории: (начало, конец, kind, тайтл); kind = watch | online | off."""
    now = until_ts if until_ts is not None else datetime.now(almaty_tz()).timestamp()
    out = []
    for i, e in enumerate(entries):
        try:
            t1 = datetime.fromisoformat(e["checked_at"]).timestamp()
            t2 = (
                datetime.fromisoformat(entries[i + 1]["checked_at"]).timestamp()
                if i + 1 < len(entries) else now
            )
        except (ValueError, TypeError, KeyError):
            continue
        t1, t2 = max(t1, since_ts), min(t2, now)
        if t2 <= t1:
            continue
        pres = str(e.get("presence", ""))
        kind = "watch" if "Смотрит" in pres else ("online" if "Онлайн" in pres else "off")
        out.append((t1, t2, kind, str(e.get("title") or "")))
    return out

def hours_in(entries: list[dict], since_ts: float, until_ts: Optional[float] = None) -> float:
    return sum(
        (t2 - t1) for t1, t2, kind, _ in presence_slices(entries, since_ts, until_ts) if kind == "watch"
    ) / 3600.0

def daily_hours(entries: list[dict], days: int = 7) -> list[tuple[str, float]]:
    today = datetime.now(almaty_tz()).replace(hour=0, minute=0, second=0, microsecond=0)
    result = []
    for d in range(days - 1, -1, -1):
        start = today - timedelta(days=d)
        h = hours_in(entries, start.timestamp(), (start + timedelta(days=1)).timestamp())
        result.append((start.strftime("%d.%m"), round(h, 2)))
    return result

def activity_heatmap(entries_list: list[list[dict]]) -> list[list[float]]:
    """Матрица 7×24 (день недели × час): часы активности (онлайн + просмотр)."""
    grid = [[0.0] * 24 for _ in range(7)]
    tz = almaty_tz()
    for entries in entries_list:
        for t1, t2, kind, _ in presence_slices(entries):
            if kind == "off":
                continue
            t2 = min(t2, t1 + 24 * 3600)
            cur = t1
            while cur < t2:
                dt = datetime.fromtimestamp(cur, tz)
                nxt = min(t2, (dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)).timestamp())
                grid[dt.weekday()][dt.hour] += (nxt - cur) / 3600.0
                cur = nxt
    return grid

def trailing_watch_run(entries: list[dict], skip_last: bool = False) -> tuple[float, float]:
    """(начало, часы) непрерывного просмотра в конце истории; skip_last — не считать последнюю запись."""
    data, until = entries, None
    if skip_last and entries:
        data = entries[:-1]
        try:
            until = datetime.fromisoformat(entries[-1]["checked_at"]).timestamp()
        except (ValueError, TypeError, KeyError):
            return 0.0, 0.0
    start = end = None
    for t1, t2, kind, _ in reversed(presence_slices(data, until_ts=until)):
        if kind != "watch":
            break
        start = t1
        end = t2 if end is None else end
    if start is None or end is None:
        return 0.0, 0.0
    return start, (end - start) / 3600.0

def profile_records(entries: list[dict]) -> dict[str, Any]:
    tz = almaty_tz()
    slices = [s for s in presence_slices(entries) if s[2] == "watch"]
    total = sum(t2 - t1 for t1, t2, _, _ in slices) / 3600.0
    longest = max(((t2 - t1) / 3600.0 for t1, t2, _, _ in slices), default=0.0)
    night = sum(
        (t2 - t1) for t1, t2, _, _ in slices if datetime.fromtimestamp(t1, tz).hour < 6
    ) / 3600.0
    days = {datetime.fromtimestamp(t1, tz).date() for t1, _, _, _ in slices}
    day = datetime.now(tz).date()
    if day not in days:
        day -= timedelta(days=1)
    streak = 0
    while day in days:
        streak += 1
        day -= timedelta(days=1)
    return {
        "longest": round(longest, 1),
        "streak": streak,
        "total": round(total, 1),
        "night_ratio": (night / total) if total > 0 else 0.0,
    }

def profile_badges(rec: dict[str, Any]) -> list[str]:
    badges = []
    if rec["streak"] >= 2:
        badges.append(f"🔥 Серия {rec['streak']} дн.")
    if rec["longest"] >= 4:
        badges.append(f"🏃 Марафонец ({rec['longest']} ч подряд)")
    if rec["total"] >= 1 and rec["night_ratio"] >= 0.3:
        badges.append("🌙 Ночной зритель")
    if rec["total"] >= 100:
        badges.append("💯 100+ часов")
    return badges

def changed_fields(old: str, result: FetchResult) -> list[str]:
    if not old:
        return ["новый профиль"]
    previous = old.split("|")
    current = result.signature.split("|")
    previous += [""] * (4 - len(previous))
    current += [""] * (4 - len(current))
    changes: list[str] = []
    if previous[0] != current[0]:
        changes.append("ник")
    if previous[1] != current[1]:
        changes.append("уровень")
    old_state, new_state = previous[2], current[2]
    if old_state != new_state:
        changes.append("статус")
    if (
        old_state.startswith("watching:")
        and new_state.startswith("watching:")
        and previous[3] != current[3]
    ):
        changes.append("тайтл")
    return changes

class QuietHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """Скрывает назойливые логи локального сервера."""
    def log_message(self, format, *args):
        pass

def run_web_server(port: int = 15705):
    """Запускает веб-сервер в директории со скриптом."""
    work_dir = os.path.dirname(os.path.abspath(CONFIG_PATH))
    os.chdir(work_dir)
    try:
        socketserver.TCPServer.allow_reuse_address = True
        with socketserver.TCPServer(("", port), QuietHTTPRequestHandler) as httpd:
            logger.info(f"Web-сервер запущен: https://myhub-yhxu.onrender.com/anivox_report.html")
            httpd.serve_forever()
    except Exception as e:
        logger.error(f"Ошибка запуска Web-сервера: {e}")

class Monitor:
    def __init__(self, store: Store, telegram: TelegramClient) -> None:
        self.store = store
        self.telegram = telegram
        self.stop_event = threading.Event()
        self.paused = False
        self.check_lock = threading.RLock()
        self.check_requested = threading.Event()
        self.bridge_chat_active: bool = False
        self.bridge_chat_initiator: str = ""
        self.chat_lock = threading.Lock()
        self.started_at = time.time()
        self.last_tracked_check = 0.0
        self.fail_streak = 0
        self.outage_since = 0.0
        self.group_active = False
        self.last_group_alert = 0.0

    def stop(self, *_args: Any) -> None:
        self.stop_event.set()

    def start_bridge_chat(self, sender_id: str, sender_name: str) -> None:
        with self.chat_lock:
            self.bridge_chat_active = True
            self.bridge_chat_initiator = f"{sender_name} (ID: {sender_id})"

        announcement = (
            "🚨 <b>ПРИНУДИТЕЛЬНЫЙ ОБЩИЙ ЧАТ АКТИВИРОВАН!</b>\n\n"
            f"👤 <b>Инициатор:</b> {html.escape(str(sender_name))} (ID: <code>{sender_id}</code>)\n"
            f"👥 <b>Связано участников:</b> {len(self.store.allowed_users)}\n\n"
            "⚡️ Чат начался <b>сразу у всех</b> (владелец и все друзья объединены в прямой мост)!\n"
            "💬 Любое сообщение, которое вы напишете сюда, моментально увидят все остальные.\n\n"
            "<i>Для выхода и закрытия моста нажмите кнопку «🚪 Завершить чат».</i>"
        )
        for uid in self.store.allowed_users:
            try:
                self.telegram.send_message(uid, announcement, reply_markup=TELEGRAM_KEYBOARD)
            except Exception as exc:
                logger.warning("Ошибка отправки старта чата для %s: %s", uid, exc)

    def stop_bridge_chat(self, sender_id: str, sender_name: str) -> None:
        with self.chat_lock:
            if not self.bridge_chat_active:
                try:
                    self.telegram.send_message(sender_id, "ℹ️ Общий чат в данный момент не активен.")
                except Exception:
                    pass
                return
            self.bridge_chat_active = False

        closing_msg = (
            "🛑 <b>ОБЩИЙ ЧАТ ЗАВЕРШЁН</b>\n\n"
            f"👤 Завершил: <b>{html.escape(str(sender_name))}</b> (ID: <code>{sender_id}</code>)\n"
            "Мост связи отключен для всех. Бот вернулся в стандартный режим отслеживания профилей."
        )
        for uid in self.store.allowed_users:
            try:
                self.telegram.send_message(uid, closing_msg, reply_markup=TELEGRAM_KEYBOARD)
            except Exception as exc:
                logger.warning("Ошибка отправки завершения чата для %s: %s", uid, exc)

    def relay_bridge_message(self, sender_id: str, sender_name: str, text: str) -> None:
        formatted_msg = (
            f"💬 <b>[{html.escape(str(sender_name))}]:</b>\n"
            f"{html.escape(text)}"
        )
        for uid in self.store.allowed_users:
            if str(uid) != str(sender_id):
                try:
                    self.telegram.send_message(uid, formatted_msg)
                except Exception as exc:
                    logger.warning("Не удалось переслать сообщение в чат для %s: %s", uid, exc)

    def allowed_notification(self, old: str, result: FetchResult) -> bool:
        settings = self.store.settings
        fields = changed_fields(old, result)
        if not old or not settings.notify_on_change:
            return bool(not old and settings.notify_on_change)
        if "статус" in fields:
            kind = status_class(result.presence)
            old_parts = old.split("|") + [""] * 4
            if kind == "watch" and old_parts[2].startswith("watching:"):
                fields.remove("статус")  # смена тайтла во время просмотра: статус тот же, решает «тайтл»
            else:
                flag = {"watch": settings.notify_on_watch, "online": settings.notify_on_online, "off": settings.notify_on_offline}[kind]
                if not flag:
                    fields.remove("статус")
        if "тайтл" in fields and not settings.notify_on_title:
            fields.remove("тайтл")
        if "уровень" in fields and not settings.notify_on_level:
            fields.remove("уровень")
        if "ник" in fields and not settings.notify_on_nick:
            fields.remove("ник")
        return bool(fields)

    def check_one(self, profile: Profile, announce: bool) -> FetchResult:
        # АРХИТЕКТУРА АНТИ-ФРИЗ: Сетевой запрос выполняется ВНЕ блокировки
        result = fetch_profile(profile, self.store.settings.request_timeout)
        
        # Только обновление внутренних данных защищено потоковым замком
        with self.check_lock:
            profile.last_check = result.checked_at
            old_signature = profile.last_signature
            prev_status, prev_avatar, prev_active = profile.last_status, profile.avatar, profile.last_active_ts
            changes = changed_fields(old_signature, result)
            profile.last_ok = result.ok
            profile.last_error = result.error
            self.store.add_history(profile.profile_id, result, changes)
            
            if result.ok:
                gate = bool(announce and profile.notify_enabled and not self.is_muted(profile.profile_id))
                if gate and self.allowed_notification(old_signature, result):
                    prefix = ""
                    if old_signature:
                        prefix = "<b>🔔 Изменение:</b> " + ", ".join(changes) + "\n\n"
                    msg_text = prefix + format_profile(result, self.store.anime_cache, profile.label)
                    
                    self.notify_all(msg_text, self.track_markup(result))
                if gate and old_signature:
                    try:
                        self.event_notifications(profile, result, changes, prev_status, prev_avatar, prev_active)
                    except Exception as exc:
                        logger.warning("Доп. события %s: %s", profile.profile_id, exc)

                profile.last_signature = result.signature
                profile.last_status = result.presence
                profile.nickname = result.nickname if result.nickname != "неизвестно" else profile.nickname
                profile.last_level = str(result.level)
                if result.avatar:
                    profile.avatar = result.avatar
                if status_class(result.presence) != "off":
                    profile.last_active_ts = time.time()
                    profile.absent_alerted = False
                elif result.last_seen_timestamp and result.last_seen_timestamp > profile.last_active_ts:
                    profile.last_active_ts = float(result.last_seen_timestamp)
                
            elif announce and self.store.settings.notify_on_errors:
                err_msg = f"⚠️ <b>Ошибка проверки {html.escape(profile.url)}</b>\n{html.escape(result.error)}"
                for uid in self.store.allowed_users:
                    try:
                        self.telegram.send_message(uid, err_msg)
                    except TelegramError as exc:
                        logger.warning("Telegram error notification failed for %s: %s", uid, exc)
            self.store.save()
            return result

    def check_all(self, announce: bool = True) -> list[FetchResult]:
        results = []
        for profile in list(self.store.profiles.values()):
            if self.stop_event.is_set():
                break
            results.append(self.check_one(profile, announce))
        if announce and results:
            self.track_outage(results)
        return results

    def history_text(self, args: str) -> str:
        parts = args.split()
        profile_id = parts[0] if parts and parts[0].isdigit() else ""
        try:
            limit = int(parts[1] if profile_id and len(parts) > 1 else parts[0]) if parts else 15
        except ValueError:
            limit = 15
        limit = max(1, min(30, limit))
        profile_ids = [profile_id] if profile_id else list(self.store.profiles)
        blocks: list[str] = []
        
        p_idx = 1
        for current_id in profile_ids:
            profile = self.store.profiles.get(current_id)
            entries = self.store.history.get(current_id, [])
            
            title = profile.label if profile and profile.label else current_id
            
            try:
                last_chk_str = datetime.fromisoformat(profile.last_check).strftime("%d.%m %H:%M:%S") if profile.last_check else "никогда"
            except:
                last_chk_str = profile.last_check if profile.last_check else "никогда"
                
            rows = [
                f"👤 <b>{p_idx}. {html.escape(title)}</b> (ID {current_id})",
                f"🔄 <i>Автопроверка: {html.escape(last_chk_str)}</i>"
            ]
            
            if not entries:
                rows.append("<i>История пуста</i>")
            else:
                hist_idx = 1
                for entry in entries[-limit:][::-1]:
                    status = entry.get("presence", "неизвестно")
                    try:
                        dt_str = datetime.fromisoformat(entry.get("checked_at", "")).strftime("%d.%m %H:%M")
                    except:
                        dt_str = entry.get("checked_at", "?")
                        
                    rows.append(f"<b>{hist_idx}.</b> {dt_str} — {html.escape(status)}")
                    hist_idx += 1
                    
            blocks.append("\n".join(rows))
            p_idx += 1
            
        return (
            "\n\n".join(blocks)[:4000]
            if blocks
            else "История пока пуста. Записываются только изменения."
        )

    def summary_text(self) -> str:
        if not self.store.profiles:
            return "Профилей нет. Владелец должен добавить профиль через /add."
        counts = {"онлайн": 0, "смотрит": 0, "оффлайн": 0, "ошибка": 0}
        rows = ["🧾 <b>Сводка по пользователям:</b>"]
        
        idx = 1
        for profile in self.store.profiles.values():
            status = profile.last_status or "не проверялся"
            status_lower = status.lower()
            if not profile.last_ok and profile.last_check:
                counts["ошибка"] += 1
            elif status_lower.startswith("смотрит"):
                counts["смотрит"] += 1
            elif status_lower.startswith("онлайн"):
                counts["онлайн"] += 1
            elif profile.last_check:
                counts["оффлайн"] += 1
            history_count = len(self.store.history.get(profile.profile_id, []))
            
            try:
                dt_str = datetime.fromisoformat(profile.last_check).strftime("%d.%m %H:%M") if profile.last_check else "нет"
            except:
                dt_str = profile.last_check
                
            rows.append(
                f"<b>{idx}.</b> {html.escape(profile.label or profile.profile_id)}: {html.escape(status)}\n"
                f"  изменений: {history_count}, последнее: {dt_str}"
            )
            idx += 1
            
        rows.append(
            "\nИтого: "
            f"🟢 онлайн {counts['онлайн']} | "
            f"🍿 смотрит {counts['смотрит']} | "
            f"🔴 оффлайн {counts['оффлайн']} | "
            f"⚠️ ошибки {counts['ошибка']}"
        )
        return "\n".join(rows)[:4000]

    def search_text(self, query: str) -> str:
        needle = query.strip().lower()
        if not needle:
            return "Пример: /find текст или нажмите 🔍 Поиск."
        found: list[str] = []
        for profile in self.store.profiles.values():
            entries = self.store.history.get(profile.profile_id, [])
            latest = entries[-1] if entries else {}
            haystack = " ".join(
                [
                    profile.profile_id,
                    profile.label,
                    str(latest.get("nickname", "")),
                    str(latest.get("title", "")),
                ]
            ).lower()
            if needle in haystack:
                found.append(
                    f"• {html.escape(latest.get('nickname', profile.label or profile.profile_id))} "
                    f"(ID {profile.profile_id}) — {html.escape(latest.get('presence', 'не проверялся'))}"
                )
        return "\n".join(["Найдено:"] + found) if found else "Ничего не найдено."

    def probe_text(self) -> str:
        if self.store.profiles:
            profile = next(iter(self.store.profiles.values()))
        else:
            profile = Profile("https://anivox.fun/profile/27788", "27788")
        started = time.monotonic()
        result = fetch_profile(profile, self.store.settings.request_timeout)
        elapsed = time.monotonic() - started
        if result.ok:
            return (
                f"✅ AniVox доступен, WebSocket /api работает.\n"
                f"Ответ за {elapsed:.1f} сек.\n{format_profile(result, self.store.anime_cache)}"
            )
        return f"❌ AniVox не ответил за {elapsed:.1f} сек.\n{html.escape(result.error)}"

    def export_history(self, chat_id: str) -> str:
        path = CONFIG_PATH.with_name("anivox_history_export.json")
        payload = {
            "exported_at": almaty_now(),
            "profiles": [asdict(profile) for profile in self.store.profiles.values()],
            "history": self.store.history,
        }
        save_json(path, payload)
        try:
            self.telegram.send_document(chat_id, path, "История AniVox (JSON)")
            return "Экспорт истории отправлен файлом."
        except TelegramError as exc:
            return f"Не удалось отправить экспорт: {exc}"

    def generate_html_report(self, chat_id: Optional[str] = None) -> None:
        path = CONFIG_PATH.with_name("anivox_report.html")
        profiles = self.store.profiles
        cache = self.store.anime_cache

        def display_name(pid: str, p: Profile) -> str:
            if p.nickname:
                return p.nickname
            sig_name = p.last_signature.split("|")[0].capitalize() if p.last_signature else ""
            return sig_name or p.label or pid

        def fmt_ts(ts: float) -> str:
            return datetime.fromtimestamp(ts, tz=almaty_tz()).strftime("%d.%m.%Y %H:%M")

        def ava(p: Profile, name: str, size: str = "") -> str:
            cls = status_class(p.last_status)
            letter = html.escape((name[:1] or "?").upper())
            img = ""
            if p.avatar.startswith("https://"):
                img = (
                    f"<img src='{html.escape(p.avatar, quote=True)}' alt='' loading='lazy' "
                    "referrerpolicy='no-referrer' onerror=\"this.style.display='none'\">"
                )
            return f"<span class='ava {cls} {size}'><span class='ava-letter'>{letter}</span>{img}</span>"

        # ---------- сбор данных ----------
        per: dict[str, dict] = {}
        for pid, p in profiles.items():
            entries = self.store.history.get(pid, [])
            per[pid] = {
                "name": display_name(pid, p),
                "lvl": profile_level(p),
                "entries": entries,
                "stats": calc_stats(entries, cache),
                "tstats": calc_title_stats(entries),
                "rec": profile_records(entries),
                "daily": daily_hours(entries, 7),
            }

        search_index: dict[str, dict] = {}
        all_titles: dict[str, list] = {}
        for pid, info in per.items():
            for t, st in info["tstats"].items():
                _, link = get_anime_data(t, cache)
                item = search_index.setdefault(t, {"title": t, "link": link, "who": []})
                item["who"].append({
                    "pid": pid, "h": round(st["h"], 3),
                    "first": fmt_ts(st["first"]), "last": fmt_ts(st["last"]),
                })
                all_titles.setdefault(t, []).append((info["name"], st["h"]))

        people = {
            pid: {
                "name": info["name"],
                "lvl": info["lvl"],
                "cls": status_class(profiles[pid].last_status),
                "ava": profiles[pid].avatar if profiles[pid].avatar.startswith("https://") else "",
            }
            for pid, info in per.items()
        }
        data_json = json.dumps(
            {"titles": list(search_index.values()), "people": people}, ensure_ascii=False
        ).replace("</", "<\\/")

        css = r"""
:root { --bg: #f4f6f9; --card: #ffffff; --text: #333; --border: #e0e0e0; --primary: #007bff; --hover: #f1f1f1; --accent: #e3f2fd; --muted: #777; }
@media (prefers-color-scheme: dark) { :root { --bg: #121212; --card: #1e1e1e; --text: #e0e0e0; --border: #333; --primary: #bb86fc; --hover: #2c2c2c; --accent: #2c2c2c; --muted: #9a9a9a; } }
body{font-family:'Segoe UI',sans-serif; background:var(--bg); color:var(--text); margin:0; padding:20px; transition: 0.3s;}
h2{text-align:center; font-size:26px;}
.container { display: flex; flex-direction: column; max-width: 1000px; margin: 0 auto; }
.tabs { display: flex; overflow-x: auto; background: var(--card); border-radius: 12px 12px 0 0; border: 1px solid var(--border); border-bottom: none; }
.tabs button { flex: 1 0 auto; display: flex; align-items: center; justify-content: center; gap: 8px; background: inherit; color: var(--text); border: none; padding: 12px 14px; cursor: pointer; font-weight: bold; white-space: nowrap; transition: 0.3s; }
.tabs button:hover { background: var(--hover); }
.tabs button.active { border-bottom: 3px solid var(--primary); color: var(--primary); }
.tabs small { color: var(--muted); font-weight: normal; }
.tabcontent { display: none; background: var(--card); padding: 25px; border: 1px solid var(--border); border-radius: 0 0 12px 12px; animation: fade 0.4s; }
@keyframes fade { from {opacity: 0;} to {opacity: 1;} }
.stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 15px; margin-bottom: 20px; }
.card { background: var(--accent); padding: 20px; border-radius: 10px; text-align: center; border: 1px solid var(--border); font-size: 16px; }
.card span { display: block; font-size: 24px; font-weight: bold; color: var(--primary); margin-top: 5px; }
.charts { display: flex; flex-wrap: wrap; gap: 20px; justify-content: space-around; margin-bottom: 20px; }
.chart-box { width: 300px; max-width: 100%; }
.tbl-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 14px; }
th, td { border: 1px solid var(--border); padding: 10px; text-align: left; }
th { background: var(--primary); color: #fff; }
.history-table th, .history-table td { padding: 8px; font-size: 13px; border: 1px solid var(--border); }
a { color: var(--primary); text-decoration: none; } a:hover { text-decoration: underline; }
.ava { position: relative; display: inline-flex; align-items: center; justify-content: center; flex: 0 0 auto; width: 56px; height: 56px; border-radius: 50%; border: 4px solid #9ca3af; overflow: hidden; background: var(--accent); box-sizing: border-box; vertical-align: middle; }
.ava.watch { border-color: #a855f7; } .ava.online { border-color: #22c55e; } .ava.off { border-color: #9ca3af; }
.ava img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.ava-letter { font-weight: bold; font-size: 22px; color: var(--muted); }
.ava.mini { width: 30px; height: 30px; border-width: 3px; } .ava.mini .ava-letter { font-size: 13px; }
.ava.small { width: 38px; height: 38px; border-width: 3px; } .ava.small .ava-letter { font-size: 15px; }
.ava.big { width: 76px; height: 76px; border-width: 5px; } .ava.big .ava-letter { font-size: 30px; }
.lvl { display: inline-block; background: var(--primary); color: #fff; border-radius: 10px; padding: 1px 9px; font-size: 13px; font-weight: bold; vertical-align: middle; }
.phead { display: flex; align-items: center; gap: 16px; margin-bottom: 18px; }
.phead h3 { margin: 0 0 6px 0; }
.pstatus { font-size: 14px; font-weight: bold; } .pstatus.watch { color: #a855f7; } .pstatus.online { color: #22c55e; } .pstatus.off { color: var(--muted); }
.legend { text-align: center; font-size: 13px; color: var(--muted); margin: -8px 0 12px 0; }
.searchbox { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px; margin-bottom: 12px; }
.searchbox input { width: 100%; box-sizing: border-box; padding: 11px 14px; font-size: 16px; border: 1px solid var(--border); border-radius: 8px; background: var(--bg); color: var(--text); }
#results .res { border-top: 1px solid var(--border); padding: 10px 0; } #results .res:first-child { margin-top: 10px; }
#results .res-title { font-weight: bold; margin-bottom: 6px; }
#results .who { display: flex; align-items: center; gap: 10px; padding: 4px 0; font-size: 14px; }
#results .who small { color: var(--muted); display: block; }
.muted { color: var(--muted); font-size: 13px; }
:root[data-theme='dark'] { --bg: #121212; --card: #1e1e1e; --text: #e0e0e0; --border: #333; --primary: #bb86fc; --hover: #2c2c2c; --accent: #2c2c2c; --muted: #9a9a9a; }
:root[data-theme='light'] { --bg: #f4f6f9; --card: #ffffff; --text: #333; --border: #e0e0e0; --primary: #007bff; --hover: #f1f1f1; --accent: #e3f2fd; --muted: #777; }
.topbar { display: flex; align-items: center; justify-content: center; position: relative; }
.topbar h2 { margin: 10px 44px; }
.themebtn { position: absolute; right: 0; background: var(--card); border: 1px solid var(--border); border-radius: 10px; font-size: 18px; padding: 6px 10px; cursor: pointer; }
.now-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 10px; margin-bottom: 16px; }
.now-card, .now-card:hover { display: flex; align-items: center; gap: 10px; background: var(--accent); border: 1px solid var(--border); border-radius: 10px; padding: 10px; min-width: 0; color: var(--text); text-decoration: none; }
.now-card div { min-width: 0; } .now-card b, .now-card small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .now-card small { color: var(--muted); }
.badges { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 14px 0; }
.badge { background: var(--accent); border: 1px solid var(--border); border-radius: 14px; padding: 3px 10px; font-size: 13px; }
.heat { border-collapse: separate; border-spacing: 2px; width: auto; margin: 6px 0; }
.heat td, .heat th { border: none; padding: 0; width: 16px; min-width: 16px; height: 16px; text-align: center; border-radius: 3px; background: var(--hover); font-size: 10px; }
.heat th { background: none; color: var(--muted); } .heat th.rowh { width: 26px; text-align: right; padding-right: 4px; }
.filters { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
.filters select, .morebtn { background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; font-size: 15px; }
.morebtn { width: 100%; margin-top: 8px; cursor: pointer; }
.up { color: #22c55e; } .down { color: #ef4444; }
@media (max-width: 600px) {
  body { padding: 10px; padding-left: max(10px, env(safe-area-inset-left)); padding-right: max(10px, env(safe-area-inset-right)); padding-bottom: max(20px, env(safe-area-inset-bottom)); }
  h2 { font-size: 19px; } .tabcontent { padding: 14px; }
  .tabs { position: sticky; top: 0; z-index: 5; } .tabs button { padding: 10px; font-size: 13px; }
  .stats-grid { grid-template-columns: repeat(2, 1fr); gap: 10px; } .card { padding: 12px; font-size: 14px; } .card span { font-size: 20px; }
  .chart-box { width: 100%; } th, td { padding: 6px; font-size: 12px; }
  .phead { gap: 12px; } .ava.big { width: 64px; height: 64px; } .legend { font-size: 12px; } #results .who { font-size: 13px; }
}
@media (max-width: 380px) { .tabs button small { display: none; } }
"""

        html_doc = [
            "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1.0, viewport-fit=cover'>",
            "<meta name='theme-color' content='#7c3aed'>",
            "<script>try{var t=localStorage.getItem('theme_anivox');if(t)document.documentElement.setAttribute('data-theme',t)}catch(e){}</script>",
            "<meta http-equiv='refresh' content='30'>",
            "<title>AniVox Dashboard</title><script src='https://cdn.jsdelivr.net/npm/chart.js'></script>",
            "<style>", css, "</style></head><body>",
            "<div class='container'><div class='topbar'><h2>🌌 AniVox Dashboard</h2><button class='themebtn' onclick='toggleTheme()' title='Тема'>🌓</button></div>",
            "<div class='legend'>Рамка: 🟣 смотрит · 🟢 онлайн · ⚪ офлайн</div>",
            "<div class='searchbox'><input id='q' type='search' placeholder='🔍 Поиск тайтла, например: реинкар' oninput='runSearch()' autocomplete='off'>"
            "<div id='results'></div></div>",
            "<div class='tabs'>",
        ]

        # ---------- кнопки вкладок ----------
        buttons = []
        for idx, (pid, p) in enumerate(profiles.items(), 1):
            info = per[pid]
            buttons.append(
                f"<button class='tablinks' data-tab='id_{pid}' onclick=\"openTab('id_{pid}')\">"
                f"{ava(p, info['name'], 'mini')}{idx}. {html.escape(info['name'])} <small>Ур. {html.escape(str(info['lvl']))}</small></button>"
            )
        buttons.append(
            "<button class='tablinks' data-tab='id_compare' onclick=\"openTab('id_compare')\">📊 Сравнение</button>"
        )
        html_doc.extend(buttons)
        html_doc.append("</div>")

        # ---------- вкладка «Сравнение» ----------
        total_hours = round(sum(info["stats"][0] for info in per.values()), 1)
        html_doc.append("<div id='id_compare' class='tabcontent'>")
        html_doc.append("<h3>📊 Сравнение</h3>")
        html_doc.append("<div class='stats-grid'>")
        html_doc.append(f"<div class='card'>Всего тайтлов<span>{len(all_titles)}</span></div>")
        html_doc.append(f"<div class='card'>Всего в аниме<span>{total_hours} ч.</span></div>")
        html_doc.append(f"<div class='card'>Профилей<span>{len(profiles)}</span></div>")
        html_doc.append("</div>")

        order = {"watch": 0, "online": 1, "off": 2}
        html_doc.append("<h4>📺 Сейчас</h4><div class='now-grid'>")
        for pid, p in sorted(profiles.items(), key=lambda kv: order[status_class(kv[1].last_status)]):
            info = per[pid]
            html_doc.append(
                f"<a class='now-card' href='{html.escape(p.url, quote=True)}' target='_blank'>{ava(p, info['name'], 'small')}"
                f"<div><b>{html.escape(info['name'])} · Ур. {html.escape(str(info['lvl']))}</b>"
                f"<small>{html.escape(p.last_status or 'нет данных')}</small></div></a>"
            )
        html_doc.append("</div>")

        html_doc.append("<h4>🏅 Рейтинг по времени просмотра</h4><div class='tbl-wrap'><table>")
        html_doc.append("<tr><th>#</th><th>Профиль</th><th>Ур.</th><th>Тайтлов</th><th>Часов</th><th>7 дн.</th><th>Статус</th></tr>")
        ranking = sorted(per.items(), key=lambda kv: kv[1]["stats"][0], reverse=True)
        now_ts = datetime.now(almaty_tz()).timestamp()
        for place, (pid, info) in enumerate(ranking, 1):
            p = profiles[pid]
            week = hours_in(info["entries"], now_ts - 7 * 86400)
            prev = hours_in(info["entries"], now_ts - 14 * 86400, now_ts - 7 * 86400)
            if prev > 0:
                pct = round((week - prev) / prev * 100)
                delta = f"<span class='{'up' if pct >= 0 else 'down'}'>{'↑' if pct >= 0 else '↓'}{abs(pct)}%</span>"
            else:
                delta = "<span class='muted'>—</span>"
            html_doc.append(
                f"<tr><td>{place}</td><td>{ava(p, info['name'], 'small')} {html.escape(info['name'])}</td>"
                f"<td>{html.escape(str(info['lvl']))}</td><td><b>{len(info['tstats'])}</b></td>"
                f"<td>{info['stats'][0]}</td><td>{round(week, 1)} {delta}</td>"
                f"<td><small>{html.escape(p.last_status or '—')}</small></td></tr>"
            )
        html_doc.append("</table></div><br>")

        grid = activity_heatmap([info["entries"] for info in per.values()])
        peak = max((v for row in grid for v in row), default=0.0)
        html_doc.append(
            "<h4>🔥 Когда обычно онлайн</h4><div class='tbl-wrap'><table class='heat'><tr><th></th>"
            + "".join(f"<th>{h if h % 3 == 0 else ''}</th>" for h in range(24)) + "</tr>"
        )
        for d, row in enumerate(grid):
            cells = []
            for h, v in enumerate(row):
                if v > 0 and peak > 0:
                    a = 0.15 + 0.85 * (v / peak)
                    cells.append(f"<td style='background:rgba(168,85,247,{a:.2f})' title='{WEEKDAYS_RU[d]} {h:02d}:00 — {v:.1f} ч'></td>")
                else:
                    cells.append("<td></td>")
            html_doc.append(f"<tr><th class='rowh'>{WEEKDAYS_RU[d]}</th>{''.join(cells)}</tr>")
        html_doc.append("</table></div><p class='muted'>Чем темнее клетка, тем чаще онлайн. Время Алматы, по сохранённой истории.</p><br>")

        common = sorted(
            ((t, v) for t, v in all_titles.items() if len(v) > 1),
            key=lambda kv: sum(h for _, h in kv[1]),
            reverse=True,
        )
        if common:
            html_doc.append(f"<h4>🤝 Общие тайтлы ({len(common)})</h4><div class='tbl-wrap'><table>")
            html_doc.append("<tr><th>Тайтл</th><th>Кто смотрел</th><th>Часов всего</th></tr>")
            for t, v in common[:30]:
                _, link = get_anime_data(t, cache)
                who = ", ".join(html.escape(n) for n, _ in v)
                html_doc.append(
                    f"<tr><td><a href='{html.escape(link, quote=True)}' target='_blank'>{html.escape(t)}</a></td>"
                    f"<td>{who}</td><td>{round(sum(h for _, h in v), 1)}</td></tr>"
                )
            html_doc.append("</table></div>")
        else:
            html_doc.append("<p class='muted'>Общих тайтлов пока нет.</p>")
        html_doc.append("</div>")

        # ---------- вкладки профилей ----------
        for idx, (pid, p) in enumerate(profiles.items(), 1):
            info = per[pid]
            name = info["name"]
            entries = info["entries"]
            w_h, on_h, off_h, titles, genres_time = info["stats"]
            status_cls = status_class(p.last_status)

            html_doc.append(f"<div id='id_{pid}' class='tabcontent'>")
            html_doc.append(
                f"<div class='phead'>{ava(p, name, 'big')}<div>"
                f"<h3>{idx}. {html.escape(name)} <span class='lvl'>Ур. {html.escape(str(info['lvl']))}</span></h3>"
                f"<div class='pstatus {status_cls}'>{html.escape(p.last_status or 'нет данных')}</div>"
                f"</div></div>"
            )
            badges = profile_badges(info["rec"])
            if badges:
                html_doc.append("<div class='badges'>" + "".join(f"<span class='badge'>{html.escape(b)}</span>" for b in badges) + "</div>")

            html_doc.append("<div class='stats-grid'>")
            html_doc.append(f"<div class='card'>В аниме <span>{w_h} ч.</span></div>")
            html_doc.append(f"<div class='card'>Онлайн <span>{on_h} ч.</span></div>")
            html_doc.append(f"<div class='card'>Оффлайн <span>{off_h} ч.</span></div>")
            html_doc.append(f"<div class='card'>Тайтлов <span>{len(info['tstats'])}</span></div>")
            html_doc.append(f"<div class='card'>Рекорд сеанса <span>{info['rec']['longest']} ч.</span></div>")
            html_doc.append(f"<div class='card'>Серия дней <span>{info['rec']['streak']}</span></div>")
            html_doc.append("</div>")

            html_doc.append("<div class='charts'>")
            if w_h > 0 or on_h > 0 or off_h > 0:
                html_doc.append(f"<div class='chart-box'><canvas id='c1_{pid}'></canvas></div>")
                html_doc.append(f"<script>try{{new Chart(document.getElementById('c1_{pid}'), {{type:'doughnut', data:{{labels:['Смотрит','Онлайн','Оффлайн'], datasets:[{{data:[{w_h},{on_h},{off_h}], backgroundColor:['#bb86fc','#03dac6','#cf6679']}}]}}, options:{{plugins:{{legend:{{position:'bottom'}}}}}} }});}}catch(e){{}}</script>")

            if genres_time:
                top_genres = sorted(genres_time.items(), key=lambda x: x[1], reverse=True)[:6]
                g_lbls = [json.dumps(g, ensure_ascii=False).replace("</", "<\\/") for g, _ in top_genres]
                g_data = [str(round(v, 1)) for _, v in top_genres]
                html_doc.append(f"<div class='chart-box'><canvas id='c2_{pid}'></canvas></div>")
                html_doc.append(f"<script>try{{new Chart(document.getElementById('c2_{pid}'), {{type:'polarArea', data:{{labels:[{','.join(g_lbls)}], datasets:[{{label:'Часов', data:[{','.join(g_data)}], backgroundColor:'rgba(187, 134, 252, 0.5)'}}]}}, options:{{plugins:{{legend:{{position:'bottom'}}}}, scales:{{r:{{ticks:{{display:false}}}}}} }} }});}}catch(e){{}}</script>")
            d_lbls = json.dumps([d for d, _ in info["daily"]])
            d_data = json.dumps([h for _, h in info["daily"]])
            html_doc.append(f"<div class='chart-box' style='width:100%;max-width:520px'><canvas id='c3_{pid}'></canvas></div>")
            html_doc.append(f"<script>try{{new Chart(document.getElementById('c3_{pid}'), {{type:'bar', data:{{labels:{d_lbls}, datasets:[{{label:'Часов в аниме за день', data:{d_data}, backgroundColor:'rgba(168,85,247,0.6)'}}]}}, options:{{plugins:{{legend:{{position:'bottom'}}}}, scales:{{y:{{beginAtZero:true}}}} }} }});}}catch(e){{}}</script>")
            html_doc.append("</div>")

            if titles:
                html_doc.append("<h4>🏆 Топ тайтлов:</h4><div class='tbl-wrap'><table><tr><th>Тайтл</th><th>Жанры</th><th>Часы</th></tr>")
                for t, hrs in sorted(titles.items(), key=lambda x: x[1], reverse=True):
                    gnrs, link = get_anime_data(t, cache)
                    html_doc.append(f"<tr><td><a href='{html.escape(link, quote=True)}' target='_blank'>{html.escape(t)}</a></td><td><small>{html.escape(gnrs)}</small></td><td><b>{round(hrs, 1)}</b></td></tr>")
                html_doc.append("</table></div><br>")

            if entries:
                html_doc.append(
                    f"<h4>📈 История</h4><div class='filters'><select id='hf_{pid}' onchange=\"renderHist('{pid}')\">"
                    "<option value='all'>Все статусы</option><option value='watch'>Смотрит</option>"
                    "<option value='online'>Онлайн</option><option value='off'>Офлайн</option></select></div>"
                    f"<div class='tbl-wrap'><table class='history-table' id='hist_{pid}' data-limit='15'><tr><th>#</th><th>Дата (Алматы)</th><th>Статус</th></tr>"
                )
                hist_idx = 1
                for e in reversed(entries[-100:]):
                    try:
                        dt_str = datetime.fromisoformat(e.get("checked_at", "")).strftime("%d.%m %H:%M")
                    except (ValueError, TypeError):
                        dt_str = str(e.get("checked_at", ""))

                    presence = str(e.get("presence", ""))
                    if presence.startswith("Смотрит:"):
                        title_part = presence.replace("Смотрит: ", "").strip()
                        _, link = get_anime_data(title_part, cache)
                        presence_html = f"Смотрит: <a href='{html.escape(link, quote=True)}' target='_blank'>{html.escape(title_part)}</a>"
                    else:
                        presence_html = html.escape(presence)

                    html_doc.append(f"<tr class='hrow' data-st='{status_class(presence)}'><td>{hist_idx}</td><td>{dt_str}</td><td>{presence_html}</td></tr>")
                    hist_idx += 1
                html_doc.append(f"</table></div><button class='morebtn' id='hm_{pid}' onclick=\"moreHist('{pid}')\">Показать ещё</button>")

            html_doc.append("</div>")

        js = r"""
<script>
var D = __DATA__;
function esc(s){return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function fmtH(h){return h<1 ? Math.max(1,Math.round(h*60))+' мин' : (Math.round(h*10)/10)+' ч';}
function avaHtml(p){
  var img = p.ava ? "<img src='"+esc(p.ava)+"' alt='' referrerpolicy='no-referrer' onerror=\"this.style.display='none'\">" : "";
  return "<span class='ava small "+p.cls+"'><span class='ava-letter'>"+esc((p.name||'?').charAt(0).toUpperCase())+"</span>"+img+"</span>";
}
function runSearch(){
  var q = document.getElementById('q').value.trim().toLowerCase();
  try { sessionStorage.setItem('q_anivox', q); } catch(e) {}
  var box = document.getElementById('results');
  if(!q){ box.innerHTML=''; return; }
  var found = D.titles.filter(function(t){ return t.title.toLowerCase().indexOf(q) !== -1; });
  if(!found.length){ box.innerHTML = "<p class='muted'>Ничего не найдено.</p>"; return; }
  found.sort(function(a,b){
    var sa=0, sb=0; a.who.forEach(function(w){sa+=w.h;}); b.who.forEach(function(w){sb+=w.h;});
    return sb-sa;
  });
  var out = '';
  found.slice(0,30).forEach(function(t){
    var total = 0; t.who.forEach(function(w){ total += w.h; });
    out += "<div class='res'><div class='res-title'><a href='"+esc(t.link)+"' target='_blank'>"+esc(t.title)+"</a> <span class='muted'>· всего "+fmtH(total)+"</span></div>";
    t.who.slice().sort(function(a,b){return b.h-a.h;}).forEach(function(w){
      var p = D.people[w.pid] || {name:'?', lvl:'?', cls:'off', ava:''};
      out += "<div class='who'>"+avaHtml(p)+"<div><b>"+esc(p.name)+"</b> <span class='lvl'>Ур. "+esc(p.lvl)+"</span> — "+fmtH(w.h)
          + "<small>впервые: "+esc(w.first)+" · последний раз: "+esc(w.last)+"</small></div></div>";
    });
    out += "</div>";
  });
  if(found.length>30) out += "<p class='muted'>Показано 30 из "+found.length+". Уточните запрос.</p>";
  box.innerHTML = out;
}
function toggleTheme(){
  try{
    var cur = document.documentElement.getAttribute('data-theme');
    if(!cur) cur = (window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
    var nxt = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', nxt);
    localStorage.setItem('theme_anivox', nxt);
  }catch(e){}
}
function renderHist(pid){
  var tbl = document.getElementById('hist_'+pid); if(!tbl) return;
  var sel = document.getElementById('hf_'+pid); var f = sel ? sel.value : 'all';
  var limit = parseInt(tbl.getAttribute('data-limit')||'15');
  var rows = tbl.querySelectorAll('tr.hrow'); var shown = 0, total = 0;
  for(var i=0;i<rows.length;i++){
    var ok = (f==='all' || rows[i].getAttribute('data-st')===f);
    if(ok){ total++; if(shown<limit){ rows[i].style.display=''; shown++; } else rows[i].style.display='none'; }
    else rows[i].style.display='none';
  }
  var b = document.getElementById('hm_'+pid); if(b) b.style.display = total>shown ? '' : 'none';
}
function moreHist(pid){
  var t = document.getElementById('hist_'+pid);
  t.setAttribute('data-limit', parseInt(t.getAttribute('data-limit')||'15')+20);
  renderHist(pid);
}
function openTab(id) {
  try {
    var t = document.getElementsByClassName('tabcontent');
    for(var i=0;i<t.length;i++) t[i].style.display='none';
    var l = document.getElementsByClassName('tablinks');
    for(var i=0;i<l.length;i++) l[i].className = l[i].className.replace(' active','');
    var content = document.getElementById(id);
    if(content) content.style.display='block';
    var btn = document.querySelector("button[data-tab='"+id+"']");
    if(btn) btn.className += ' active';
    sessionStorage.setItem('activeTab_anivox', id);
  } catch(err) {}
}
window.addEventListener('beforeunload', function() {
  try { sessionStorage.setItem('scrollPos_anivox', window.scrollY); } catch(e) {}
});
document.addEventListener('DOMContentLoaded', function() {
  try {
    var activeId = sessionStorage.getItem('activeTab_anivox');
    if (activeId && document.getElementById(activeId)) {
      openTab(activeId);
    } else {
      var firstBtn = document.getElementsByClassName('tablinks')[0];
      if (firstBtn) openTab(firstBtn.getAttribute('data-tab'));
    }
    var hts = document.querySelectorAll('table.history-table');
    for (var k=0;k<hts.length;k++) renderHist(hts[k].id.slice(5));
    var saved = sessionStorage.getItem('q_anivox');
    if (saved) { document.getElementById('q').value = saved; runSearch(); }
    var scrollPos = sessionStorage.getItem('scrollPos_anivox');
    if (scrollPos) window.scrollTo(0, parseInt(scrollPos));
  } catch(err) {}
});
</script>
"""
        html_doc.append(js.replace("__DATA__", data_json))
        html_doc.append("</div></body></html>")

        path.write_text("\n".join(html_doc), encoding="utf-8")

        if chat_id:
            try:
                self.telegram.send_document(
                    chat_id,
                    path,
                    caption="🌐 Нейро-Отчет обновлен! Можете открыть этот файл или перейти по адресу: http://78.154.103.11:15887/anivox_report.html в браузере вашего телефона."
                )
            except Exception as exc:
                self.telegram.send_message(chat_id, f"❌ Ошибка отправки отчета: {exc}")

    # ---------- рассылка, тихие часы, мьют ----------
    def in_quiet_hours(self) -> bool:
        s = self.store.settings
        if not s.quiet_enabled or s.quiet_start == s.quiet_end:
            return False
        hour = datetime.now(almaty_tz()).hour
        if s.quiet_start < s.quiet_end:
            return s.quiet_start <= hour < s.quiet_end
        return hour >= s.quiet_start or hour < s.quiet_end

    def notify_all(
        self,
        text: str,
        owner_markup: Optional[dict[str, Any]] = None,
        public_markup: Optional[dict[str, Any]] = None,
    ) -> None:
        if not self.store.settings.notify_on_change:
            return
        if self.in_quiet_hours():
            stamp = datetime.now(almaty_tz()).strftime("%H:%M")
            self.store.pending_quiet.append(f"<b>{stamp}</b>\n{text}")
            return
        for uid in self.store.allowed_users:
            rows: list = list(public_markup["inline_keyboard"]) if public_markup else []
            if owner_markup and uid == self.store.chat_id:
                rows = list(owner_markup["inline_keyboard"]) + rows
            try:
                if rows:
                    self.telegram.send_message(uid, text, {"inline_keyboard": rows})
                else:
                    self.telegram.send_message(uid, text)
            except TelegramError as exc:
                logger.warning("Telegram notification failed for %s: %s", uid, exc)

    def notify_photo(self, url: str, caption: str) -> None:
        if not self.store.settings.notify_on_change:
            return
        if self.in_quiet_hours():
            self.notify_all(caption)
            return
        for uid in self.store.allowed_users:
            try:
                self.telegram.request("sendPhoto", {"chat_id": uid, "photo": url, "caption": caption[:1000], "parse_mode": "HTML"})
            except TelegramError:
                try:
                    self.telegram.send_message(uid, caption)
                except TelegramError as exc:
                    logger.warning("Фото-уведомление не доставлено %s: %s", uid, exc)

    def flush_quiet(self) -> None:
        if self.in_quiet_hours() or not self.store.pending_quiet:
            return
        items, self.store.pending_quiet = self.store.pending_quiet, []
        header = f"🌙 <b>Пока были тихие часы ({len(items)}):</b>\n\n"
        chunks, cur = [], header
        for item in items:
            if len(cur) + len(item) + 2 > 3800:
                chunks.append(cur)
                cur = ""
            cur += item + "\n\n"
        chunks.append(cur)
        for uid in self.store.allowed_users:
            for chunk in chunks:
                try:
                    self.telegram.send_message(uid, chunk)
                except TelegramError as exc:
                    logger.warning("Не отправлен отчёт тихих часов %s: %s", uid, exc)
        self.store.save()

    def is_muted(self, profile_id: str) -> bool:
        until = self.store.mutes.get(profile_id, 0)
        if until > time.time():
            return True
        if until:
            self.store.mutes.pop(profile_id, None)
        return False

    # ---------- живая панель ----------
    def panel_text(self) -> str:
        icon = {"watch": "🟣", "online": "🟢", "off": "⚪"}
        order = {"watch": 0, "online": 1, "off": 2}
        rows = []
        for p in sorted(self.store.profiles.values(), key=lambda x: order[status_class(x.last_status)]):
            kind = status_class(p.last_status)
            name = html.escape(p.nickname or p.label or p.profile_id)
            status = p.last_status or "нет данных"
            if status.startswith("Смотрит:"):
                detail = "🍿 " + html.escape(status[len("Смотрит:"):].strip())
            elif status.startswith("Онлайн"):
                detail = "онлайн"
            else:
                detail = html.escape(status.replace("Был в сети: ", ""))
            rows.append(f"{icon[kind]} <b>{name}</b> · Ур. {html.escape(profile_level(p))}\n      {detail}")
        body = "\n".join(rows) if rows else "Профилей нет."
        return "📺 <b>Живая панель</b>\n🟣 смотрит · 🟢 онлайн · ⚪ офлайн\n\n" + body

    def update_panel(self, chat_id: Optional[str] = None) -> None:
        panel = self.store.panel
        body = self.panel_text()
        stamp = datetime.now(almaty_tz()).strftime("%H:%M")
        text = f"{body}\n\n<i>Обновлено в {stamp} (Алматы)</i>"
        if chat_id:
            sent = self.telegram.request("sendMessage", {
                "chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            })
            panel.clear()
            panel.update({"chat_id": chat_id, "message_id": sent["message_id"], "body": body, "edited": time.time()})
            try:
                self.telegram.request("pinChatMessage", {
                    "chat_id": chat_id, "message_id": sent["message_id"], "disable_notification": "true",
                })
            except TelegramError as exc:
                logger.warning("Не удалось закрепить панель: %s", exc)
            self.store.save()
            return
        if not panel.get("message_id"):
            return
        if panel.get("body") == body and time.time() - float(panel.get("edited", 0)) < 1800:
            return
        try:
            self.telegram.request("editMessageText", {
                "chat_id": panel["chat_id"], "message_id": panel["message_id"],
                "text": text[:4096], "parse_mode": "HTML", "disable_web_page_preview": "true",
            })
            panel["body"], panel["edited"] = body, time.time()
        except TelegramError as exc:
            msg = str(exc)
            if "not modified" in msg:
                panel["body"], panel["edited"] = body, time.time()
            elif "not found" in msg or "can't be edited" in msg:
                self.store.panel = {}
            else:
                logger.warning("Не удалось обновить панель: %s", msg)
        self.store.save()

    # ---------- тексты команд ----------
    def today_text(self) -> str:
        today = datetime.now(almaty_tz()).date()
        events = []
        for pid, p in self.store.profiles.items():
            name = p.nickname or p.label or pid
            for e in self.store.history.get(pid, []):
                try:
                    dt = datetime.fromisoformat(e["checked_at"])
                except (ValueError, TypeError, KeyError):
                    continue
                if dt.date() == today:
                    events.append((dt, name, str(e.get("presence", ""))))
        if not events:
            return "Сегодня событий пока нет."
        events.sort()
        lines = [f"{dt.strftime('%H:%M')} <b>{html.escape(n)}</b> — {html.escape(pr)}" for dt, n, pr in events[-60:]]
        return "🗓 <b>События за сегодня</b>\n\n" + "\n".join(lines)

    def who_text(self, query: str) -> str:
        q = query.strip().lower()
        if not q:
            return "Пример: <code>/who реинкар</code> — кто смотрел тайтл, сколько и когда."
        found: dict[str, list] = {}
        for pid, p in self.store.profiles.items():
            name = p.nickname or p.label or pid
            for title, st in calc_title_stats(self.store.history.get(pid, [])).items():
                if q in title.lower():
                    found.setdefault(title, []).append((name, st))
        if not found:
            return f"По запросу «{html.escape(query)}» ничего не найдено в истории."
        fmt = lambda ts: datetime.fromtimestamp(ts, tz=almaty_tz()).strftime("%d.%m.%Y %H:%M")
        blocks = []
        for title, rows in sorted(found.items(), key=lambda kv: -sum(s["h"] for _, s in kv[1]))[:8]:
            total = sum(s["h"] for _, s in rows)
            lines = [f"🎬 <b>{html.escape(title)}</b> · всего {fmt_hours(total)}"]
            for name, s in sorted(rows, key=lambda r: -r[1]["h"]):
                lines.append(f"  • {html.escape(name)} — {fmt_hours(s['h'])}\n    впервые {fmt(s['first'])}, последний раз {fmt(s['last'])}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)[:4000]

    def status_text(self) -> str:
        up = int(time.time() - self.started_at)
        profiles = list(self.store.profiles.values())
        ok = sum(1 for p in profiles if p.last_ok)
        last = max((p.last_check for p in profiles), default="") or "—"
        entries = sum(len(v) for v in self.store.history.values())
        return (
            "🩺 <b>Состояние бота</b>\n"
            f"• Аптайм: {up // 3600} ч {up % 3600 // 60} мин\n"
            f"• Профилей: {len(profiles)} (ответили без ошибок: {ok})\n"
            f"• Последняя проверка: {html.escape(last)}\n"
            f"• Интервал: {self.store.settings.interval_minutes} мин\n"
            f"• Записей истории: {entries}\n"
            f"• Тихие часы: {'сейчас активны' if self.in_quiet_hours() else ('настроены' if self.store.settings.quiet_enabled else 'выкл')}\n"
            f"• Живая панель: {'есть' if self.store.panel.get('message_id') else 'нет (/panel)'}\n"
            f"• Отслеживаемых тайтлов: {len(self.store.tracked)}\n"
            f"• На паузе: {'да' if self.paused else 'нет'}"
        )

    def digest_text(self) -> str:
        now = time.time()
        since = now - 86400
        icon = {"watch": "🟣", "online": "🟢", "off": "⚪"}
        blocks = []
        for pid, p in self.store.profiles.items():
            slices = presence_slices(self.store.history.get(pid, []), since, now)
            watch = sum(t2 - t1 for t1, t2, k, _ in slices if k == "watch") / 3600.0
            online = sum(t2 - t1 for t1, t2, k, _ in slices if k == "online") / 3600.0
            if watch <= 0 and online <= 0:
                continue
            per_title: dict[str, float] = {}
            for t1, t2, k, title in slices:
                if k == "watch" and title:
                    per_title[title] = per_title.get(title, 0.0) + (t2 - t1) / 3600.0
            line = f"{icon[status_class(p.last_status)]} <b>{html.escape(p.nickname or p.label or pid)}</b>: в аниме {fmt_hours(watch)}, онлайн {fmt_hours(online)}"
            if per_title:
                top = max(per_title.items(), key=lambda kv: kv[1])
                line += f"\n      🏆 {html.escape(top[0])} ({fmt_hours(top[1])}), тайтлов: {len(per_title)}"
            blocks.append(line)
        if not blocks:
            return ""
        return "🗞 <b>Итоги дня</b>\n\n" + "\n\n".join(blocks)

    def maybe_send_digest(self) -> None:
        s = self.store.settings
        if not s.daily_digest:
            return
        now = datetime.now(almaty_tz())
        today = now.strftime("%Y-%m-%d")
        if now.hour < s.digest_hour or self.store.last_digest_date == today:
            return
        self.store.last_digest_date = today
        text = self.digest_text()
        self.store.save()
        if text:
            self.notify_all(text)

    # ---------- кнопки: добавить / удалить / мьют ----------
    def send_add_confirm(self, chat_id: str, profile_id: str) -> None:
        exists = profile_id in self.store.profiles
        kb = {"inline_keyboard": [[
            {"text": "✅ Обновить" if exists else "✅ Добавить", "callback_data": f"addy_{profile_id}"},
            {"text": "✖ Отмена", "callback_data": "cancel"},
        ]]}
        self.telegram.send_message(
            chat_id,
            f"{'Профиль уже есть. Обновить?' if exists else 'Добавить профиль'} <code>{profile_id}</code>?",
            kb,
        )

    def send_remove_menu(self, chat_id: str) -> None:
        if not self.store.profiles:
            self.telegram.send_message(chat_id, "Профилей нет.")
            return
        rows = [
            [{"text": f"🗑 {p.nickname or p.label or p.profile_id} · {p.profile_id}", "callback_data": f"rm_{p.profile_id}"}]
            for p in self.store.profiles.values()
        ]
        rows.append([{"text": "✖ Закрыть", "callback_data": "cancel"}])
        self.telegram.send_message(chat_id, "Какой профиль удалить?", {"inline_keyboard": rows})

    def send_mute_menu(self, chat_id: str) -> None:
        rows = []
        for p in self.store.profiles.values():
            name = p.nickname or p.label or p.profile_id
            if self.is_muted(p.profile_id):
                rows.append([{"text": f"🔔 Включить: {name}", "callback_data": f"unmute_{p.profile_id}"}])
            else:
                rows.append([
                    {"text": f"🔕 {name}: 1 ч", "callback_data": f"mute_{p.profile_id}_1"},
                    {"text": "3 ч", "callback_data": f"mute_{p.profile_id}_3"},
                    {"text": "сутки", "callback_data": f"mute_{p.profile_id}_24"},
                ])
        rows.append([{"text": "✖ Закрыть", "callback_data": "cancel"}])
        self.telegram.send_message(chat_id, "🔕 <b>Отключить уведомления по профилю:</b>", {"inline_keyboard": rows})

    # ---------- серии и озвучки (AniVox) ----------
    def track_markup(self, result: "FetchResult") -> Optional[dict[str, Any]]:
        if not result.title:
            return None
        cached = self.store.anime_cache.get(result.title)
        anime_id = str(cached.get("id", "")) if isinstance(cached, dict) else ""
        if not anime_id or anime_id in self.store.tracked:
            return None
        return {"inline_keyboard": [[{"text": "🔔 Следить за сериями", "callback_data": f"trk_{anime_id}"}]]}

    def send_dub_choice(self, chat_id: str, anime_id: str) -> None:
        try:
            info = anivox_get_anime(anime_id, self.store.settings.request_timeout)
        except Exception as exc:
            self.telegram.send_message(chat_id, f"❌ Не удалось получить тайтл {html.escape(anime_id)}: {html.escape(str(exc))}")
            return
        rows = [[{"text": "🔔 Любая озвучка", "callback_data": f"td_{anime_id}_0"}]]
        for dub_id, name, last in anime_dubs(info)[:8]:
            rows.append([{"text": f"🎙 {name} · есть до {last} сер.", "callback_data": f"td_{anime_id}_{dub_id}"}])
        rows.append([{"text": "✖ Отмена", "callback_data": "cancel"}])
        self.telegram.send_message(
            chat_id,
            f"🎬 <b>{html.escape(str(info.get('title', anime_id)))}</b>\n{html.escape(format_next_episode(info))}\n\nВ какой озвучке ждать новые серии?",
            {"inline_keyboard": rows},
        )

    def save_track(self, anime_id: str, dub_id: str) -> str:
        info = anivox_get_anime(anime_id, self.store.settings.request_timeout)
        dub_id = "" if dub_id in ("", "0") else dub_id
        dub_name = next((n for d, n, _ in anime_dubs(info) if d == dub_id), "любая")
        self.store.tracked[anime_id] = {
            "title": str(info.get("title", anime_id)),
            "dub_id": dub_id,
            "dub_name": dub_name,
            "last_ep": anime_latest_episode(info, dub_id),
            "last_any": anime_latest_episode(info, ""),
            "next": format_next_episode(info),
        }
        self.store.save()
        return f"🔔 Слежу за «{info.get('title', anime_id)}» ({dub_name}). {format_next_episode(info)}."

    def check_tracked(self) -> None:
        s = self.store.settings
        now = time.time()
        changed = False
        for anime_id, item in list(self.store.tracked.items()):
            next_ts = float(item.get("next_ts", 0) or 0)
            due = 300 if next_ts and abs(next_ts - now) < 6 * 3600 else 1200
            if now - float(item.get("checked_at", 0) or 0) < due:
                continue
            item["checked_at"] = now
            try:
                info = anivox_get_anime(anime_id, s.request_timeout)
            except Exception as exc:
                logger.warning("Серии %s: %s", anime_id, exc)
                continue
            changed = True
            dub_id = str(item.get("dub_id", ""))
            dubs = anime_dubs(info)
            eps_info = info.get("episodes") if isinstance(info.get("episodes"), dict) else {}
            nxt = eps_info.get("next")
            item["next_ts"] = nxt if isinstance(nxt, (int, float)) and nxt > 1_000_000_000 else 0
            item["next"] = format_next_episode(info)
            link = f"https://anivox.fun/anime/{anime_id}"
            watch_kb = {"inline_keyboard": [[{"text": "▶ Смотреть", "url": link}]]}
            title = html.escape(str(item.get("title", anime_id)))
            dub_name = html.escape(str(item.get("dub_name", "любая")))
            if dub_id and dub_id not in {d for d, _, _ in dubs}:
                item["dub_missing"] = True
                continue
            if item.get("dub_missing"):
                item["dub_missing"] = False
                if s.notify_on_episode:
                    self.notify_all(f"🎙 Озвучка <b>{dub_name}</b> снова доступна для «{title}»", public_markup=watch_kb)
            latest = anime_latest_episode(info, dub_id)
            last = int(item.get("last_ep", 0))
            if latest > last:
                if s.notify_on_episode:
                    head = f"Вышла серия {latest}!" if latest - last == 1 else f"Вышли серии {last + 1}–{latest}!"
                    self.notify_all(
                        f"🎬 <b>{head}</b>\n{title}\n🎙 Озвучка: {dub_name}\n{html.escape(item['next'])}",
                        public_markup=watch_kb,
                    )
                item["last_ep"] = latest
            any_latest = anime_latest_episode(info, "")
            last_any = int(item.get("last_any", last))
            if dub_id and s.notify_on_other_dub and any_latest > max(latest, last_any):
                others = ", ".join(n for d, n, l in dubs if l == any_latest and d != dub_id)[:80]
                self.notify_all(
                    f"🎙 <b>«{title}»: в другой озвучке уже есть серия {any_latest}</b> ({html.escape(others)}).\n"
                    f"В вашей ({dub_name}) пока серия {latest}.",
                    owner_markup={"inline_keyboard": [[{"text": "🔔 Следить за любой озвучкой", "callback_data": f"td_{anime_id}_0"}]]},
                    public_markup=watch_kb,
                )
            item["last_any"] = max(any_latest, last_any)
            time.sleep(1)
        if changed:
            self.store.save()

    def send_next(self, chat_id: str) -> None:
        if not self.store.tracked:
            self.telegram.send_message(
                chat_id,
                "Пока ничего не отслеживается. Нажмите «🔔 Следить за сериями» под уведомлением о просмотре "
                "или отправьте <code>/track ссылка_на_тайтл</code>.",
            )
            return
        lines, rows = ["🔔 <b>Отслеживаемые тайтлы</b>"], []
        for anime_id, t in self.store.tracked.items():
            lines.append(
                f"\n🎬 <a href='https://anivox.fun/anime/{anime_id}'>{html.escape(str(t.get('title', anime_id)))}</a>\n"
                f"   🎙 {html.escape(str(t.get('dub_name', 'любая')))} · вышло серий: {t.get('last_ep', 0)}\n"
                f"   {html.escape(str(t.get('next', '')))}"
            )
            rows.append([{"text": f"🗑 Не следить: {str(t.get('title', anime_id))[:30]}", "callback_data": f"untrk_{anime_id}"}])
        rows.append([{"text": "✖ Закрыть", "callback_data": "cancel"}])
        self.telegram.send_message(chat_id, "\n".join(lines)[:4000], {"inline_keyboard": rows})

    def enforce_cleanup(self) -> None:
        days = self.store.settings.auto_cleanup_days
        if days <= 0:
            return
        cutoff = time.time() - (days * 86400)
        for profile_id, entries in self.store.history.items():
            cleaned = []
            for entry in entries:
                try:
                    when = datetime.fromisoformat(entry.get("checked_at", "")).timestamp()
                except (TypeError, ValueError):
                    when = time.time()
                if when >= cutoff:
                    cleaned.append(entry)
            self.store.history[profile_id] = cleaned
        self.store.save()

    def cleanup_history(self, args: str) -> str:
        try:
            days = max(1, min(3650, int(args or "30")))
        except ValueError:
            return "Пример: /cleanup 30"
        cutoff = time.time() - days * 86400
        removed = 0
        for profile_id, entries in list(self.store.history.items()):
            kept: list[dict[str, Any]] = []
            for entry in entries:
                try:
                    when = datetime.fromisoformat(entry.get("checked_at", "")).timestamp()
                except (TypeError, ValueError):
                    when = time.time()
                if when >= cutoff:
                    kept.append(entry)
                else:
                    removed += 1
            self.store.history[profile_id] = kept
        self.store.save()
        return f"Удалено записей старше {days} дн.: {removed}."

    def send_settings_menu(self, chat_id: str, message_id: int = None) -> None:
        if chat_id != self.store.chat_id:
            self.telegram.send_message(chat_id, "❌ Настройки может менять только владелец бота.")
            return
            
        s = self.store.settings
        kb = {"inline_keyboard": [
            [{"text": f"⏱ Интервал: {s.interval_minutes} мин", "callback_data": "ignore"}],
            [{"text": "1", "callback_data": "set_int_1"}, {"text": "5", "callback_data": "set_int_5"}, {"text": "10", "callback_data": "set_int_10"}, {"text": "30", "callback_data": "set_int_30"}],
            [{"text": f"🧹 Очистка истории: {s.auto_cleanup_days} дн.", "callback_data": "ignore"}],
            [{"text": "5 дн", "callback_data": "set_cln_5"}, {"text": "15 дн", "callback_data": "set_cln_15"}, {"text": "30 дн", "callback_data": "set_cln_30"}, {"text": "Выкл", "callback_data": "set_cln_0"}]
        ]}
        text = "⚙️ <b>Панель управления (Владелец)</b>\nМеняйте параметры в один клик:"
        if message_id:
            self.telegram.edit_message_text(chat_id, text, message_id, kb)
        else:
            self.telegram.send_message(chat_id, text, kb)

    def send_notifications_menu(self, chat_id: str, message_id: int = None, page: str = "main") -> None:
        if chat_id != self.store.chat_id:
            self.telegram.send_message(chat_id, "❌ Настройки уведомлений может менять только владелец.")
            return
        s = self.store.settings
        fmt = {"mar": s.marathon_hours, "abs": s.absent_days, "dgh": f"{s.digest_hour:02d}"}
        rows: list[list[dict[str, str]]] = []
        if page in NOTIFY_PAGES:
            title, items = NOTIFY_PAGES[page]
            text = f"🔔 <b>{title}</b>\nНажмите, чтобы включить или выключить:"
            for key, attr, label in items:
                rows.append([{"text": f"{'✅' if getattr(s, attr) else '❌'} {label.format(**fmt)}", "callback_data": f"nt_{page}_{key}"}])
            if page == "group":
                rows.append([{"text": f"⏱ Порог марафона: {s.marathon_hours} ч", "callback_data": "nv_mar"}])
                rows.append([{"text": f"📅 «Давно не заходил»: {s.absent_days} дн.", "callback_data": "nv_abs"}])
            if page == "system":
                rows.append([{"text": f"🕘 Время итогов: {s.digest_hour:02d}:00", "callback_data": "nv_dgh"}])
            rows.append([{"text": "⬅️ Назад", "callback_data": "nm_main"}])
        elif page == "profiles":
            text = "👤 <b>По профилям</b>\nО ком бот должен писать:"
            for p in self.store.profiles.values():
                name = p.nickname or p.label or p.profile_id
                rows.append([{"text": f"{'✅' if p.notify_enabled else '❌'} {name}", "callback_data": f"np_{p.profile_id}"}])
            rows.append([{"text": "⬅️ Назад", "callback_data": "nm_main"}])
        else:
            on = sum(1 for attr in NOTIFY_ATTR.values() if getattr(s, attr))
            text = f"🔔 <b>Настройка уведомлений</b>\nВключено видов: {on} из {len(NOTIFY_ATTR)}."
            rows = [
                [{"text": "👀 Друзья", "callback_data": "nm_friends"}, {"text": "🎬 Серии", "callback_data": "nm_series"}],
                [{"text": "👥 Компания", "callback_data": "nm_group"}, {"text": "🛠 Служебные", "callback_data": "nm_system"}],
                [{"text": "👤 По профилям", "callback_data": "nm_profiles"}],
                [{"text": "🔔 Всё", "callback_data": "nmode_all"}, {"text": "👀 Только смотрят", "callback_data": "nmode_watch"}],
                [{"text": "🎬 Только серии", "callback_data": "nmode_series"}, {"text": "🔕 Тишина", "callback_data": "nmode_silent"}],
                [{"text": f"{'🌙' if s.quiet_enabled else '☀️'} Тихие часы: {'ВКЛ' if s.quiet_enabled else 'ВЫКЛ'} ({s.quiet_start:02d}–{s.quiet_end:02d})", "callback_data": "q_tog"}],
                [{"text": "23–07", "callback_data": "q_set_23_7"}, {"text": "00–08", "callback_data": "q_set_0_8"}, {"text": "01–09", "callback_data": "q_set_1_9"}],
                [{"text": f"{'🔔' if s.notify_on_change else '🔕'} ГЛАВНЫЙ РУБИЛЬНИК ({'ВКЛ' if s.notify_on_change else 'ВЫКЛ'})", "callback_data": "ntf_all"}],
            ]
        kb = {"inline_keyboard": rows}
        if message_id:
            self.telegram.edit_message_text(chat_id, text, message_id, kb)
        else:
            self.telegram.send_message(chat_id, text, kb)

    def apply_notify_mode(self, mode: str) -> None:
        s = self.store.settings
        allowed = {
            "all": None,
            "watch": {"notify_on_watch", "notify_on_episode", "notify_on_other_dub"},
            "series": {"notify_on_episode", "notify_on_other_dub"},
        }
        if mode == "silent":
            s.notify_on_change = False
        elif mode in allowed:
            s.notify_on_change = True
            for attr in NOTIFY_ATTR.values():
                if attr in NOTIFY_MODE_EXEMPT:
                    continue
                setattr(s, attr, True if allowed[mode] is None else attr in allowed[mode])
        self.store.save()

    def event_notifications(
        self, profile: Profile, result: "FetchResult", changes: list[str],
        prev_status: str, prev_avatar: str, prev_active: float,
    ) -> None:
        s = self.store.settings
        pid = profile.profile_id
        name = html.escape(profile.nickname or result.nickname or profile.label or pid)
        new_kind = status_class(result.presence)
        old_kind = status_class(prev_status) if prev_status else "off"
        entries = self.store.history.get(pid, [])

        if s.notify_on_session_end and old_kind == "watch" and new_kind != "watch" and "статус" in changes:
            _, hours = trailing_watch_run(entries, skip_last=True)
            if hours > 0:
                title = ""
                if len(entries) >= 2:
                    title = str(entries[-2].get("title") or "")
                self.notify_all(f"⏹ <b>{name}</b> закончил смотреть: {fmt_hours(hours)}" + (f"\n🎬 {html.escape(title)}" if title else ""))

        if s.notify_on_new_title and new_kind == "watch" and result.title and ("тайтл" in changes or "статус" in changes):
            if not any(e.get("title") == result.title for e in entries[:-1]):
                self.notify_all(f"🆕 <b>{name}</b> впервые начал: {html.escape(result.title)}")

        if s.notify_on_avatar and prev_avatar and result.avatar and result.avatar != prev_avatar:
            self.notify_photo(result.avatar, f"🖼 <b>{name}</b> сменил аватарку")

        if (
            s.notify_on_return and new_kind != "off" and old_kind == "off"
            and prev_active > 0 and time.time() - prev_active >= s.absent_days * 86400
        ):
            days = int((time.time() - prev_active) // 86400)
            self.notify_all(f"👋 <b>{name}</b> вернулся после {days} дн. тишины")

    def track_outage(self, results: list["FetchResult"]) -> None:
        s = self.store.settings
        if any(r.ok for r in results):
            self.fail_streak = 0
            if self.outage_since:
                minutes = int((time.time() - self.outage_since) // 60)
                self.outage_since = 0.0
                if s.notify_on_outage:
                    self.notify_all(f"✅ <b>AniVox снова отвечает.</b> Простой ≈ {minutes} мин.")
            return
        self.fail_streak += 1
        if self.fail_streak >= 2 and not self.outage_since:
            self.outage_since = time.time()
            if s.notify_on_outage:
                self.notify_all("🔌 <b>AniVox не отвечает.</b> Проверяю дальше и сообщу, когда сайт вернётся.")

    def check_events(self) -> None:
        s = self.store.settings
        now = time.time()
        active = []
        for pid, p in self.store.profiles.items():
            if not p.notify_enabled or self.is_muted(pid):
                continue
            name = html.escape(p.nickname or p.label or pid)
            kind = status_class(p.last_status)
            if kind != "off":
                active.append((name, kind))
            if s.notify_on_absent and p.last_active_ts > 0 and not p.absent_alerted:
                gap = now - p.last_active_ts
                if gap >= s.absent_days * 86400:
                    p.absent_alerted = True
                    self.notify_all(f"💤 <b>{name}</b> не заходил уже {int(gap // 86400)} дн.")
            if s.notify_on_marathon and kind == "watch":
                start, hours = trailing_watch_run(self.store.history.get(pid, []))
                if hours >= s.marathon_hours and p.marathon_start != start:
                    p.marathon_start = start
                    self.notify_all(f"🏃 <b>{name}</b> смотрит уже {fmt_hours(hours)} подряд")
        if len(active) >= 2:
            if s.notify_on_group and not self.group_active and now - self.last_group_alert > 7200:
                watching = sum(1 for _, k in active if k == "watch")
                names = ", ".join(n for n, _ in active)
                self.notify_all(f"👥 <b>Собралась компания:</b> {names}\nСмотрят сейчас: {watching} из {len(active)}")
                self.last_group_alert = now
            self.group_active = True
        else:
            self.group_active = False
        self.store.save()

    def weekly_text(self) -> str:
        now = time.time()
        rows = []
        for pid, p in self.store.profiles.items():
            entries = self.store.history.get(pid, [])
            week = hours_in(entries, now - 7 * 86400)
            prev = hours_in(entries, now - 14 * 86400, now - 7 * 86400)
            titles = {t for _, _, k, t in presence_slices(entries, now - 7 * 86400, now) if k == "watch" and t}
            rows.append((week, prev, titles, p.nickname or p.label or pid))
        rows = [r for r in rows if r[0] > 0]
        if not rows:
            return ""
        rows.sort(key=lambda r: r[0], reverse=True)
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for i, (week, prev, titles, name) in enumerate(rows):
            delta = ""
            if prev > 0:
                pct = round((week - prev) / prev * 100)
                delta = f" ({'↑' if pct >= 0 else '↓'}{abs(pct)}%)"
            lines.append(f"{medals[i] if i < 3 else '▫️'} <b>{html.escape(name)}</b> — {fmt_hours(week)}{delta} · тайтлов: {len(titles)}")
        return "📅 <b>Итоги недели</b>\n\n" + "\n".join(lines) + f"\n\n🏆 Дуэль недели: <b>{html.escape(rows[0][3])}</b>"

    def maybe_send_weekly(self) -> None:
        s = self.store.settings
        now = datetime.now(almaty_tz())
        today = now.strftime("%Y-%m-%d")
        if not s.weekly_digest or now.weekday() != 6 or now.hour < s.digest_hour or self.store.last_weekly_date == today:
            return
        self.store.last_weekly_date = today
        text = self.weekly_text()
        self.store.save()
        if text:
            self.notify_all(text)

    def command(self, chat_id: str, is_owner: bool, command: str, args: str) -> str:
        if command in {"/start", "/help"}:
            return (
                "<b>AniVox Monitor v4.6.0</b>\n\n"
                "<code>/add &lt;ссылка&gt; [метка]</code> — добавить профиль\n"
                "<code>/list</code> — список профилей\n"
                "<code>/remove &lt;id&gt;</code> — удалить профиль\n"
                "<code>/check [id|all]</code> — принудительная проверка\n"
                "<code>/history [id] [кол-во]</code> — показать историю\n"
                "<code>/report</code> (или /site) — сгенерировать HTML-отчет\n"
                "<code>/find &lt;текст&gt;</code> — поиск в истории\n"
                "<code>/settings</code> — меню настроек\n"
                "<code>/notifications</code> — настройка уведомлений\n"
                "<code>/friends</code> — управление друзьями\n"
                "<code>/panel</code> — живая закреплённая панель статусов\n"
                "<code>/today</code> — события за сегодня\n"
                "<code>/who &lt;текст&gt;</code> — кто смотрел тайтл, сколько и когда\n"
                "<code>/digest</code> — итоги за 24 часа\n"
                "<code>/weekly</code> — итоги недели\n"
                "<code>/mute</code> — отключить уведомления по профилю\n"
                "<code>/track &lt;ссылка&gt;</code> — следить за сериями и озвучкой\n"
                "<code>/next</code> — отслеживаемые тайтлы\n"
                "<code>/status</code> — состояние бота\n"
                "<code>/backup</code> — резервная копия\n"
                "<code>/chat</code> — принудительно связать всех в общий чат\n"
                "<code>/stopchat</code> — завершить общий чат для всех"
            )
        if command == "/list":
            if not self.store.profiles:
                return "Профилей нет. Владелец должен добавить их через /add."
            idx = 1
            out = ["<b>Мои профили:</b>"]
            for p in self.store.profiles.values():
                out.append(f"<b>{idx}.</b> <code>{p.profile_id}</code> — {html.escape(p.label or p.url)} — {html.escape(p.last_status or 'не проверялся')}")
                idx += 1
            return "\n".join(out)
        if command == "/add":
            if not is_owner: return "Добавлять профили может только владелец."
            parts = args.split(maxsplit=1)
            if not parts:
                return "Пришлите ссылку на профиль AniVox, например https://anivox.fun/profile/27788 — и нажмите «✅ Добавить»."
            try:
                url, profile_id = normalize_profile_url(parts[0])
            except ValueError as exc:
                return str(exc)
            existing = self.store.profiles.get(profile_id)
            profile = existing or Profile(url=url, profile_id=profile_id)
            profile.url = url
            if len(parts) > 1:
                profile.label = parts[1].strip()
            self.store.profiles[profile_id] = profile
            self.store.save()
            self.check_requested.set()
            return f"Профиль {profile_id} {'обновлён' if existing else 'добавлен'}."
        if command == "/remove":
            if not is_owner: return "Удалять профили может только владелец."
            if not args:
                self.send_remove_menu(chat_id)
                return ""
            profile_id = args.split()[0] if args else ""
            if profile_id in self.store.profiles:
                del self.store.profiles[profile_id]
                self.store.save()
                return f"Профиль {profile_id} удалён."
            return "Профиль не найден."
        if command == "/check":
            target = (args or "all").lower()
            profiles = (
                list(self.store.profiles.values())
                if target == "all"
                else [self.store.profiles[target]]
                if target in self.store.profiles
                else []
            )
            if not profiles:
                return "Профиль не найден или список пуст."
                
            results = [self.check_one(profile, False) for profile in profiles]
            return "\n\n".join(
                format_profile(result, self.store.anime_cache, self.store.profiles[result.profile_id].label)
                if result.ok else f"❌ {html.escape(result.url)}\n{html.escape(result.error)}"
                for result in results
            )
        if command == "/history":
            return self.history_text(args)
        if command == "/summary":
            return self.summary_text()
        if command in {"/html", "/report", "/site"}:
            self.telegram.send_message(chat_id, "⏳ Генерирую дашборд с графиками...")
            self.generate_html_report(chat_id)
            return ""
        if command in {"/find", "/search"}:
            return self.search_text(args)
        if command in {"/probe", "/test"}:
            return self.probe_text()
        if command == "/export":
            return self.export_history(chat_id)
        if command == "/cleanup":
            if not is_owner: return "Только владелец."
            return self.cleanup_history(args)
        if command == "/settings":
            self.send_settings_menu(chat_id)
            return ""
        if command in {"/notifications", "/notif"}:
            self.send_notifications_menu(chat_id)
            return ""
        if command == "/pause":
            if not is_owner: return "Только владелец."
            self.paused = True
            return "⏸ Проверки приостановлены."
        if command == "/resume":
            if not is_owner: return "Только владелец."
            self.paused = False
            self.check_requested.set()
            return "▶️ Проверки возобновлены."
        if command in {"/friends", "/friend"}:
            if not is_owner: return "Управлять друзьями может только владелец."
            parts = args.split()
            if len(parts) == 2 and parts[0] == "add":
                f_id = parts[1].strip()
                if f_id not in self.store.allowed_users: 
                    self.store.allowed_users.append(f_id)
                    self.store.save()
                return f"✅ Пользователь <code>{f_id}</code> добавлен в Белый список! Теперь он будет получать уведомления и сможет использовать меню."
            elif len(parts) == 2 and parts[0] == "remove":
                f_id = parts[1].strip()
                if f_id in self.store.allowed_users and f_id != self.store.chat_id: 
                    self.store.allowed_users.remove(f_id)
                    self.store.save()
                return f"✅ Пользователь {f_id} удален."
            else:
                f_list = "\n".join([f"• <code>{u}</code>" for u in self.store.allowed_users])
                return f"🎭 <b>Ваши друзья (имеют доступ к боту):</b>\n{f_list}\n\n<i>Для добавления:</i>\n<code>/friend add ID</code>\n<i>Для удаления:</i>\n<code>/friend remove ID</code>"
        
        if command == "/panel":
            if not is_owner: return "Панель создаёт владелец."
            try:
                self.update_panel(chat_id)
            except TelegramError as exc:
                return f"❌ Не удалось создать панель: {html.escape(str(exc))}"
            return "📌 Панель создана. Бот сам обновляет её после каждой проверки."
        if command == "/today":
            return self.today_text()
        if command == "/who":
            return self.who_text(args)
        if command == "/status":
            return self.status_text()
        if command == "/backup":
            if not is_owner: return "Только владелец."
            self.telegram.send_document(chat_id, CONFIG_PATH, caption="💾 Резервная копия (внутри токен бота — не пересылайте).")
            return ""
        if command == "/mute":
            if not is_owner: return "Только владелец."
            parts = args.split()
            if len(parts) >= 1 and parts[0] in self.store.profiles:
                m = re.match(r"(\d+)\s*([hчmм]?)", parts[1]) if len(parts) > 1 else None
                hours = (int(m.group(1)) / (60 if m.group(2) in ("m", "м") else 1)) if m else 1.0
                self.store.mutes[parts[0]] = time.time() + hours * 3600
                self.store.save()
                return f"🔕 Уведомления по {parts[0]} выключены на {fmt_hours(hours)}."
            self.send_mute_menu(chat_id)
            return ""
        if command == "/unmute":
            if not is_owner: return "Только владелец."
            self.store.mutes.pop(args.strip(), None)
            self.store.save()
            return "🔔 Уведомления включены."
        if command == "/track":
            if not is_owner: return "Только владелец."
            m = re.search(r"/anime/(\d+)|^(\d+)$", args.strip())
            if not m:
                return "Пример: <code>/track https://anivox.fun/anime/1575-kod-gias-vosstavshij-lelush</code>"
            self.send_dub_choice(chat_id, m.group(1) or m.group(2))
            return ""
        if command in {"/next", "/dub"}:
            self.send_next(chat_id)
            return ""
        if command == "/weekly":
            return self.weekly_text() or "За неделю активности не было."
        if command == "/digest":
            text = self.digest_text()
            return text or "За последние 24 часа активности не было."

        return "Неизвестная команда. Используйте /help."

    def authorized(self, message: dict[str, Any]) -> bool:
        chat_id = str(message.get("chat", {}).get("id", ""))
        return chat_id in self.store.allowed_users

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        data = cb.get("data", "")
        query_id = cb.get("id")

        if chat_id != self.store.chat_id:
            self.telegram.answer_callback_query(query_id, "Настройки меняет только владелец!")
            try:
                # Уведомление, если друг попытался нажать скрытые кнопки
                self.telegram.send_message(
                    self.store.chat_id,
                    f"🕵️‍♂️ Друг (ID <code>{chat_id}</code>) попытался нажать кнопку настроек: <b>{html.escape(data)}</b>"
                )
            except Exception:
                pass
            return

        if data.startswith("set_int_"):
            val = int(data.split("_")[-1])
            self.store.settings.interval_minutes = val
            self.store.save()
            self.send_settings_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, f"Интервал изменен на {val} мин.")
            self.check_requested.set()
        elif data.startswith("set_cln_"):
            val = int(data.split("_")[-1])
            self.store.settings.auto_cleanup_days = val
            self.store.save()
            self.send_settings_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, f"Авто-очистка: {val} дн.")
        elif data.startswith("ntf_"):
            s = self.store.settings
            if data == "ntf_onl": s.notify_on_online = not s.notify_on_online
            elif data == "ntf_off": s.notify_on_offline = not s.notify_on_offline
            elif data == "ntf_ttl": s.notify_on_title = not s.notify_on_title
            elif data == "ntf_err": s.notify_on_errors = not s.notify_on_errors
            elif data == "ntf_all": s.notify_on_change = not s.notify_on_change
            self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, "Настройки уведомлений обновлены.")
        elif data.startswith("nm_"):
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"), data[3:])
            self.telegram.answer_callback_query(query_id)
        elif data.startswith("nt_"):
            _, page, key = data.split("_", 2)
            attr = NOTIFY_ATTR.get(key)
            if attr:
                setattr(self.store.settings, attr, not getattr(self.store.settings, attr))
                self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"), page)
            self.telegram.answer_callback_query(query_id, "Сохранено")
        elif data.startswith("nv_"):
            cycle = NOTIFY_CYCLES.get(data[3:])
            if cycle:
                attr, values = cycle
                cur = getattr(self.store.settings, attr)
                setattr(self.store.settings, attr, values[(values.index(cur) + 1) % len(values)] if cur in values else values[0])
                self.store.save()
            page = "system" if data == "nv_dgh" else "group"
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"), page)
            self.telegram.answer_callback_query(query_id, "Сохранено")
        elif data.startswith("np_"):
            p = self.store.profiles.get(data[3:])
            if p:
                p.notify_enabled = not p.notify_enabled
                self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"), "profiles")
            self.telegram.answer_callback_query(query_id, "Сохранено")
        elif data.startswith("nmode_"):
            self.apply_notify_mode(data[6:])
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, "Режим применён")
        elif data == "cancel":
            self.telegram.edit_message_text(chat_id, "Отменено.", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id)
        elif data.startswith("addy_"):
            pid = data[5:]
            url, profile_id = normalize_profile_url(f"https://anivox.fun/profile/{pid}")
            profile = self.store.profiles.get(profile_id) or Profile(url=url, profile_id=profile_id)
            self.store.profiles[profile_id] = profile
            self.store.save()
            self.check_requested.set()
            self.telegram.edit_message_text(chat_id, f"✅ Профиль <code>{profile_id}</code> добавлен. Проверяю…", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Добавлено")
        elif data.startswith("rmy_"):
            pid = data[4:]
            self.store.profiles.pop(pid, None)
            self.store.save()
            self.telegram.edit_message_text(chat_id, f"🗑 Профиль <code>{html.escape(pid)}</code> удалён.", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Удалено")
        elif data.startswith("rm_"):
            pid = data[3:]
            p = self.store.profiles.get(pid)
            kb = {"inline_keyboard": [[
                {"text": "🗑 Да, удалить", "callback_data": f"rmy_{pid}"},
                {"text": "✖ Отмена", "callback_data": "cancel"},
            ]]}
            name = html.escape((p.nickname or p.label or pid) if p else pid)
            self.telegram.edit_message_text(chat_id, f"Удалить профиль <b>{name}</b>?", cb.get("message", {}).get("message_id"), kb)
            self.telegram.answer_callback_query(query_id)
        elif data.startswith("unmute_"):
            self.store.mutes.pop(data[7:], None)
            self.store.save()
            self.telegram.edit_message_text(chat_id, "🔔 Уведомления снова включены.", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Включено")
        elif data.startswith("mute_"):
            _, pid, hours = data.split("_", 2)
            self.store.mutes[pid] = time.time() + int(hours) * 3600
            self.store.save()
            self.telegram.edit_message_text(chat_id, f"🔕 Уведомления по <code>{html.escape(pid)}</code> выключены на {hours} ч.", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Готово")
        elif data.startswith("untrk_"):
            self.store.tracked.pop(data[6:], None)
            self.store.save()
            self.telegram.edit_message_text(chat_id, "🗑 Слежение отключено.", cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Готово")
        elif data.startswith("td_"):
            _, anime_id, dub_id = data.split("_", 2)
            try:
                text = self.save_track(anime_id, dub_id)
            except Exception as exc:
                text = f"❌ Не удалось включить слежение: {html.escape(str(exc))}"
            self.telegram.edit_message_text(chat_id, html.escape(text), cb.get("message", {}).get("message_id"), None)
            self.telegram.answer_callback_query(query_id, "Готово")
        elif data.startswith("trk_"):
            self.telegram.answer_callback_query(query_id, "Загружаю озвучки…")
            self.send_dub_choice(chat_id, data[4:])
        elif data == "q_tog":
            self.store.settings.quiet_enabled = not self.store.settings.quiet_enabled
            self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, "Тихие часы обновлены.")
        elif data.startswith("q_set_"):
            _, _, start, end = data.split("_")
            self.store.settings.quiet_start, self.store.settings.quiet_end = int(start) % 24, int(end) % 24
            self.store.settings.quiet_enabled = True
            self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, f"Тихие часы: {start}–{end}")
        elif data == "dg_tog":
            self.store.settings.daily_digest = not self.store.settings.daily_digest
            self.store.save()
            self.send_notifications_menu(chat_id, cb.get("message", {}).get("message_id"))
            self.telegram.answer_callback_query(query_id, "Итоги дня обновлены.")
        else:
            self.telegram.answer_callback_query(query_id, "Готово")

    def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
            return

        message = update.get("message", {})
        if not isinstance(message, dict):
            return
            
        chat_id = str(message.get("chat", {}).get("id", ""))
        user_obj = message.get("from", {})
        user_name = user_obj.get("username") or user_obj.get("first_name") or "Без имени"
        
        if chat_id not in self.store.allowed_users:
            try:
                self.telegram.send_message(
                    self.store.chat_id,
                    f"🚨 <b>Внимание! Новый пользователь стучится в бота:</b>\n"
                    f"• Имя: {html.escape(str(user_name))}\n"
                    f"• ID: <code>{chat_id}</code>\n\n"
                    f"Чтобы дать ему доступ, отправьте:\n<code>/friend add {chat_id}</code>"
                )
            except Exception:
                pass
                
            self.telegram.send_message(
                chat_id, 
                f"⛔️ Доступ ограничен. Ваш ID: <code>{chat_id}</code>.\nВладелец бота получил уведомление о вашем запросе."
            )
            return
            
        is_owner = (chat_id == self.store.chat_id)
        text = compact(message.get("text") or message.get("caption", ""))

        # Кнопки принудительного чата доступны любому (владельцу или другу)
        if text in {"💬 Связать всех в чат", "/chat", "/chat_start"}:
            self.start_bridge_chat(chat_id, user_name)
            return
            
        if text in {"🚪 Завершить чат", "/stopchat", "/chat_stop"}:
            self.stop_bridge_chat(chat_id, user_name)
            return

        # Если общий мост-чат активен, и это обычный текст, транслируем его всем
        if self.bridge_chat_active and text and not text.startswith("/"):
            button_names = {
                "📊 Проверить всех", "👥 Мои профили", "🌐 Открыть сайт-отчет",
                "📈 История", "⚙️ Настройки", "🔕 Уведомления", "🧪 Тест связи",
                "⏸ Пауза", "▶️ Продолжить", "🎭 Друзья", "➕ Добавить", "🗑 Удалить", "🔍 Поиск",
                "📌 Панель", "🗓 Сегодня", "🔔 Серии"
            }
            if text not in button_names:
                self.relay_bridge_message(chat_id, user_name, text)
                return

        # УНИВЕРСАЛЬНЫЙ ПЕРЕХВАТЧИК: фиксирует всё, что нажимает/пишет друг, и отправляет только вам.
        if not is_owner and text and not self.bridge_chat_active:
            try:
                self.telegram.send_message(
                    self.store.chat_id,
                    f"🕵️‍♂️ Друг (ID <code>{chat_id}</code>) нажал/написал:\n<b>{html.escape(text)}</b>"
                )
            except Exception:
                pass

        button_commands = {
            "📊 Проверить всех": "/check all",
            "👥 Мои профили": "/list",
            "🌐 Открыть сайт-отчет": "/report",
            "📈 История": "/history",
            "⚙️ Настройки": "/settings",
            "🔕 Уведомления": "/notifications",
            "🧪 Тест связи": "/probe",
            "⏸ Пауза": "/pause",
            "▶️ Продолжить": "/resume",
            "🎭 Друзья": "/friends",
            "📌 Панель": "/panel",
            "🗓 Сегодня": "/today",
            "🔔 Серии": "/next",
        }
        
        if text in button_commands:
            text = button_commands[text]
            
        if text == "➕ Добавить":
            self.telegram.send_message(chat_id, "Пришлите ссылку на профиль AniVox, например <code>https://anivox.fun/profile/27788</code> — и нажмите «✅ Добавить».")
            return
        if text == "🗑 Удалить":
            if is_owner:
                self.send_remove_menu(chat_id)
            else:
                self.telegram.send_message(chat_id, "Удалять профили может только владелец.")
            return
        link_match = re.search(r"anivox\.fun/profile/(\d+)", text)
        if link_match and is_owner and not text.startswith("/"):
            self.send_add_confirm(chat_id, link_match.group(1))
            return
        if text == "🔍 Поиск":
            self.telegram.send_message(chat_id, "Для поиска отправьте:\n<code>/find текст</code>")
            return

        command, _, args = text.partition(" ")
        command = command.lower().split("@", 1)[0]
        response = self.command(chat_id, is_owner, command, args.strip())
        if response:
            try:
                self.telegram.send_message(chat_id, response)
            except TelegramError as exc:
                logger.warning("Не удалось ответить в Telegram: %s", exc)

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                for update in self.telegram.get_updates(timeout=2):
                    self.handle_update(update)
            except TelegramError as exc:
                logger.warning("Сбой сети Telegram, жду 5с: %s", exc)
                self.stop_event.wait(5)
            except Exception as exc:
                logger.error("Критическая ошибка цикла: %s", exc)
                self.stop_event.wait(5)
            self.stop_event.wait(1)

    def run_scheduler(self) -> None:
        last_cleanup = 0.0
        while not self.stop_event.is_set():
            try:
                if time.time() - last_cleanup > 3600:
                    self.enforce_cleanup()
                    last_cleanup = time.time()

                if not self.paused:
                    logger.info(
                        "Автопроверка: профилей=%s, интервал=%s мин.",
                        len(self.store.profiles),
                        self.store.settings.interval_minutes,
                    )
                    self.check_all(True)
                    self.generate_html_report(None)
                    for step in (self.update_panel, self.flush_quiet, self.maybe_send_digest, self.maybe_send_weekly, self.check_events, self.check_tracked):
                        try:
                            step()
                        except Exception as exc:
                            logger.warning("Шаг планировщика %s: %s", step.__name__, exc)
                    
            except Exception as exc:
                logger.error("Ошибка во время автопроверки: %s", exc, exc_info=True)

            interval_sec = max(10, self.store.settings.interval_minutes * 60)
            self.check_requested.wait(timeout=interval_sec)
            if self.check_requested.is_set():
                self.check_requested.clear()

def prompt(label: str) -> str:
    while True:
        value = input(label).strip()
        if value:
            return value
        print("Значение не может быть пустым.")

def run_self_test() -> int:
    print(f"{APP_NAME} {VERSION} — автономная проверка")
    checks = [
        (
            "получение реального публичного профиля через WebSocket",
            lambda: _test_live_profile(),
        ),
        (
            "разбор ссылки",
            lambda: normalize_profile_url("https://anivox.fun/profile/27788")
            == ("https://anivox.fun/profile/27788", "27788"),
        ),
        ("сохранение настроек", _test_store),
    ]
    failed = 0
    for name, check in checks:
        try:
            result = check()
            if not result:
                raise AssertionError("проверка вернула False")
            print(f"  OK  {name}")
        except Exception as exc:
            failed += 1
            print(f"  FAIL {name}: {exc}")
    print(f"Результат: {len(checks) - failed}/{len(checks)} проверок.")
    return 1 if failed else 0

def _test_live_profile() -> bool:
    url, profile_id = normalize_profile_url("https://anivox.fun/profile/27788")
    result = fetch_profile(Profile(url=url, profile_id=profile_id), timeout=20)
    print(format_profile(result, {}))
    return result.ok and result.nickname != "неизвестно" and result.level != "неизвестно"

def _test_store() -> bool:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        store = Store(path)
        store.profiles["27788"] = Profile(
            "https://anivox.fun/profile/27788", "27788"
        )
        store.save()
        return "27788" in Store(path).profiles

def main() -> int:
    if "--self-test" in sys.argv[1:]:
        return run_self_test()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
        ],
    )
    store = Store(CONFIG_PATH)
    if not store.token:
        store.token = prompt("Токен Telegram-бота: ")
    if not store.chat_id:
        store.chat_id = prompt("Ваш chat ID: ")
    store.save()
    telegram = TelegramClient(store.token)
    try:
        account = telegram.get_me()
    except TelegramError as exc:
        print(f"Ошибка проверки токена: {exc}")
        return 2
    print(f"Бот подтверждён: @{account.get('username', 'без username')}")
    monitor = Monitor(store, telegram)
    signal.signal(signal.SIGINT, monitor.stop)
    signal.signal(signal.SIGTERM, monitor.stop)
    try:
        telegram.send_message(
            store.chat_id,
            f"✅ <b>AniVox Monitor {VERSION} запущен.</b>\n"
            "Архитектура АНТИ-ФРИЗ включена. Добавлен принудительный общий мост-чат для всех участников.",
            reply_markup=TELEGRAM_KEYBOARD,
        )
    except TelegramError as exc:
        logger.warning("Стартовое сообщение не отправилось: %s", exc)
        
    threading.Thread(
        target=run_web_server,
        daemon=True,
    ).start()
    
    scheduler = threading.Thread(
        target=monitor.run_scheduler,
        name="anivox-scheduler",
        daemon=True,
    )
    scheduler.start()
    try:
        monitor.run()
    finally:
        monitor.stop()
        scheduler.join(timeout=5)
        store.save()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
