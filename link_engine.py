"""Smart link expansion, Amazon/EarnKaro affiliate replacement, and deal text cleaner."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

URL_REGEX = re.compile(r"(https?://[^\s<>()\[\]{}\"']+)", re.IGNORECASE)
ASIN_PATTERNS = [
    re.compile(r"/(?:dp|gp/product|gp/aw/d|o/ASIN|exec/obidos/ASIN)/([A-Z0-9]{10})(?:[/?]|$)", re.IGNORECASE),
    re.compile(r"[?&](?:asin|ASIN)=([A-Z0-9]{10})(?:&|$)", re.IGNORECASE),
]
META_REFRESH_RE = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url=([^"\'>\s]+)',
    re.IGNORECASE,
)
JS_LOCATION_RE = re.compile(
    r'(?:window\.location(?:\.href)?|location\.replace)\s*(?:=|\()\s*["\'](https?://[^"\']+)["\']',
    re.IGNORECASE,
)

SHORTENER_DOMAINS = {
    "amzn.to",
    "amzn.in",
    "bit.ly",
    "fkrt.it",
    "fkrt.cc",
    "ekaro.in",
    "tinyurl.com",
    "t.co",
    "goo.gl",
    "cutt.ly",
    "rb.gy",
    "is.gd",
    "shorturl.at",
    "mdeal.in",
    "extp.in",
    "myntr.it",
    "ajiio.in",
    "clnk.in",
    "fas.st",
    "bityl.co",
    "tiny.cc",
    "ow.ly",
    "dl.flipkart.com",
    "s.click.aliexpress.com",
}

AMAZON_DOMAINS = {
    "amazon.in",
    "www.amazon.in",
    "m.amazon.in",
    "smile.amazon.in",
    "amazon.com",
    "www.amazon.com",
    "m.amazon.com",
    "amzn.in",
    "amzn.to",
}

AFFILIATE_AND_TRACKING_PARAMS = {
    "tag",
    "linkcode",
    "camp",
    "creative",
    "creativeasin",
    "ascsubtag",
    "ref",
    "ref_",
    "psc",
    "_encoding",
    "dib",
    "dib_tag",
    "qid",
    "sr",
    "sp_csd",
    "sprefix",
    "crid",
    "cv_ct_cx",
    "pd_rd_w",
    "pd_rd_wg",
    "pd_rd_r",
    "pf_rd_p",
    "pf_rd_r",
    "pf_rd_s",
    "pf_rd_t",
    "pf_rd_i",
    "content-id",
    "affid",
    "affextparam1",
    "affextparam2",
    "aff_id",
    "clickid",
    "subid",
    "pid",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "fbclid",
    "igshid",
}

PROMO_LINE_PATTERNS = [
    re.compile(r"^\s*(?:join|follow|subscribe|share|loot|deals)\s*(?:us|now|here|channel|@)?\s*[:\-|>]?\s*(?:https?://t\.me/|@\w+)", re.IGNORECASE),
    re.compile(r"^\s*(?:channel|backup|main\s*channel|updates)\s*[:\-]\s*(?:https?://t\.me/|@\w+)", re.IGNORECASE),
]


@dataclass
class LinkConversion:
    original_url: str
    expanded_url: str
    converted_url: str | None
    kind: str  # "amazon" | "non_amazon" | "telegram"
    deal_key: str | None = None
    deal_type: str = "url"
    note: str = ""


@dataclass
class DealProcessResult:
    should_post: bool
    skip_reason: str = ""
    cleaned_text: str = ""
    title_preview: str = ""
    conversions: list[LinkConversion] = field(default_factory=list)
    deal_keys: list[tuple[str, str, str, str]] = field(default_factory=list)

    @property
    def primary_original_link(self) -> str:
        return self.conversions[0].original_url if self.conversions else ""

    @property
    def primary_converted_link(self) -> str:
        for conv in self.conversions:
            if conv.converted_url:
                return conv.converted_url
        return ""


def _trim_url_punctuation(url: str) -> tuple[str, str]:
    """Separate trailing punctuation that shouldn't belong to a URL."""
    trailing = ""
    while url and url[-1] in ".,;:!?)]}\"'":
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        trailing = url[-1] + trailing
        url = url[:-1]
    return url, trailing


