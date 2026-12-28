"""Jinja2 template filters for durations, dates, timestamps, and snippets."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone


def format_duration(duration_ms: int | None) -> str:
    """Format milliseconds into 'Xh Ym' (or 'Ym' when under 1 hour)."""
    if not duration_ms or duration_ms <= 0:
        return "0m"
    total_minutes = round(duration_ms / 60_000)
    if total_minutes <= 0:
        return "<1m"
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def format_release_date(raw_date: str | None) -> str:
    """Format Spotify release_date with a clear relative timeframe (e.g. '24 Dec 2026 · 3 days ago')."""
    if not raw_date:
        return "Unknown date"
    raw_date = raw_date.strip()
    try:
        parsed = date.fromisoformat(raw_date)
    except ValueError:
        return raw_date

    today = date.today()
    delta = (today - parsed).days
    formatted = parsed.strftime("%d %b %Y")

    if delta <= 0:
        timeframe = "Today"
    elif delta == 1:
        timeframe = "Yesterday"
    elif delta < 7:
        timeframe = f"{delta} days ago"
    elif delta < 30:
        weeks = delta // 7
        timeframe = f"{weeks} week{'s' if weeks != 1 else ''} ago"
    elif delta < 365:
        months = max(1, delta // 30)
        timeframe = f"{months} month{'s' if months != 1 else ''} ago"
    else:
        years = max(1, delta // 365)
        timeframe = f"{years} year{'s' if years != 1 else ''} ago"

    return f"{formatted} ({timeframe})"


def format_timestamp(iso_str: str | None) -> str:
    """Format an ISO-8601 UTC timestamp for display in the status bar."""
    if not iso_str:
        return "Never"
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%d %b %Y, %H:%M UTC")
    except ValueError:
        return iso_str


def first_line(text: str | None) -> str:
    """Return just the first non-empty line of text with normalized spaces."""
    if not text:
        return ""
    for line in text.splitlines():
        cleaned = re.sub(r"\s+", " ", line).strip()
        if cleaned:
            return cleaned
    return ""


def truncate_snippet(text: str | None, max_chars: int = 190) -> str:
    """Collapse whitespace and truncate cleanly on a word boundary."""
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    cutoff = cleaned[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cutoff}…"


_FALLBACK_GRADIENTS = (
    "from-emerald-700 to-teal-900",
    "from-sky-700 to-indigo-900",
    "from-violet-700 to-purple-900",
    "from-amber-700 to-orange-900",
    "from-rose-700 to-pink-900",
    "from-cyan-700 to-blue-900",
    "from-fuchsia-700 to-purple-900",
    "from-lime-700 to-emerald-900",
)


def artwork_gradient(name: str | None) -> str:
    """Pick a deterministic Tailwind gradient class for a show's fallback artwork."""
    text = (name or "").strip().lower()
    idx = sum(ord(ch) for ch in text) % len(_FALLBACK_GRADIENTS)
    return _FALLBACK_GRADIENTS[idx]


def show_initials(name: str | None) -> str:
    """Extract 1–2 uppercase initials for fallback artwork badges."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", (name or "").strip()) if w]
    if not words:
        return "PT"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()

