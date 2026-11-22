"""Reading a fetched news article: its publication date and its plain text.

Crustdata search results carry no publication date (checked against the docs and
live responses, 22 Nov 2026). The fetched article page does: news sites publish it
in machine-readable form. We read it from the page itself, in this order:

    1. JSON-LD            "datePublished": "2025-04-11T19:33:55+05:30"
    2. Open Graph meta    <meta property="article:published_time" content="...">
    3. itemprop / name    <meta itemprop="datePublished" ...>, <meta name="publish-date" ...>

The date is never guessed: if none is found, the evidence says
"publication date not given by source".
"""
import html as html_lib
import re
from datetime import datetime

_DATE_PATTERNS = [
    ("JSON-LD datePublished", r'"datePublished"\s*:\s*"([^"]+)"'),
    ("meta article:published_time", r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)'),
    ("meta article:published_time", r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']article:published_time'),
    ("meta itemprop datePublished", r'<meta[^>]+itemprop=["\']datePublished["\'][^>]+content=["\']([^"\']+)'),
    ("meta publish-date", r'<meta[^>]+name=["\'](?:publish-date|pubdate|date)["\'][^>]+content=["\']([^"\']+)'),
]


def published_date(page_html):
    """Return (YYYY-MM-DD, how_found) or (None, None)."""
    if not page_html:
        return None, None
    for how, pattern in _DATE_PATTERNS:
        m = re.search(pattern, page_html, re.I)
        if not m:
            continue
        raw = m.group(1).strip()
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat(), how
        except ValueError:
            if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
                return raw[:10], how
    return None, None


def html_to_text(page_html):
    """Visible text of a page: scripts, styles and tags removed, entities decoded, whitespace collapsed."""
    if not page_html:
        return ""
    text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", page_html)
    text = re.sub(r"(?s)<!--.*?-->", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()