def _hostname(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_telegram_url(url: str) -> bool:
    host = _hostname(url)
    return host in {"t.me", "telegram.me", "telegram.dog"} or host.endswith(".t.me")


def is_amazon_url(url: str) -> bool:
    host = _hostname(url)
    return host in AMAZON_DOMAINS or any(host.endswith(f".{d}") for d in ("amazon.in", "amazon.com"))


def extract_amazon_asin(url: str) -> str | None:
    for pattern in ASIN_PATTERNS:
        match = pattern.search(url)
        if match:
            return match.group(1).upper()
    return None


def expand_url(url: str, timeout: int = 8) -> str:
    """Resolve HTTP and simple HTML/JS redirects to uncover the real destination URL."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"})

    current = url
    for _ in range(4):
        try:
            resp = session.get(current, allow_redirects=True, timeout=timeout, stream=True)
            final_url = resp.url or current
            content_type = (resp.headers.get("Content-Type") or "").lower()
            host = _hostname(final_url)

            # Inspect small HTML interstitials on shorteners that use meta-refresh or JS redirect
            if "text/html" in content_type and (host in SHORTENER_DOMAINS or final_url == current):
                snippet = resp.raw.read(16384, decode_content=True).decode("utf-8", errors="ignore")
                resp.close()
                meta_match = META_REFRESH_RE.search(snippet)
                if meta_match:
                    next_url = html.unescape(meta_match.group(1).strip())
                    if next_url.startswith("http") and next_url != final_url:
                        current = next_url
                        continue
                js_match = JS_LOCATION_RE.search(snippet)
                if js_match:
                    next_url = html.unescape(js_match.group(1).strip())
                    if next_url.startswith("http") and next_url != final_url:
                        current = next_url
                        continue
            else:
                resp.close()
            return final_url
        except requests.RequestException:
            return current
    return current


def strip_affiliate_params(url: str) -> str:
    """Remove affiliate, tracking, and UTM parameters while keeping product query params."""
    parsed = urlparse(url)
    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in AFFILIATE_AND_TRACKING_PARAMS
    ]
    clean_query = urlencode(filtered_params, doseq=True)
    return urlunparse((parsed.scheme or "https", parsed.netloc, parsed.path, "", clean_query, ""))


def rewrite_amazon_url(expanded_url: str, amazon_tag: str) -> tuple[str, str | None]:
    """Strip existing Amazon affiliate tags and apply the user's tag. Returns (url, asin)."""
    parsed = urlparse(expanded_url)
    host = (parsed.hostname or "www.amazon.in").lower()
    if host in {"amzn.to", "amzn.in", "m.amazon.in", "smile.amazon.in"}:
        host = "www.amazon.in"
    elif host in {"m.amazon.com"}:
        host = "www.amazon.com"

    asin = extract_amazon_asin(expanded_url)
    if asin:
        canonical = f"https://{host}/dp/{asin}?{urlencode({'tag': amazon_tag})}"
        return canonical, asin

    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in AFFILIATE_AND_TRACKING_PARAMS
    ]
    filtered_params.append(("tag", amazon_tag))
    rebuilt = urlunparse(
        ("https", host, parsed.path or "/", "", urlencode(filtered_params, doseq=True), "")
    )
    return rebuilt, None


def _extract_converted_url(payload: Any) -> str | None:
    if isinstance(payload, str) and payload.startswith("http"):
        return payload.strip()
    if isinstance(payload, dict):
        for key in ("data", "converted_url", "affiliate_link", "short_link", "url", "link"):
            val = payload.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val.strip()
            if isinstance(val, dict):
                nested = _extract_converted_url(val)
                if nested:
                    return nested
    return None


