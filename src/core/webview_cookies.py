"""Read session cookies out of a pywebview login window.

Shared by the Pixiv login window and the NetEase official-web login window.
``window.get_cookies()`` does not return plain dicts: every item is an
``http.cookies.SimpleCookie`` (a dict subclass whose values are ``Morsel``
objects), and older backends hand over ``{name, value, domain}`` dicts or
objects with attributes.  Reading ``item.get("name")`` gets ``None`` for a
``SimpleCookie`` and silently drops every cookie.

Both readers take the shape into account, filter by a name whitelist (the
cookie store also holds unrelated tracking cookies), drop cookies that clearly
belong to another domain, and put the session cookie first so a truncated
header loses anything else.
"""
from __future__ import annotations

from typing import Any

__all__ = ["cookie_triples", "cookie_string_from_webview"]


def cookie_triples(item: Any) -> list[tuple[str, str, str]]:
    """Split one pywebview ``cookie`` into ``(name, value, domain)``.

    Three shapes are accepted: ``SimpleCookie`` (current), a plain
    ``{name, value, domain}`` dict (older backends) and an object exposing
    ``.name`` / ``.value`` / ``.domain``.
    """
    found: list[tuple[str, str, str]] = []
    items: Any = getattr(item, "items", None)
    if callable(items):
        try:
            pairs: list[tuple[Any, Any]] = list(items())
        except Exception:  # noqa: BLE001 - wrong shape, try the next one
            pairs = []
        # SimpleCookie: key is the cookie name, the value is a Morsel.
        if pairs and all(hasattr(value, "key") for _, value in pairs):
            for key, morsel in pairs:
                name = str(getattr(morsel, "key", "") or key or "").strip()
                value = str(getattr(morsel, "value", "") or "")
                domain = ""
                try:
                    domain = str(morsel["domain"] or "")
                except Exception:  # noqa: BLE001 - no domain field, treat as none
                    domain = ""
                found.append((name, value, domain))
            return found
        # Plain dict: {name, value, domain}
        if isinstance(item, dict) and "name" in item:
            found.append((
                str(item.get("name") or "").strip(),
                str(item.get("value") or ""),
                str(item.get("domain") or ""),
            ))
            return found
    # Object with attributes
    if hasattr(item, "name"):
        found.append((
            str(getattr(item, "name", "") or "").strip(),
            str(getattr(item, "value", "") or ""),
            str(getattr(item, "domain", "") or ""),
        ))
    return found


def cookie_string_from_webview(cookies: Any, wanted: tuple[str, ...],
                               domain_part: str, primary: str) -> str:
    """Build a cookie header from what ``webview.get_cookies()`` returns.

    ``wanted`` is the name whitelist, ``domain_part`` is a substring the
    cookie's domain has to contain (when a domain is reported at all) and
    ``primary`` is the cookie that matters most if anything truncates.
    """
    pairs: dict[str, str] = {}
    for item in cookies or []:
        for name, value, domain in cookie_triples(item):
            name = str(name or "").strip()
            if not name or name in pairs:
                continue
            if domain and domain_part not in str(domain):
                continue
            if name not in wanted:
                continue
            pairs[name] = f"{name}={value}"
    ordered = sorted(pairs.values(), key=lambda pair: 0 if pair.startswith(f"{primary}=") else 1)
    return "; ".join(ordered)
