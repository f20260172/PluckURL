import json
from datetime import timedelta

import jwt
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import AbuseReport, ClickEvent, ShortLink
from .services import (
    check_rate_limit,
    create_short_link,
    get_client_ip,
    invalidate_link_cache,
    resolve_and_record_click,
    unfurl_url,
)
from .validators import validate_alias, validate_destination_url


def _get_owner_token(request) -> str:
    return (
        request.headers.get("X-Owner-Token")
        or request.COOKIES.get("pluck_owner")
        or ""
    ).strip()


def _get_supabase_user_id(request) -> str:
    secret = getattr(settings, "SUPABASE_JWT_SECRET", "")
    if not secret:
        return ""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return ""
    token = auth.split(" ", 1)[1].strip()
    if not token:
        return ""
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience="authenticated",
        )
        return str(payload.get("sub") or "")
    except jwt.PyJWTError:
        return ""


def _is_link_owner(link: ShortLink, owner_token: str, supabase_uid: str) -> bool:
    if link.supabase_user_id:
        return bool(supabase_uid) and link.supabase_user_id == supabase_uid
    return (not link.owner_token) or (bool(owner_token) and link.owner_token == owner_token)


def _serialize_link(link: ShortLink, request, owner_token: str = "", supabase_uid: str = "") -> dict:
    scheme = "https" if request.is_secure() else "http"
    host = request.get_host() if hasattr(request, "get_host") else "localhost:8000"
    short_url = f"{scheme}://{host}/{link.short_code}"
    display_domain = link.domain or getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com")
    return {
        "id": link.id,
        "short_code": link.short_code,
        "short_url": short_url,
        "display_url": f"{display_domain}/{link.short_code}",
        "long_url": link.long_url,
        "domain": display_domain,
        "is_custom": link.is_custom,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "max_clicks": link.max_clicks,
        "click_count": link.click_count,
        "is_archived": link.is_archived,
        "is_flagged": link.is_flagged,
        "is_expired": link.is_expired(),
        "created_at": link.created_at.isoformat(),
        "last_clicked_at": link.last_clicked_at.isoformat() if link.last_clicked_at else None,
        "is_owner": _is_link_owner(link, owner_token, supabase_uid),
    }


def _parse_json(request) -> dict:
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}


@ensure_csrf_cookie
@require_GET
def index(request):
    context = {
        "primary_domain": getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com"),
        "min_alias_length": getattr(settings, "MIN_ALIAS_LENGTH", 5),
        "rate_limit_max": getattr(settings, "RATE_LIMIT_MAX_REQUESTS", 20),
        "rate_limit_window": getattr(settings, "RATE_LIMIT_WINDOW_SECONDS", 60),
        "supabase_url": getattr(settings, "SUPABASE_URL", ""),
        "supabase_anon_key": getattr(settings, "SUPABASE_ANON_KEY", ""),
    }
    return render(request, "shortener/index.html", context)


@require_GET
def popular_dashboard(request):
    popular = ShortLink.objects.filter(is_archived=False, is_flagged=False).order_by("-click_count")[:20]
    return render(request, "shortener/popular.html", {"links": popular})