def convert_earnkaro_url(url: str, token: str, endpoint: str, timeout: int = 10) -> tuple[str | None, str]:
    """Convert a non-Amazon retail URL via EarnKaro's link converter API."""
    if not token:
        return None, "No EarnKaro API token configured"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
    }
    payload = {"deal": url, "convert_option": "convert_only"}

    try:
        resp = requests.post(endpoint, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        return None, f"EarnKaro request failed: {exc}"

    if resp.status_code != 200:
        return None, f"EarnKaro HTTP {resp.status_code}"

    try:
        data = resp.json()
    except ValueError:
        text_body = resp.text.strip()
        if text_body.startswith("http"):
            return text_body, ""
        return None, "EarnKaro returned non-JSON response"

    converted = _extract_converted_url(data)
    if converted:
        return converted, ""

    message = data.get("message") or data.get("error") or "Unsupported merchant or invalid token"
    return None, str(message)


def _normalize_dedupe_url(url: str) -> str:
    clean = strip_affiliate_params(url)
    parsed = urlparse(clean)
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", parsed.query, ""))


def _apply_entity_urls_to_text(raw_text: str, entities: list[Any] | None) -> str:
    """Materialize hidden Telegram TextUrl entities inline so no affiliate link is lost."""
    if not raw_text or not entities:
        return raw_text

    # Sort descending by offset to splice safely without shifting earlier offsets.
    text_url_spans: list[tuple[int, int, str]] = []
    for ent in entities:
        ent_url = getattr(ent, "url", None)
        offset = getattr(ent, "offset", None)
        length = getattr(ent, "length", None)
        if ent_url and isinstance(offset, int) and isinstance(length, int) and length > 0:
            text_url_spans.append((offset, offset + length, str(ent_url).strip()))

    if not text_url_spans:
        return raw_text

    # Telethon entity offsets are UTF-16 code units.
    utf16_bytes = raw_text.encode("utf-16-le")
    for start, end, ent_url in sorted(text_url_spans, key=lambda x: x[0], reverse=True):
        byte_start = start * 2
        byte_end = end * 2
        if byte_start < 0 or byte_end > len(utf16_bytes):
            continue
        label = utf16_bytes[byte_start:byte_end].decode("utf-16-le", errors="ignore")
        if ent_url in label or label.strip().startswith("http"):
            continue
        replacement = f"{label} ({ent_url})".encode("utf-16-le")
        utf16_bytes = utf16_bytes[:byte_start] + replacement + utf16_bytes[byte_end:]

    return utf16_bytes.decode("utf-16-le", errors="ignore")


def clean_message_text(
    text: str,
    source_channels: list[str],
    target_channel: str,
    channel_footer: str,
    append_footer: bool,
    strip_source_mentions: bool,
) -> str:
    """Remove source channel promos/@mentions and append target channel footer."""
    target_lower = target_channel.strip().lower()
    source_handles = {ch.lstrip("@").lower() for ch in source_channels if ch and not ch.lstrip("-").isdigit()}

    lines = text.splitlines()
    kept_lines: list[str] = []
    for line in lines:
        updated = line

        # Remove explicit source t.me/channel links
        for handle in source_handles:
            updated = re.sub(
                rf"https?://(?:t\.me|telegram\.me)/{re.escape(handle)}(?:/\d+)?",
                "",
                updated,
                flags=re.IGNORECASE,
            )
            updated = re.sub(rf"@{re.escape(handle)}\b", "", updated, flags=re.IGNORECASE)

        if strip_source_mentions:
            # Remove other @mentions except our own target channel
            def _replace_mention(match: re.Match[str]) -> str:
                mention = match.group(0)
                return mention if mention.lower() == target_lower else ""

            updated = re.sub(r"@[A-Za-z0-9_]{3,}", _replace_mention, updated)

        # Drop lines that were purely promotional "Join @..." / "Follow t.me/..."
        stripped = updated.strip()
        if any(pat.search(stripped) for pat in PROMO_LINE_PATTERNS):
            continue

        # Collapse extra inline spaces caused by stripped mentions
        updated = re.sub(r"[ \t]{2,}", " ", updated).strip()
        if updated or (kept_lines and kept_lines[-1] != ""):
            kept_lines.append(updated)

    result = "\n".join(kept_lines).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)

    if append_footer and channel_footer:
        if channel_footer.lower() not in result.lower():
            result = f"{result}\n\n{channel_footer}" if result else channel_footer

    return result.strip()


