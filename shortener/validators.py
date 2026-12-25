import ipaddress
import re
import socket
from urllib.parse import urlparse
from django.conf import settings
from django.core.exceptions import ValidationError

RESERVED_WORDS = {
    "admin",
    "api",
    "static",
    "media",
    "health",
    "popular",
    "dashboard",
    "report",
    "expired",
    "missing",
    "login",
    "logout",
    "register",
    "docs",
    "robots",
    "favicon",
    "pluck",
    "links",
    "short",
    "analytics",
    "terms",
    "privacy",
}

ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def validate_alias(alias: str) -> str:
    alias = alias.strip()
    min_len = getattr(settings, "MIN_ALIAS_LENGTH", 5)
    if len(alias) < min_len:
        raise ValidationError(f"Alias must be at least {min_len} characters.")
    if len(alias) > 48:
        raise ValidationError("Alias cannot exceed 48 characters.")
    if not ALIAS_RE.match(alias):
        raise ValidationError("Alias may only contain letters, numbers, hyphens, and underscores.")
    if alias.lower() in RESERVED_WORDS:
        raise ValidationError(f"'{alias}' is a reserved word and cannot be used.")
    return alias


def _is_disallowed_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_destination_url(url: str, request_host: str | None = None) -> str:
    url = (url or "").strip()
    if not url:
        raise ValidationError("Please enter a destination URL.")
    if len(url) > 2048:
        raise ValidationError("URL is too long (maximum 2048 characters).")

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValidationError("URL must start with http:// or https://.")
    if not parsed.netloc or not parsed.hostname:
        raise ValidationError("Enter a valid URL with a domain name.")

    hostname = parsed.hostname.lower().strip(".")
    if "." not in hostname and hostname != "localhost":
        raise ValidationError("Enter a valid public domain name.")

    # Block self-referential loops back to PluckURL
    blocked_hosts = {
        getattr(settings, "PRIMARY_DOMAIN", "pluckurl.com").lower(),
        "www.pluckurl.com",
    }
    site_host = urlparse(getattr(settings, "SITE_URL", "")).hostname
    if site_host:
        blocked_hosts.add(site_host.lower())
    if request_host:
        blocked_hosts.add(request_host.split(":")[0].lower())

    if hostname in blocked_hosts:
        raise ValidationError("Links cannot redirect back to PluckURL itself.")

    if not getattr(settings, "ALLOW_PRIVATE_IPS", False):
        if hostname in ("localhost", "ip6-localhost", "internal", "metadata.google.internal"):
            raise ValidationError("Internal or local addresses are not allowed.")

        # Direct IP literal check
        try:
            ipaddress.ip_address(hostname)
            if _is_disallowed_ip(hostname):
                raise ValidationError("Private or internal IP addresses are not allowed.")
        except ValueError:
            # Hostname: resolve DNS if possible, fail open only on transient DNS error
            # unless it's clearly a .local/.internal TLD
            if hostname.endswith((".local", ".internal", ".localhost")):
                raise ValidationError("Internal network hostnames are not allowed.")
            try:
                infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
                for info in infos:
                    resolved_ip = info[4][0]
                    if _is_disallowed_ip(resolved_ip):
                        raise ValidationError("Destination resolves to a private or internal IP address.")
            except socket.gaierror:
                pass

    return url
