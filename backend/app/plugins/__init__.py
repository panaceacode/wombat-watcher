"""Four pluggable extension registries: strategies, providers, sources, notifiers."""

from __future__ import annotations

import ipaddress
import urllib.parse


def validate_http_url(url: str, *, allow_private: bool = False) -> str:
    """Validate URL uses http/https and optionally block loopback/private/link-local hosts."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL cannot be empty")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'; only http/https are allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL must include a hostname")
    if not allow_private:
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local") or host == "metadata.google.internal":
            raise ValueError(f"Disallowed local/internal host: {host}")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            check_ips = [ip]
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                check_ips.append(ip.ipv4_mapped)
            for candidate in check_ips:
                if (
                    candidate.is_private
                    or candidate.is_loopback
                    or candidate.is_link_local
                    or candidate.is_multicast
                    or candidate.is_reserved
                    or candidate.is_unspecified
                ):
                    raise ValueError(f"Disallowed private/loopback/link-local IP: {host}")
    return cleaned
