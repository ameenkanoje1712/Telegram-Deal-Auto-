"""Thread-safe configuration manager for AK Pixel Deals Auto-Cloner."""

from __future__ import annotations

import copy
import json
import re
import threading
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULT_BLACKLIST = [
    "rummy",
    "betting",
    "telegram.me/joinchat",
    "t.me/joinchat",
    "casino",
    "teen patti",
    "dream11",
    "fantasy",
    "18+",
    "loan app",
    "gambling",
    "satta",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "api_id": "",
    "api_hash": "",
    "phone_number": "",
    "source_channels": [],
    "target_channel": "@AK_PixelDeals",
    "amazon_tag": "mkpixel-21",
    "earnkaro_token": "",
    "earnkaro_endpoint": "https://ekaro-api.affiliaters.in/api/converter/public",
    "non_amazon_fallback": "skip",  # "skip" | "keep_clean" | "keep_original"
    "append_footer": True,
    "channel_footer": "Join @AK_PixelDeals for more loot!",
    "strip_source_mentions": True,
    "require_product_link": True,
    "blacklist_keywords": list(DEFAULT_BLACKLIST),
    "delay_min": 5,
    "delay_max": 15,
    "dedupe_hours": 72,
}


def normalize_channel(raw: str) -> str:
    """Normalize a Telegram channel username or t.me link into '@username' or numeric ID."""
    value = (raw or "").strip()
    if not value:
        return ""
    if re.fullmatch(r"-?\d+", value):
        return value
    value = re.sub(r"^(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/", "", value, flags=re.IGNORECASE)
    value = value.split("?")[0].strip().strip("/")
    if not value:
        return ""
    # Do not mangle private invite links (+hash or joinchat/...)
    if value.startswith("+") or value.lower().startswith("joinchat/"):
        return value
    value = value.split("/")[0].strip()
    if not value:
        return ""
    return value if value.startswith("@") else f"@{value}"


def _parse_channel_list(channels: Any) -> list[str]:
    if isinstance(channels, str):
        items = [part.strip() for part in re.split(r"[\n,]+", channels) if part.strip()]
    elif isinstance(channels, list):
        items = [str(item).strip() for item in channels if str(item).strip()]
    else:
        return []
    seen: set[str] = set()
    normalized: list[str] = []
    for item in items:
        norm = normalize_channel(item)
        key = norm.lower()
        if norm and key not in seen:
            seen.add(key)
            normalized.append(norm)
    return normalized


def _parse_blacklist(keywords: Any) -> list[str]:
    if isinstance(keywords, str):
        items = [part.strip() for part in re.split(r"[\n,]+", keywords) if part.strip()]
    elif isinstance(keywords, list):
        items = [str(item).strip() for item in keywords if str(item).strip()]
    else:
        return list(DEFAULT_BLACKLIST)
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    return cleaned


def _coerce_int(value: Any, default: int, minimum: int = 0, maximum: int = 86400) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


class ConfigManager:
    """Loads, validates, and persists dashboard configuration in config.json."""

    def __init__(self, config_path: Path = CONFIG_PATH) -> None:
        self.config_path = config_path
        self._lock = threading.RLock()
        self._config = self._load_or_create()

    def _load_or_create(self) -> dict[str, Any]:
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return self._sanitize(raw)
            except (OSError, json.JSONDecodeError):
                pass
        default_copy = copy.deepcopy(DEFAULT_CONFIG)
        self._write_file(default_copy)
        return default_copy

    def _write_file(self, data: dict[str, Any]) -> None:
        self.config_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _sanitize(self, incoming: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
        merged = copy.deepcopy(base if base is not None else DEFAULT_CONFIG)
        for key in DEFAULT_CONFIG:
            if key in incoming:
                merged[key] = incoming[key]

        merged["api_id"] = str(merged.get("api_id") or "").strip()
        merged["api_hash"] = str(merged.get("api_hash") or "").strip()
        merged["phone_number"] = str(merged.get("phone_number") or "").strip()
        merged["source_channels"] = _parse_channel_list(merged.get("source_channels"))
        merged["target_channel"] = normalize_channel(str(merged.get("target_channel") or "@AK_PixelDeals")) or "@AK_PixelDeals"
        merged["amazon_tag"] = str(merged.get("amazon_tag") or "mkpixel-21").strip() or "mkpixel-21"
        merged["earnkaro_token"] = str(merged.get("earnkaro_token") or "").strip()
        merged["earnkaro_endpoint"] = (
            str(merged.get("earnkaro_endpoint") or DEFAULT_CONFIG["earnkaro_endpoint"]).strip()
            or DEFAULT_CONFIG["earnkaro_endpoint"]
        )

        fallback = str(merged.get("non_amazon_fallback") or "skip").strip().lower()
        if fallback not in {"skip", "keep_clean", "keep_original"}:
            fallback = "skip"
        merged["non_amazon_fallback"] = fallback

        merged["append_footer"] = bool(merged.get("append_footer", True))
        merged["channel_footer"] = str(merged.get("channel_footer") or "").strip()
        merged["strip_source_mentions"] = bool(merged.get("strip_source_mentions", True))
        merged["require_product_link"] = bool(merged.get("require_product_link", True))
        merged["blacklist_keywords"] = _parse_blacklist(merged.get("blacklist_keywords"))

        delay_min = _coerce_int(merged.get("delay_min"), 5, minimum=0, maximum=300)
        delay_max = _coerce_int(merged.get("delay_max"), 15, minimum=0, maximum=600)
        if delay_max < delay_min:
            delay_max = delay_min
        merged["delay_min"] = delay_min
        merged["delay_max"] = delay_max
        merged["dedupe_hours"] = _coerce_int(merged.get("dedupe_hours"), 72, minimum=0, maximum=8760)
        return merged

    def get(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._config)

    def update(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._config = self._sanitize(updates, base=self._config)
            self._write_file(self._config)
            return copy.deepcopy(self._config)