def extract_title_preview(text: str, fallback_url: str = "") -> str:
    for line in text.splitlines():
        cleaned = URL_REGEX.sub("", line).strip(" -|:\t")
        if len(cleaned) >= 4:
            return cleaned[:100]
    return fallback_url[:100] if fallback_url else "(Media / No text)"


def process_deal_message(
    raw_text: str,
    config: dict[str, Any],
    entities: list[Any] | None = None,
) -> DealProcessResult:
    """Run blacklist, link expansion, affiliate conversion, and text cleanup on a message."""
    working_text = _apply_entity_urls_to_text(raw_text or "", entities)

    # Check blacklist keywords against full text (including materialized entity URLs)
    lowered_text = working_text.lower()
    for keyword in config.get("blacklist_keywords", []):
        kw = str(keyword).strip().lower()
        if kw and kw in lowered_text:
            return DealProcessResult(
                should_post=False,
                skip_reason=f"Blacklisted keyword matched: '{keyword}'",
                title_preview=extract_title_preview(working_text),
            )

    raw_matches = URL_REGEX.findall(working_text)
    unique_urls: list[str] = []
    seen_raw: set[str] = set()
    for candidate in raw_matches:
        clean_url, _ = _trim_url_punctuation(candidate)
        if clean_url and clean_url not in seen_raw:
            seen_raw.add(clean_url)
            unique_urls.append(clean_url)

    amazon_tag = config.get("amazon_tag") or "mkpixel-21"
    earnkaro_token = config.get("earnkaro_token") or ""
    earnkaro_endpoint = config.get("earnkaro_endpoint") or "https://ekaro-api.affiliaters.in/api/converter/public"
    fallback_mode = config.get("non_amazon_fallback") or "skip"

    conversions: list[LinkConversion] = []
    replacements: dict[str, str] = {}
    deal_keys: list[tuple[str, str, str, str]] = []
    product_link_count = 0

    for orig_url in unique_urls:
        if is_telegram_url(orig_url):
            conversions.append(
                LinkConversion(
                    original_url=orig_url,
                    expanded_url=orig_url,
                    converted_url=None,
                    kind="telegram",
                    note="Telegram link ignored for affiliate conversion",
                )
            )
            continue

        expanded = expand_url(orig_url)

        if is_telegram_url(expanded):
            conversions.append(
                LinkConversion(
                    original_url=orig_url,
                    expanded_url=expanded,
                    converted_url=None,
                    kind="telegram",
                    note="Expanded to Telegram link",
                )
            )
            continue

        product_link_count += 1

        if is_amazon_url(expanded):
            converted, asin = rewrite_amazon_url(expanded, amazon_tag)
            deal_key = f"ASIN:{asin}" if asin else f"URL:{_normalize_dedupe_url(expanded)}"
            deal_type = "asin" if asin else "url"
            conv = LinkConversion(
                original_url=orig_url,
                expanded_url=expanded,
                converted_url=converted,
                kind="amazon",
                deal_key=deal_key,
                deal_type=deal_type,
                note=f"Amazon tag '{amazon_tag}' applied" + (f" (ASIN: {asin})" if asin else ""),
            )
            conversions.append(conv)
            replacements[orig_url] = converted
            deal_keys.append((deal_key, deal_type, orig_url, converted))
        else:
            clean_non_amz = strip_affiliate_params(expanded)
            converted, err = convert_earnkaro_url(clean_non_amz, earnkaro_token, earnkaro_endpoint)
            if converted:
                deal_key = f"URL:{_normalize_dedupe_url(clean_non_amz)}"
                conv = LinkConversion(
                    original_url=orig_url,
                    expanded_url=expanded,
                    converted_url=converted,
                    kind="non_amazon",
                    deal_key=deal_key,
                    deal_type="url",
                    note="Converted via EarnKaro API",
                )
                conversions.append(conv)
                replacements[orig_url] = converted
                deal_keys.append((deal_key, "url", orig_url, converted))
            elif fallback_mode == "keep_clean":
                deal_key = f"URL:{_normalize_dedupe_url(clean_non_amz)}"
                conv = LinkConversion(
                    original_url=orig_url,
                    expanded_url=expanded,
                    converted_url=clean_non_amz,
                    kind="non_amazon",
                    deal_key=deal_key,
                    deal_type="url",
                    note=f"Fallback keep_clean ({err})",
                )
                conversions.append(conv)
                replacements[orig_url] = clean_non_amz
                deal_keys.append((deal_key, "url", orig_url, clean_non_amz))
            elif fallback_mode == "keep_original":
                deal_key = f"URL:{_normalize_dedupe_url(clean_non_amz)}"
                conv = LinkConversion(
                    original_url=orig_url,
                    expanded_url=expanded,
                    converted_url=orig_url,
                    kind="non_amazon",
                    deal_key=deal_key,
                    deal_type="url",
                    note=f"Fallback keep_original ({err})",
                )
                conversions.append(conv)
                replacements[orig_url] = orig_url
                deal_keys.append((deal_key, "url", orig_url, orig_url))
            else:
                conversions.append(
                    LinkConversion(
                        original_url=orig_url,
                        expanded_url=expanded,
                        converted_url=None,
                        kind="non_amazon",
                        note=f"Skipped non-Amazon link ({err})",
                    )
                )

    if config.get("require_product_link", True) and product_link_count == 0:
        return DealProcessResult(
            should_post=False,
            skip_reason="No shopping/product link found in message",
            title_preview=extract_title_preview(working_text),
            conversions=conversions,
        )

    if product_link_count > 0 and not any(c.converted_url for c in conversions if c.kind != "telegram"):
        reason = conversions[0].note if conversions else "No convertible affiliate links"
        return DealProcessResult(
            should_post=False,
            skip_reason=reason,
            title_preview=extract_title_preview(working_text, unique_urls[0] if unique_urls else ""),
            conversions=conversions,
        )

    # Replace URLs inside working_text in reverse length order to avoid partial prefix collisions.
    replaced_text = working_text
    for orig in sorted(replacements.keys(), key=len, reverse=True):
        replaced_text = replaced_text.replace(orig, replacements[orig])

    # Re-check blacklist on expanded URLs in case a shortener masked a blacklisted domain.
    expanded_blob = " ".join(c.expanded_url.lower() for c in conversions)
    for keyword in config.get("blacklist_keywords", []):
        kw = str(keyword).strip().lower()
        if kw and kw in expanded_blob:
            return DealProcessResult(
                should_post=False,
                skip_reason=f"Blacklisted keyword in expanded URL: '{keyword}'",
                title_preview=extract_title_preview(replaced_text),
                conversions=conversions,
            )

    cleaned_text = clean_message_text(
        text=replaced_text,
        source_channels=config.get("source_channels", []),
        target_channel=config.get("target_channel", "@AK_PixelDeals"),
        channel_footer=config.get("channel_footer", ""),
        append_footer=bool(config.get("append_footer", True)),
        strip_source_mentions=bool(config.get("strip_source_mentions", True)),
    )

    title_preview = extract_title_preview(
        cleaned_text,
        conversions[0].converted_url or conversions[0].original_url if conversions else "",
    )

    return DealProcessResult(
        should_post=True,
        cleaned_text=cleaned_text,
        title_preview=title_preview,
        conversions=conversions,
        deal_keys=deal_keys,
    )
