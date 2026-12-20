"""HTTP helpers for discover.py: fetching, text cleanup and dates."""
import html
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

SUMMARY_CHARS = 220
COMMENTS_PER_ITEM = 4
COMMENT_CHARS = 300
ATOM = "{http://www.w3.org/2005/Atom}"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) local-llm-eval/1.0"}


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25).read()


def clean(text, limit=SUMMARY_CHARS):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text.startswith("submitted by"):  # reddit boilerplate, no content
        return ""
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def parse_date(value):
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            when = parsedate_to_datetime(value.strip())
        except (TypeError, ValueError):
            return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