@require_GET
def analytics_page(request, short_code: str | None = None):
    all_links = list(ShortLink.objects.filter(is_flagged=False).order_by("-click_count", "-created_at")[:50])
    selected = None
    if short_code:
        selected = get_object_or_404(ShortLink, short_code=short_code)
    elif all_links:
        selected = all_links[0]

    today = timezone.now().date()
    start_14 = today - timedelta(days=13)

    daily_bars = []
    clicks_14d = 0
    clicks_today = 0
    top_referrer = "Direct"
    referrers = []
    devices = []
    countries = []
    expires_label = "Never"

    if selected:
        daily_qs = (
            ClickEvent.objects.filter(link=selected, clicked_at__date__gte=start_14)
            .annotate(day=TruncDate("clicked_at"))
            .values("day")
            .annotate(count=Count("id"))
        )
        daily_map = {row["day"]: row["count"] for row in daily_qs}
        raw_counts = [daily_map.get(start_14 + timedelta(days=i), 0) for i in range(14)]
        max_bar = max(1, *raw_counts)

        for i in range(14):
            d = start_14 + timedelta(days=i)
            cnt = raw_counts[i]
            clicks_14d += cnt
            if d == today:
                clicks_today = cnt
            daily_bars.append({
                "date": d.strftime("%d %b"),
                "count": cnt,
                "height_pct": max(6, int((cnt / max_bar) * 100)) if cnt > 0 else 4,
                "is_today": d == today,
            })

        total_events = ClickEvent.objects.filter(link=selected).count()
        ref_qs = (
            ClickEvent.objects.filter(link=selected)
            .values("referrer")
            .annotate(count=Count("id"))
            .order_by("-count")[:6]
        )
        for idx, r in enumerate(ref_qs):
            if idx == 0:
                top_referrer = r["referrer"]
            share = round((r["count"] / total_events) * 100) if total_events else 0
            referrers.append({"source": r["referrer"], "clicks": r["count"], "share": f"{share}%"})

        devices = list(
            ClickEvent.objects.filter(link=selected)
            .values("device_type")
            .annotate(count=Count("id"))
            .order_by("-count")[:5]
        )
        countries = list(
            ClickEvent.objects.filter(link=selected)
            .values("country")
            .annotate(count=Count("id"))
            .order_by("-count")[:5]
        )

        if selected.expires_at:
            delta = selected.expires_at - timezone.now()
            if delta.total_seconds() <= 0:
                expires_label = "Expired"
            elif delta.days >= 1:
                expires_label = f"{delta.days} day{'s' if delta.days != 1 else ''}"
            else:
                hours = max(1, int(delta.total_seconds() // 3600))
                expires_label = f"{hours} hr{'s' if hours != 1 else ''}"
        elif selected.max_clicks is not None:
            left = max(0, selected.max_clicks - selected.click_count)
            expires_label = f"{left} clicks left"

    scheme = "https" if request.is_secure() else "http"
    host = request.get_host()
    short_url = f"{scheme}://{host}/{selected.short_code}" if selected else ""

    return render(
        request,
        "shortener/analytics.html",
        {
            "primary_domain": getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com"),
            "all_links": all_links,
            "selected": selected,
            "short_url": short_url,
            "clicks_14d": clicks_14d,
            "clicks_today": clicks_today,
            "top_referrer": top_referrer,
            "expires_label": expires_label,
            "daily_bars": daily_bars,
            "referrers": referrers,
            "devices": devices,
            "countries": countries,
        },
    )


@require_GET
def api_health(request):
    db_ok = True
    cache_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        db_ok = False
    try:
        cache.set("pluck:health", "ok", timeout=5)
        cache_ok = cache.get("pluck:health") == "ok"
    except Exception:
        cache_ok = False

    status = 200 if (db_ok and cache_ok) else 503
    return JsonResponse({"ok": db_ok and cache_ok, "db": db_ok, "cache": cache_ok}, status=status)


@require_GET
def api_check_alias(request):
    alias = (request.GET.get("alias") or "").strip()
    if not alias:
        return JsonResponse({"valid": False, "available": False, "message": "Enter an alias to check."})
    try:
        alias = validate_alias(alias)
    except ValidationError as exc:
        return JsonResponse({"valid": False, "available": False, "message": exc.message})

    exists = ShortLink.objects.filter(short_code=alias).exists()
    if exists:
        return JsonResponse({"valid": True, "available": False, "message": "That alias is already taken."})
    return JsonResponse({"valid": True, "available": True, "message": "Alias is available!"})


@require_http_methods(["GET", "POST"])
def api_links_collection(request):
    owner_token = _get_owner_token(request)
    supabase_uid = _get_supabase_user_id(request)

    if request.method == "GET":
        include_archived = request.GET.get("include_archived") == "1"
        sort_by = request.GET.get("sort", "recent")
        qs = ShortLink.objects.filter(is_flagged=False)
        if not include_archived:
            qs = qs.filter(is_archived=False)
        if sort_by == "popular":
            qs = qs.order_by("-click_count", "-created_at")
        else:
            qs = qs.order_by("-created_at")
        links = [_serialize_link(link, request, owner_token, supabase_uid) for link in qs[:50]]
        return JsonResponse({"links": links})

    # POST: Create new short link
    client_ip = get_client_ip(request)
    allowed, remaining, reset_secs = check_rate_limit(client_ip)
    if not allowed:
        resp = JsonResponse(
            {"error": f"Rate limit exceeded. Try again in {reset_secs}s."},
            status=429,
        )
        resp["Retry-After"] = str(reset_secs)
        return resp

    data = _parse_json(request)
    long_url = data.get("long_url", "")
    alias = data.get("alias", "")
    domain = data.get("domain", getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com"))

    expires_at = None
    raw_exp = data.get("expires_at")
    if raw_exp:
        parsed_dt = parse_datetime(str(raw_exp))
        if parsed_dt is None:
            return JsonResponse({"error": "Invalid expiration date format."}, status=400)
        if timezone.is_naive(parsed_dt):
            parsed_dt = timezone.make_aware(parsed_dt, timezone.get_current_timezone())
        if parsed_dt <= timezone.now():
            return JsonResponse({"error": "Expiration date must be in the future."}, status=400)
        expires_at = parsed_dt

    max_clicks = data.get("max_clicks")
    if max_clicks in ("", None):
        max_clicks = None
    else:
        try:
            max_clicks = int(max_clicks)
            if max_clicks < 1:
                return JsonResponse({"error": "Click cap must be at least 1."}, status=400)
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid click cap value."}, status=400)

    if not owner_token:
        import secrets
        owner_token = secrets.token_hex(16)

    try:
        link = create_short_link(
            long_url=long_url,
            alias=alias,
            domain=domain,
            expires_at=expires_at,
            max_clicks=max_clicks,
            owner_token=owner_token,
            supabase_user_id=supabase_uid,
            request_host=request.get_host(),
        )
    except ValidationError as exc:
        msg = exc.message if hasattr(exc, "message") else "; ".join(exc.messages)
        status_code = 409 if "already taken" in msg.lower() else 400
        return JsonResponse({"error": msg}, status=status_code)

    payload = _serialize_link(link, request, owner_token, supabase_uid)
    payload["owner_token"] = owner_token
    payload["rate_limit_remaining"] = remaining
    resp = JsonResponse(payload, status=201)
    resp.set_cookie("pluck_owner", owner_token, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


@require_http_methods(["PATCH", "DELETE"])
def api_link_detail(request, short_code: str):
    link = get_object_or_404(ShortLink, short_code=short_code)
    owner_token = _get_owner_token(request)
    supabase_uid = _get_supabase_user_id(request)

    if not _is_link_owner(link, owner_token, supabase_uid):
        return JsonResponse({"error": "You do not have permission to modify this link."}, status=403)

    if request.method == "DELETE":
        link.delete()
        invalidate_link_cache(short_code)
        return JsonResponse({"deleted": True, "short_code": short_code})

    # PATCH: edit destination URL, expiry, click cap, archive status
    data = _parse_json(request)
    if "long_url" in data:
        try:
            link.long_url = validate_destination_url(data["long_url"], request_host=request.get_host())
        except ValidationError as exc:
            return JsonResponse({"error": exc.message}, status=400)

    if "expires_at" in data:
        raw_exp = data["expires_at"]
        if not raw_exp:
            link.expires_at = None
        else:
            parsed_dt = parse_datetime(str(raw_exp))
            if parsed_dt is None:
                return JsonResponse({"error": "Invalid expiration date."}, status=400)
            if timezone.is_naive(parsed_dt):
                parsed_dt = timezone.make_aware(parsed_dt, timezone.get_current_timezone())
            link.expires_at = parsed_dt

    if "max_clicks" in data:
        raw_cap = data["max_clicks"]
        if raw_cap in ("", None):
            link.max_clicks = None
        else:
            try:
                cap = int(raw_cap)
                if cap < 1:
                    return JsonResponse({"error": "Click cap must be at least 1."}, status=400)
                link.max_clicks = cap
            except (TypeError, ValueError):
                return JsonResponse({"error": "Invalid click cap."}, status=400)

    if "is_archived" in data:
        link.is_archived = bool(data["is_archived"])

    link.save()
    invalidate_link_cache(short_code)
    return JsonResponse(_serialize_link(link, request, owner_token, supabase_uid))


@require_GET
def api_link_analytics(request, short_code: str):
    link = get_object_or_404(ShortLink, short_code=short_code)
    today = timezone.now().date()
    start_date = today - timedelta(days=6)

    daily_qs = (
        ClickEvent.objects.filter(link=link, clicked_at__date__gte=start_date)
        .annotate(day=TruncDate("clicked_at"))
        .values("day")
        .annotate(count=Count("id"))
    )
    daily_map = {row["day"]: row["count"] for row in daily_qs}
    sparkline = []
    for offset in range(7):
        d = start_date + timedelta(days=offset)
        sparkline.append({"date": d.strftime("%d %b"), "clicks": daily_map.get(d, 0)})

    referrers = list(
        ClickEvent.objects.filter(link=link)
        .values("referrer")
        .annotate(count=Count("id"))
        .order_by("-count")[:5]
    )
    devices = list(
        ClickEvent.objects.filter(link=link)
        .values("device_type")
        .annotate(count=Count("id"))
        .order_by("-count")[:5]
    )
    countries = list(
        ClickEvent.objects.filter(link=link)
        .values("country")
        .annotate(count=Count("id"))
        .order_by("-count")[:5]
    )

    return JsonResponse(
        {
            "short_code": link.short_code,
            "total_clicks": link.click_count,
            "last_clicked_at": link.last_clicked_at.isoformat() if link.last_clicked_at else None,
            "sparkline": sparkline,
            "referrers": referrers,
            "devices": devices,
            "countries": countries,
        }
    )


@require_POST
def api_unfurl_preview(request):
    data = _parse_json(request)
    url = data.get("url", "")
    try:
        preview = unfurl_url(url, request_host=request.get_host())
        return JsonResponse(preview)
    except ValidationError as exc:
        return JsonResponse({"safe": False, "error": exc.message}, status=400)


@require_POST
def api_report_abuse(request):
    data = _parse_json(request)
    short_code = (data.get("short_code") or "").strip()
    reason = (data.get("reason") or "other").strip()
    details = (data.get("details") or "").strip()[:1000]

    if not short_code:
        return JsonResponse({"error": "Short code is required."}, status=400)

    link = get_object_or_404(ShortLink, short_code=short_code)
    valid_reasons = {c[0] for c in AbuseReport.REASON_CHOICES}
    if reason not in valid_reasons:
        reason = "other"

    AbuseReport.objects.create(
        link=link,
        reason=reason,
        details=details,
        reporter_ip=get_client_ip(request),
    )

    # Auto-quarantine if 3+ abuse reports are submitted
    if link.reports.count() >= 3 and not link.is_flagged:
        link.is_flagged = True
        link.save(update_fields=["is_flagged"])
        invalidate_link_cache(link.short_code)

    return JsonResponse({"reported": True, "message": "Thank you. Report submitted for review."})


@require_GET
def redirect_short_url(request, short_code: str):
    skip_cache = request.GET.get("nocache") == "1"
    long_url, cache_status = resolve_and_record_click(short_code, request, skip_cache=skip_cache)
    if not long_url:
        return render(
            request,
            "shortener/unavailable.html",
            {"short_code": short_code},
            status=404,
        )
    resp = HttpResponseRedirect(long_url)
    resp["X-Cache"] = cache_status
    return resp
