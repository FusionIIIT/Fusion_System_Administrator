"""Mask secrets before a log line is stored, and group paths into patterns.

Applied by the apps' JSON formatter and again by the collector, so lines from
apps that do not mask (gunicorn, an older deploy) are masked too.
"""
import re
from urllib.parse import parse_qsl, urlsplit

MASK = "***"

_SECRET_NAME = re.compile(r"pass|pwd|token|otp|secret|key|auth|session|csrf|code", re.I)

# "Authorization: Bearer xyz" / "Cookie: a=b; c=d" -> header value masked to end of line.
_HEADER = re.compile(r"(?i)\b(authorization|proxy-authorization|cookie|set-cookie)(\s*[:=]\s*)[^\r\n]*")
# name=value / name: value / "name": "value" pairs whose name looks secret.
_PAIR = re.compile(
    r"""(?ix)
    (["']?\b[\w-]*(?:pass|pwd|token|otp|secret|api[_-]?key|session|csrf|auth)[\w-]*["']?)
    (\s*[:=]\s*)
    ("[^"]*"|'[^']*'|[^\s&,;}'"]+)
    """
)
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+")
# "Bearer <x>" / "Basic <x>", and DRF's "Token <40 hex>" (only long values, so prose survives).
_BEARER = re.compile(r"(?i)\b(bearer|basic|token)\s+(?=[\w\-.~+/]{16,})[\w\-.~+/]+=*")

PROBE_MARKERS = (
    "wp-", "wordpress", ".env", ".git", ".svn", ".hg", "phpmyadmin", "pma", "cgi-bin", ".php",
    ".asp", ".aspx", ".jsp", "/boaform", "/hnap1", "/actuator", "/solr", "/vendor/",
    "/owa/", "/autodiscover", ".ds_store", "/server-status", "/config.json", "/.aws",
)
_NORMAL_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}

_SEGMENT_ID = re.compile(
    r"""(?x)^(
        \d+                                           # 42
      | [0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}   # uuid
      | [0-9a-f]{24,}                                 # hex ids / hashes
      | \d{2}[a-z]{2,6}\d{2,4}[a-z0-9]*               # roll numbers: 23BCS265, 25PNMO02
      | [a-z]*\d+[a-z0-9]*\d[a-z0-9]*                 # anything with 2+ digits mixed in
    )$""",
    re.I,
)


def mask_text(text):
    """Return ``text`` with header values, secret pairs, bearer tokens and JWTs masked."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    text = _HEADER.sub(lambda m: m.group(1) + m.group(2) + MASK, text)
    text = _JWT.sub(MASK, text)
    text = _BEARER.sub(lambda m: m.group(1) + " " + MASK, text)
    text = _PAIR.sub(lambda m: m.group(1) + m.group(2) + MASK, text)
    return text


def mask_url(url):
    """Mask the values of query parameters whose names look secret; keep order and the rest."""
    if not url or "?" not in url:
        return url or ""
    base, _, query = url.partition("?")
    parts = []
    for piece in query.split("&"):
        name, eq, _value = piece.partition("=")
        if eq and _SECRET_NAME.search(name):
            parts.append(name + "=" + MASK)
        else:
            parts.append(piece)
    return base + "?" + "&".join(parts)


def path_pattern(path):
    """Group a path: drop the query, replace id-like segments with ``:id``."""
    path = (path or "").split("?", 1)[0] or "/"
    segments = path.split("/")
    return "/".join(":id" if seg and _SEGMENT_ID.match(seg) else seg for seg in segments)


def is_probe(method, path):
    """True for scanner traffic: known attack paths or unusual methods."""
    if (method or "").upper() not in _NORMAL_METHODS:
        return True
    low = (path or "").lower()
    return any(marker in low for marker in PROBE_MARKERS)
