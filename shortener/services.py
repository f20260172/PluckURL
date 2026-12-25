import html as html_lib
import re
import secrets
import string
from datetime import timedelta
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import ClickEvent, ShortLink
from .validators import validate_alias, validate_destination_url

BASE62_ALPHABET = string.ascii_letters + string.digits
CACHE_PREFIX = "pluck:link:"


def get_client_ip(request) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "127.0.0.1")


def check_rate_limit(client_ip: str) -> tuple[bool, int, int]:
    """Fixed-window rate limiter backed by Django cache."""
    max_requests = getattr(settings, "RATE_LIMIT_MAX_REQUESTS", 20)
    window = getattr(settings, "RATE_LIMIT_WINDOW_SECONDS", 60)
    if max_requests <= 0:
        return True, 999, window

    key = f"pluck:rl:{client_ip}"
    added = cache.add(key, 1, timeout=window)
    if added:
        return True, max_requests - 1, window
    try:
        current = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)
        return True, max_requests - 1, window

    remaining = max(0, max_requests - current)
    return current <= max_requests, remaining, window


def cache_key_for(short_code: str) -> str:
    return f"{CACHE_PREFIX}{short_code}"


def cache_link(link: ShortLink) -> None:
    ttl = getattr(settings, "REDIRECT_CACHE_TTL", 300)
    if ttl <= 0:
        return
    payload = {
        "id": link.id,
        "long_url": link.long_url,
        "expires_at_ts": link.expires_at.timestamp() if link.expires_at else None,
        "max_clicks": link.max_clicks,
        "is_archived": link.is_archived,
        "is_flagged": link.is_flagged,
    }
    cache.set(cache_key_for(link.short_code), payload, timeout=ttl)


def invalidate_link_cache(short_code: str) -> None:
    cache.delete(cache_key_for(short_code))


def generate_short_code(length: int = 7) -> str:
    return "".join(secrets.choice(BASE62_ALPHABET) for _ in range(length))


def create_short_link(
    *,
    long_url: str,
    alias: str = "",
    domain: str = "pluckurl.com",
    expires_at=None,
    max_clicks: int | None = None,
    owner_token: str = "",
    supabase_user_id: str = "",
    request_host: str | None = None,
) -> ShortLink:
    long_url = validate_destination_url(long_url, request_host=request_host)

    if expires_at is None:
        default_days = getattr(settings, "DEFAULT_LINK_EXPIRY_DAYS", 0)
        if default_days > 0:
            expires_at = timezone.now() + timedelta(days=default_days)

    alias = (alias or "").strip()
    if alias:
        alias = validate_alias(alias)
        try:
            with transaction.atomic():
                link = ShortLink.objects.create(
                    short_code=alias,
                    long_url=long_url,
                    domain=domain or getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com"),
                    is_custom=True,
                    expires_at=expires_at,
                    max_clicks=max_clicks,
                    owner_token=owner_token,
                    supabase_user_id=supabase_user_id,
                )
        except IntegrityError as exc:
            raise ValidationError("That alias is already taken. Try another.") from exc
        cache_link(link)
        return link

    # Auto-generated code with collision retry
    for _ in range(8):
        code = generate_short_code(7)
        try:
            with transaction.atomic():
                link = ShortLink.objects.create(
                    short_code=code,
                    long_url=long_url,
                    domain=domain or getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com"),
                    is_custom=False,
                    expires_at=expires_at,
                    max_clicks=max_clicks,
                    owner_token=owner_token,
                    supabase_user_id=supabase_user_id,
                )
            cache_link(link)
            return link
        except IntegrityError:
            continue

    raise RuntimeError("Could not allocate a unique short code after retries.")


def parse_referrer(raw_ref: str) -> str:
    if not raw_ref:
        return "Direct"
    host = urlparse(raw_ref).hostname
    if not host:
        return "Direct"
    return host.lower()[:255]


def parse_device_type(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if not ua:
        return "Desktop"
    if any(bot in ua for bot in ("bot", "crawler", "spider", "curl", "python-requests")):
        return "Bot"
    if "ipad" in ua or "tablet" in ua:
        return "Tablet"
    if any(mob in ua for mob in ("mobile", "iphone", "android")):
        return "Mobile"
    return "Desktop"


def parse_country(request) -> str:
    for header in ("HTTP_X_VERCEL_IP_COUNTRY", "HTTP_CF_IPCOUNTRY", "HTTP_X_COUNTRY_CODE"):
        val = request.META.get(header)
        if val and val != "XX":
            return val[:64]
    return "Unknown"


def resolve_and_record_click(short_code: str, request, *, skip_cache: bool = False) -> tuple[str | None, str]:
    """
    Resolve short_code to destination URL and atomically increment click_count.
    Returns (long_url_or_None, cache_status: 'HIT' | 'MISS').
    """
    now = timezone.now()
    cache_status = "MISS"
    cached = None if skip_cache else cache.get(cache_key_for(short_code))

    if cached is not None:
        cache_status = "HIT"
        if cached["is_archived"] or cached["is_flagged"]:
            return None, cache_status
        if cached["expires_at_ts"] is not None and now.timestamp() >= cached["expires_at_ts"]:
            invalidate_link_cache(short_code)
            return None, cache_status
        link_id = cached["id"]
        long_url = cached["long_url"]
        max_clicks = cached["max_clicks"]
    else:
        try:
            link = ShortLink.objects.get(short_code=short_code)
        except ShortLink.DoesNotExist:
            return None, cache_status
        if not link.is_active():
            return None, cache_status
        cache_link(link)
        link_id = link.id
        long_url = link.long_url
        max_clicks = link.max_clicks

    # Atomic click increment + click-cap enforcement
    qs = ShortLink.objects.filter(pk=link_id, is_archived=False, is_flagged=False)
    if max_clicks is not None:
        qs = qs.filter(Q(max_clicks__isnull=True) | Q(click_count__lt=F("max_clicks")))
    updated = qs.update(click_count=F("click_count") + 1, last_clicked_at=now)

    if updated == 0:
        invalidate_link_cache(short_code)
        return None, cache_status

    ClickEvent.objects.create(
        link_id=link_id,
        referrer=parse_referrer(request.META.get("HTTP_REFERER", "")),
        device_type=parse_device_type(request.META.get("HTTP_USER_AGENT", "")),
        country=parse_country(request),
    )
    return long_url, cache_status


def unfurl_url(url: str, request_host: str | None = None) -> dict:
    """Safely fetch lightweight title/description preview for trust & safety."""
    validated = validate_destination_url(url, request_host=request_host)
    try:
        resp = requests.get(
            validated,
            timeout=3.0,
            allow_redirects=False,
            stream=True,
            headers={"User-Agent": "PluckURL-SafetyCheck/1.0"},
        )
        raw = resp.raw.read(65536, decode_content=True)
        text = raw.decode("utf-8", errors="ignore")
        title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        desc_match = re.search(
            r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
            text,
            re.I | re.S,
        )
        title = html_lib.unescape(re.sub(r"\s+", " ", title_match.group(1)).strip()) if title_match else ""
        desc = html_lib.unescape(re.sub(r"\s+", " ", desc_match.group(1)).strip()) if desc_match else ""
        return {
            "safe": True,
            "status_code": resp.status_code,
            "title": title[:140] or urlparse(validated).hostname,
            "description": desc[:200],
            "hostname": urlparse(validated).hostname,
            "https": urlparse(validated).scheme == "https",
        }
    except requests.RequestException:
        return {
            "safe": True,
            "status_code": None,
            "title": urlparse(validated).hostname,
            "description": "Destination unreachable for live preview, but passed URL safety checks.",
            "hostname": urlparse(validated).hostname,
            "https": urlparse(validated).scheme == "https",
        }
