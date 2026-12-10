"""RSS feed fetching and article text extraction."""

from __future__ import annotations

import calendar
import gzip
import html as _html_mod
import http.client
import json
import logging
import random
import re
import signal
import time
import http.cookiejar
import urllib.request

# Some servers (e.g. Business of Fashion) send >100 response headers,
# exceeding Python's default _MAXHEADERS=100 and crashing http.client.
http.client._MAXHEADERS = 200
from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import urljoin, urlparse

import feedparser
import trafilatura
from PIL import Image, ImageOps

from paper_boy.cache import ContentCache
from paper_boy.config import Config, FeedConfig
from paper_boy.filters import (
    check_quality,
    detect_paywall,
    strip_bbc_related,
    strip_figcaption_paragraph_dupe,
    strip_junk,
    strip_lede_dupe,
    strip_sciencedaily_metadata,
    strip_section_junk,
    strip_trailing_junk,
)
from paper_boy.url_validation import is_safe_url

logger = logging.getLogger(__name__)

# --- Performance safeguards ---

# Abort a feed after this many consecutive extraction failures
_MAX_CONSECUTIVE_FAILURES = 3

# Per-feed-domain overrides for consecutive failure threshold.
# HN links to random external domains — failures are expected and don't
# indicate a broken feed, so we tolerate more before aborting.
_CONSECUTIVE_FAILURE_OVERRIDES: dict[str, int] = {
    "hnrss.org": 10,
}

# Domains where early strategies always fail — skip directly to the strategy
# that works. Avoids wasting time on doomed attempts.
# Values: 2 = start at S1.5 (skip S1), 3 = start at S2 (skip S1 + S1.5)
_DOMAIN_STRATEGY_HINTS: dict[str, int] = {
    # Nature: S1 always fails (idp redirect loop), S1.5 browser UA works
    "nature.com": 2,  # Start at S1.5
}

# Domain-specific content xpaths for image recovery (more precise than generic //article//img)
_DOMAIN_IMAGE_XPATHS: dict[str, list[str]] = {
    "apnews.com": [
        '//div[contains(@class,"RichTextStoryBody")]//img',
        '//bsp-figure//img',
    ],
    # ABC News wire stories: the lead photo sits in FeaturedMedia; the generic
    # //main//img fallback would pick up sidebar promo thumbnails instead.
    "abcnews.com": [
        '//div[contains(@class,"FeaturedMedia")]//img',
    ],
}

# Domain-level extraction failure tracking.
# After _DOMAIN_FAILURE_THRESHOLD failures on strategy 1 (trafilatura),
# skip strategies 1.5–4 for all subsequent articles from that domain.
_DOMAIN_FAILURE_THRESHOLD = 2
_domain_failures: dict[str, int] = {}


def _reset_domain_failures() -> None:
    """Clear domain failure tracking. Called at the start of each build."""
    _domain_failures.clear()


def _record_domain_failure(url: str) -> None:
    """Record a strategy-1 extraction failure for a domain."""
    domain = urlparse(url).netloc
    if domain:
        _domain_failures[domain] = _domain_failures.get(domain, 0) + 1


def _domain_is_blocked(url: str) -> bool:
    """Check if a domain has exceeded the failure threshold."""
    domain = urlparse(url).netloc
    return _domain_failures.get(domain, 0) >= _DOMAIN_FAILURE_THRESHOLD


# --- Reading time ---

# Average adult reading speed for non-fiction (widely cited in UX research)
WORDS_PER_MINUTE = 238


def _article_read_minutes(article: "Article") -> float:
    """Estimate reading time in minutes for a single article."""
    wc = article.word_count if article.word_count > 0 else _count_words(article.html_content)
    return wc / WORDS_PER_MINUTE


# --- Stale entry filtering ---

# Skip RSS entries older than this many days (saves extraction time on
# feeds like DW Business (70% >7d), Eater (89% 3-7d), Morning Brew (45%))
_MAX_ENTRY_AGE_DAYS = 7


def _is_stale_entry(entry, max_age_days: float = _MAX_ENTRY_AGE_DAYS) -> bool:
    """Return True if a feed entry is older than max_age_days.

    Uses feedparser's pre-parsed UTC time tuples. Entries with no date
    are assumed fresh (not skipped).
    """
    date_tuple = entry.get("published_parsed") or entry.get("updated_parsed")
    if not date_tuple:
        return False
    try:
        entry_ts = calendar.timegm(date_tuple[:9])
        age_days = (time.time() - entry_ts) / 86400
        return age_days > max_age_days
    except (TypeError, OverflowError, ValueError):
        return False


def _freshness_window_days(feed_cfg: FeedConfig) -> float:
    """Compute per-feed freshness window based on publishing frequency.

    | Tier       | Condition              | Window    |
    |------------|------------------------|-----------|
    | Prolific   | articles_per_day >= 3  | 1.5 days  |
    | Moderate   | articles_per_day >= 0.5| 2 days    |
    | Scarce     | articles_per_day < 0.5 | 2–7 days  |
    | Unknown    | articles_per_day == 0  | 7 days    |

    Scarce tier scales with article length: longer articles persist longer.
    """
    apd = feed_cfg.articles_per_day
    if apd <= 0:
        # No stats — preserve current 7-day default
        return float(_MAX_ENTRY_AGE_DAYS)
    if apd >= 3:
        return 1.5
    if apd >= 0.5:
        return 2.0
    # Scarce: scale window with article length (longer = more persistent)
    read_min = feed_cfg.estimated_read_min
    bonus_days = min(read_min / 5.0, 1.0) * 5.0
    return 2.0 + bonus_days


def _entry_age_hours(entry) -> float | None:
    """Return the age of a feed entry in hours, or None if no date."""
    date_tuple = entry.get("published_parsed") or entry.get("updated_parsed")
    if not date_tuple:
        return None
    try:
        entry_ts = calendar.timegm(date_tuple[:9])
        return (time.time() - entry_ts) / 3600
    except (TypeError, OverflowError, ValueError):
        return None


# --- Feed observation tracking ---
# Collects per-feed stats during fetch_feeds() for the feed_stats system.
# Same module-level pattern as _domain_failures.

@dataclass
class _FeedEntryInfo:
    """Raw entry counts from RSS parsing (pre-extraction)."""
    total_entries: int = 0
    fresh_24h: int = 0
    fresh_48h: int = 0
    attempted: int = 0

_feed_entry_info: dict[str, _FeedEntryInfo] = {}


def _reset_feed_entry_info() -> None:
    _feed_entry_info.clear()


@dataclass
class FeedObservation:
    """Observed stats for a single feed from one build.

    Collected after extraction, before budget trimming.
    """
    feed_url: str
    feed_name: str
    total_entries: int        # entries in RSS (capped at _FETCH_CAP_PER_FEED)
    fresh_24h: int            # entries < 24h old
    fresh_48h: int            # entries < 48h old
    attempted: int            # entries that entered extraction loop
    extracted: int            # articles that passed all filters
    avg_word_count: float     # mean word count of extracted articles
    median_word_count: float  # median word count
    avg_images: float         # mean images per extracted article

_feed_observations: list[FeedObservation] = []


def _reset_feed_observations() -> None:
    _feed_observations.clear()


def get_feed_observations() -> list[FeedObservation]:
    """Return feed observations collected during the last fetch_feeds() call."""
    return list(_feed_observations)


def _compute_observation(feed_url: str, feed_name: str,
                         section: Section) -> FeedObservation:
    """Compute a FeedObservation from a Section and its entry info."""
    info = _feed_entry_info.get(feed_url)
    if info is None:
        # Domain-specific handlers (Bloomberg, Reuters, etc.) don't store
        # entry info — estimate from extracted articles since their APIs
        # typically return only fresh, extractable content.
        n = len(section.articles)
        info = _FeedEntryInfo(total_entries=n, fresh_24h=n, fresh_48h=n, attempted=n)
    articles = section.articles
    word_counts = [
        a.word_count if a.word_count > 0 else _count_words(a.html_content)
        for a in articles
        if a.html_content
    ]
    image_counts = [len(a.images) for a in articles]

    avg_wc = sum(word_counts) / len(word_counts) if word_counts else 0.0
    median_wc = 0.0
    if word_counts:
        sorted_wc = sorted(word_counts)
        mid = len(sorted_wc) // 2
        if len(sorted_wc) % 2 == 0:
            median_wc = (sorted_wc[mid - 1] + sorted_wc[mid]) / 2
        else:
            median_wc = float(sorted_wc[mid])

    avg_img = sum(image_counts) / len(image_counts) if image_counts else 0.0

    return FeedObservation(
        feed_url=feed_url,
        feed_name=feed_name,
        total_entries=info.total_entries,
        fresh_24h=info.fresh_24h,
        fresh_48h=info.fresh_48h,
        attempted=info.attempted,
        extracted=len(articles),
        avg_word_count=round(avg_wc, 1),
        median_word_count=round(median_wc, 1),
        avg_images=round(avg_img, 1),
    )


# Auth/login URL patterns — detected after redirect to abort early
_AUTH_URL_PATTERNS = ("/login", "/authorize", "/signin", "/auth/")

# --- Image filtering ---

# Full domains checked with substring match
_AD_DOMAINS_FULL = frozenset(
    {
        "doubleclick.net",
        "googlesyndication.com",
        "facebook.com",
    }
)
# Subdomain prefixes — only match when they START the netloc (e.g. "pixel.example.com")
# NOT as substrings (avoids "petapixel.com" matching "pixel.")
_AD_SUBDOMAIN_PREFIXES = (
    "pixel.",
    "analytics.",
    "tracking.",
    "ads.",
    "ad.",
    "beacon.",
)

# Delimiter-bounded skip patterns so real editorial filenames like
# road-trip.jpg, silicon-valley.jpg, avatar-movie.jpg, jenson-button.jpg
# are NOT falsely skipped.
_SKIP_PATTERNS = re.compile(
    r"(?:^|[/._-])(?:"
    r"logo|icon|sprite|banner|tracking|badge|widget|social"
    r"|ad[-_](?:banner|unit|slot|img|image|box|tag|creative|placeholder|pixel|top|side|left|right|bottom|footer|header|\d+)"
    r"|(?:share|like|play|subscribe|follow|cta|nav|close|menu|search)[-_]?button"
    r"|(?:user|author|profile|default|member)[-_]?avatar"
    r")(?=$|[/._-])"
    r"|/(?:avatar|button)\d*\.[a-z0-9]+$",
    re.IGNORECASE,
)

# Generic alt text that shouldn't become captions
_GENERIC_ALT = frozenset(
    {"image", "photo", "img", "picture", "thumbnail", "thumb", ""}
)

# Known UI icon / author avatar labels — images with these labels are dropped
_UI_ICON_CAPTION_RE = re.compile(
    r"^(?:Comments?|Share|Save|Print|Email|Bookmark|Close|Menu|Search)$"
    r"|(?:'s|\u2019s)\s+avatar$",
    re.IGNORECASE,
)

# Junk alt/caption strings that should be cleared to "" (keeping the photo)
_JUNK_CAPTION_TEXT_RE = re.compile(
    r"^Image\s+may\s+contain\b"
    r"|^https?://\S+$"
    r"|^Shutterstock\s+ID\b"
    r"|^[\w\s._-]+\.(?:jpe?g|png|gif|webp|bmp|tiff?)$",
    re.IGNORECASE,
)


def _should_drop_image_by_label(caption: str, alt: str) -> bool:
    """Return True ONLY for known UI icon labels or author avatars."""
    for candidate in (caption, alt):
        text = (candidate or "").strip()
        if text and _UI_ICON_CAPTION_RE.search(text):
            return True
    return False


def _is_junk_figcaption(caption: str, alt: str) -> bool:
    """Detect junk figcaptions (UI labels, case-sensitive ALL-CAPS bylines,
    single short words, CMS auto-alt, URLs, filenames, Shutterstock IDs).

    Case-sensitive on ALL-CAPS so normal mixed-case captions like
    'A forest in Oregon' are preserved.
    """
    text = (caption or alt).strip()
    if not text:
        return False
    # Case-insensitive UI labels / avatars
    if _UI_ICON_CAPTION_RE.search(text):
        return True
    # Case-sensitive ALL-CAPS short strings (bylines, section stamps)
    if text.isupper() and 2 <= len(text) <= 30 and any(c.isalpha() for c in text):
        return True
    # Single word under 15 chars (country labels, navigation)
    if len(text.split()) == 1 and len(text) < 15 and not text[0].isdigit():
        return True
    # CMS auto-alt, URLs, Shutterstock IDs, filenames (including with spaces)
    if _JUNK_CAPTION_TEXT_RE.match(text):
        return True
    return False

# Regex to find <img> tags in HTML
_IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>", re.IGNORECASE)

# Regex to find TEI XML <graphic> tags output by trafilatura
# Matches both self-closing <graphic .../> and open <graphic ...> (no closing tag)
_GRAPHIC_TAG_RE = re.compile(r"<graphic\b([^>]*?)/?>", re.IGNORECASE)

# Regex to extract attributes from an <img> tag (preserves apostrophes inside double quotes)
_ATTR_RE = re.compile(r'([\w-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def _parse_tag_attrs(tag: str) -> dict[str, str]:
    """Parse HTML tag attributes, preserving apostrophes in double-quoted values."""
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(tag):
        val = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[m.group(1).lower()] = val
    return attrs


# Placeholder prefix used in HTML — replaced with real filenames in epub.py
IMG_PLACEHOLDER_PREFIX = "__paperboy_img_"

# Honest Paper Boy User-Agent for legitimate JSON APIs and standard fetches
_PAPERBOY_USER_AGENT = (
    "Mozilla/5.0 (compatible; PaperBoyNews/1.0; +https://www.paper-boy-news.com)"
)

# --- Extraction fallback pipeline ---

# Minimum word count to consider an extraction successful (not truncated/paywalled)
MIN_ARTICLE_WORDS = 150

# Bot UA that publishers whitelist for SEO content discovery (same approach as Calibre)
_BOT_USER_AGENT = "Mozilla/5.0 (Java) outbrain"

# Browser-like UA for bypassing interstitials (e.g. Nature)
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Googlebot UA for sites that only whitelist Google's crawler (e.g. Smithsonian)
_GOOGLEBOT_USER_AGENT = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)

# Domains that require Googlebot UA (all other UAs get 403)
_GOOGLEBOT_DOMAINS = {"smithsonianmag.com"}

# Bloomberg mobile API (unauthenticated CDN, returns full article JSON/HTML)
# Technique from Calibre's bloomberg.recipe by unkn0wn
_BLOOMBERG_CDN = "https://cdn-mobapi.bloomberg.com"
_BLOOMBERG_BW_STORIES = f"{_BLOOMBERG_CDN}/wssmobile/v1/bw/news/stories/"
_BLOOMBERG_NAV = f"{_BLOOMBERG_CDN}/wssmobile/v1/navigation/bloomberg_app/search-v2"
_BLOOMBERG_BW_LIST = f"{_BLOOMBERG_CDN}/wssmobile/v1/bw/news/list?limit=1"
# Since ~Sept 2026 the story endpoints return 403 unless the request carries
# the Android app's UA (section listings still work with any UA).
# UA from Calibre's bloomberg.recipe by unkn0wn (2026-09-13 update).
_BLOOMBERG_API_UA = "BloombergHorseshoe|Android|16|6.66.0"

# Reuters mobile app API (returns structured JSON with full article content)
# Technique from Calibre's reuters.recipe by unkn0wn
_REUTERS_BASE = "https://www.reuters.com"
_REUTERS_API_UA = (
    "ReutersNews/7.11.0.1742843009 Mozilla/5.0 (Linux; Android 14) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36"
)
_REUTERS_GEO_COOKIE = 'reuters-geo={"country":"-"; "region":"-"}='

# Archive.today mirror TLDs for soft-paywalled content
# Technique from Calibre's project_syndicate.recipe by Kovid Goyal
_ARCHIVE_TLDS = ("fo", "is", "li", "md", "ph", "vn")

# Archive.today TLS compatibility flag.  Historically LibreSSL could not
# complete TLS handshakes with archive.today mirrors, but as of 2026 the
# handshakes succeed on LibreSSL 2.8.3 (macOS).  Flag kept for future-
# proofing but currently always True.
_HAS_MODERN_SSL = True

# Scientific American base URL
# Uses __DATA__ JSON on issue page for article discovery (no RSS feed available).
# Technique from Calibre's scientific_american.recipe by Kovid Goyal.
_SCIAM_BASE = "https://www.scientificamerican.com"

# Washington Post: Googlebot UA + Google referrer headers to bypass paywall.
# Content extracted from __NEXT_DATA__ JSON (Next.js server-rendered data).
# Technique from Calibre's wash_post.recipe by unkn0wn.
_WAPO_HEADERS = {
    "Referer": "https://www.google.com/",
    "X-Forwarded-For": "66.249.66.1",
}

# Pagination link detection (e.g. Ars Technica /2/, /3/)
_PAGINATION_LINK_RE = re.compile(r'href="([^"]*?/(\d+)/)"')

# URL path segments indicating non-article pages (video, podcasts, live streams)
_SKIP_URL_SEGMENTS = ("/video/", "/program/", "/podcasts/", "/live/")

# Title prefixes indicating premium/subscriber-only content.
# Entries with these prefixes are skipped before extraction (saves time and
# avoids triggering the consecutive failure abort on mixed free/premium feeds).
_PREMIUM_TITLE_PREFIXES = ("STAT+:",)


_SKIP_TITLE_PATTERNS = [
    re.compile(r"\bcorrection\b", re.IGNORECASE),  # Nature corrections
    re.compile(r"\berrat(?:um|a)\b", re.IGNORECASE),  # Nature errata
    re.compile(r"\bgreen\s+deals?\s*:", re.IGNORECASE),  # Electrek affiliate roundups
    re.compile(r"^webinar\b", re.IGNORECASE),  # NASA webinar invites
]


def _should_skip_title(title: str) -> bool:
    """Skip entries with titles indicating non-journalism content."""
    return any(p.search(title) for p in _SKIP_TITLE_PATTERNS)


_SKIP_URL_PATTERNS = [
    re.compile(r"nature\.com/articles/s\d+"),  # Nature research papers (s41586-*)
    re.compile(r"projects\.propublica\.org"),  # ProPublica interactive tools
    re.compile(r"nasa\.gov/nesc/"),  # NASA NESC technical papers
    re.compile(r"smithsonianmag\.com/sponsored/"),  # Smithsonian sponsored content
]


def _should_skip_url(url: str) -> bool:
    """Skip URLs matching known non-article patterns."""
    return any(p.search(url) for p in _SKIP_URL_PATTERNS)


MAX_ARTICLE_WORDS = 10000


def _is_premium_title(title: str) -> bool:
    """Check if a title indicates premium/subscriber-only content."""
    # Check for STAT+ anywhere in title (not just prefix — catches "Opinion: STAT+: ...")
    if "STAT+" in title.upper():
        return True
    return any(title.startswith(prefix) for prefix in _PREMIUM_TITLE_PREFIXES)

# Stock photo / internal alt text patterns (should be cleared to "")
_STOCK_ALT_RE = re.compile(r"^[A-Z]{2,}\d*_")
_FILENAME_ALT_RE = re.compile(r"^[\w_-]+\.\w{2,4}$")

# JSON-LD script tag extraction
_JSON_LD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)

# Duplicate title detection — matches ALL <h1>/<h2> tags in extracted HTML
_ALL_HEADINGS_RE = re.compile(
    r"<(h[12])\b[^>]*>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)

# HTML normalization patterns
_HTML_BODY_WRAPPER_RE = re.compile(r"</?(?:html|body)\b[^>]*>", re.IGNORECASE)
_EMPTY_TAG_RE = re.compile(r"<(p|div|span)\b[^>]*>\s*</\1>", re.IGNORECASE)
_INLINE_STYLE_RE = re.compile(r'\s+style="[^"]*"', re.IGNORECASE)
_CAPTION_ARTIFACT_RE = re.compile(
    r"(hide\s+caption|toggle\s+caption|enlarge\s+this\s+image)",
    re.IGNORECASE,
)

# Zero-width Unicode characters (Reuters, Al Jazeera, DW, The Verge)
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

# TEI table artifacts from trafilatura (row → tr, cell → td)
_TEI_ROW_OPEN_RE = re.compile(r"<row\b([^>]*)>", re.IGNORECASE)
_TEI_ROW_CLOSE_RE = re.compile(r"</row>", re.IGNORECASE)
_TEI_CELL_OPEN_RE = re.compile(r"<cell\b([^>]*)>", re.IGNORECASE)
_TEI_CELL_CLOSE_RE = re.compile(r"</cell>", re.IGNORECASE)

# Nested <figure><figure> from Reuters mobile API or image processing
_NESTED_FIGURE_RE = re.compile(
    r"<figure\b[^>]*>\s*<figure\b[^>]*>(.*?)</figure>(.*?)</figure>",
    re.IGNORECASE | re.DOTALL,
)
_FIGCAPTION_BLOCK_RE = re.compile(
    r"<figcaption\b[^>]*>.*?</figcaption>",
    re.IGNORECASE | re.DOTALL,
)
# Empty <figure ...></figure> or image-less <figure><figcaption>...</figcaption></figure>
_EMPTY_OR_IMAGELESS_FIGURE_RE = re.compile(
    r"<figure\b[^>]*>\s*(?:<figcaption\b[^>]*>.*?</figcaption>\s*)*</figure>",
    re.IGNORECASE | re.DOTALL,
)

# Self-closing empty tags: <p/>, <div/>, etc.
_SELF_CLOSING_BLOCK_RE = re.compile(r"<(p|div|span)\s*/>", re.IGNORECASE)

# CMS auto-generated alt-text figcaptions ("Image may contain...")
_CMS_ALT_FIGCAPTION_RE = re.compile(
    r"<figcaption[^>]*>\s*Image may contain\b[^<]*</figcaption>",
    re.IGNORECASE,
)


def _flatten_nested_figures(html: str) -> str:
    """Flatten nested <figure><figure>...</figure>...</figure> avoiding duplicate figcaptions."""
    def _merge(match: re.Match) -> str:
        inner = match.group(1)
        outer_tail = match.group(2)
        if _FIGCAPTION_BLOCK_RE.search(inner) and _FIGCAPTION_BLOCK_RE.search(outer_tail):
            # Prefer the outer source editorial figcaption over inner auto-generated one
            inner = _FIGCAPTION_BLOCK_RE.sub("", inner)
        return f"<figure>{inner}{outer_tail}</figure>"

    return _NESTED_FIGURE_RE.sub(_merge, html)


# Declarative normalization rules: (compiled_pattern, replacement)
# Applied sequentially — order matters (e.g. body wrapper must be first).
_NORMALIZE_RULES: list[tuple[re.Pattern, str]] = [
    (_HTML_BODY_WRAPPER_RE, ""),        # Strip <html>/<body> wrappers (must be first)
    (_ZERO_WIDTH_RE, ""),               # Strip zero-width Unicode chars
    (_SELF_CLOSING_BLOCK_RE, ""),       # Remove self-closing <p/>, <div/>, <span/>
    (_EMPTY_TAG_RE, ""),                # Remove empty tags
    (_INLINE_STYLE_RE, ""),             # Strip inline styles
    (_CAPTION_ARTIFACT_RE, ""),         # Remove NPR caption artifacts
    (_CMS_ALT_FIGCAPTION_RE, ""),      # Remove "Image may contain" figcaptions
    (_TEI_ROW_OPEN_RE, r"<tr\1>"),     # Convert TEI <row> → <tr>
    (_TEI_ROW_CLOSE_RE, "</tr>"),       # Convert </row> → </tr>
    (_TEI_CELL_OPEN_RE, r"<td\1>"),    # Convert TEI <cell> → <td>
    (_TEI_CELL_CLOSE_RE, "</td>"),      # Convert </cell> → </td>
    # 11. Strip Space.com bare "Article continues below" text node
    (re.compile(r"(?<=>)\s*Article continues below\s*(?=<)", re.IGNORECASE), ""),
    # 12. Strip BBC "Published" bullet list CMS artifact
    (re.compile(r"<ul>\s*<li>\s*Published\s*</li>\s*</ul>", re.IGNORECASE), ""),
    # 13. Strip Bloomberg empty ad div placeholders (may contain \xa0 / &nbsp;)
    (re.compile(r"<div\s+[^>]*class=\"ad\b[^\"]*\"[^>]*>[\s\xa0]*</div>", re.IGNORECASE), ""),
    # 14. Strip figcaptions that are just URLs (Kiplinger logo URL leak)
    (re.compile(r"<figcaption>\s*https?://\S+\s*</figcaption>", re.IGNORECASE), ""),
    # 15. Bloomberg duplicate figcaption: strip <figcaption> wrapping news-figure-caption-text div
    (re.compile(
        r'<figcaption>\s*<div\s+class="news-figure-caption-text"[^>]*>.*?</div>\s*</figcaption>',
        re.IGNORECASE | re.DOTALL,
    ), ""),
    # 16. Bloomberg standalone news-figure-caption-text div (outside figcaption, e.g. video captions)
    (re.compile(
        r'<div\s+class="news-figure-caption-text"[^>]*>.*?</div>',
        re.IGNORECASE | re.DOTALL,
    ), ""),
]


# --- Dataclasses ---


@dataclass
class ArticleImage:
    """An optimized image ready for EPUB embedding."""

    data: bytes
    alt: str = ""
    caption: str = ""


@dataclass
class Article:
    title: str
    url: str
    author: str | None = None
    date: str | None = None
    html_content: str = ""
    images: list[ArticleImage] = field(default_factory=list)
    word_count: int = 0


@dataclass
class Section:
    name: str
    category: str = ""
    articles: list[Article] = field(default_factory=list)
    articles_per_day: float = 0.0  # from FeedConfig, used by budget algorithm


# --- Public API ---


def fetch_feeds(config: Config, cache: ContentCache | None = None) -> list[Section]:
    """Fetch all configured feeds and extract article content.

    Feed observations (pre-budget stats) are collected as a side effect
    and can be retrieved via get_feed_observations() after this call.
    """
    _reset_domain_failures()
    _reset_feed_entry_info()
    _reset_feed_observations()
    seen_urls: set[str] = set()  # Cross-feed URL dedup
    sections = []
    for feed_cfg in config.feeds:
        try:
            section = _fetch_single_feed(feed_cfg, config, cache=cache, seen_urls=seen_urls)
        except Exception:
            logger.exception("Unexpected error fetching %s — skipping", feed_cfg.name)
            continue
        if section.articles:
            sections.append(section)
            logger.info(
                "Fetched %d articles from %s", len(section.articles), feed_cfg.name
            )
        else:
            logger.warning("No articles extracted from %s", feed_cfg.name)

        # Collect observation for every feed (even empty ones) before budget trimming
        _feed_observations.append(
            _compute_observation(feed_cfg.url, feed_cfg.name, section)
        )

    reading_minutes = config.newspaper.reading_time_minutes
    budget = config.newspaper.total_article_budget
    if reading_minutes > 0:
        sections = apply_reading_time_budget(sections, reading_minutes)
    elif budget > 0:
        sections = apply_article_budget(sections, budget)

    return sections


def apply_article_budget(sections: list[Section], budget: int) -> list[Section]:
    """Trim sections to fit within a total article budget.

    Guarantees at least 1 article per source (up to the budget).
    Distributes remaining budget round-robin across sources in order.
    """
    if not sections:
        return sections

    total = sum(len(s.articles) for s in sections)
    if total <= budget:
        return sections

    # More sources than budget — keep 1 article from the first `budget` sources
    if len(sections) >= budget:
        for section in sections[:budget]:
            section.articles = section.articles[:1]
        return sections[:budget]

    # Phase 1: allocate 1 article per source
    allocations = [1] * len(sections)
    remaining = budget - len(sections)

    # Phase 2: distribute remaining budget round-robin
    changed = True
    while remaining > 0 and changed:
        changed = False
        for i in range(len(sections)):
            if remaining <= 0:
                break
            if allocations[i] < len(sections[i].articles):
                allocations[i] += 1
                remaining -= 1
                changed = True

    # Apply allocations
    for i, section in enumerate(sections):
        section.articles = section.articles[: allocations[i]]

    return sections


def apply_reading_time_budget(
    sections: list[Section], target_minutes: int
) -> list[Section]:
    """Trim sections to fit within a reading time budget (in minutes).

    Two-phase algorithm:
    - Phase 1: 1 article per source, scarce sources first (fewer available
      articles = higher priority). This ensures weekly sources always appear.
    - Phase 2: fill remaining time, still scarce-first. Sources with fewer
      available articles get filled before high-volume daily sources.

    Uses word count / WORDS_PER_MINUTE to estimate per-article reading time.
    The budget is a soft target — overshoot up to _OVERSHOOT_CAP is allowed
    so the last article isn't awkwardly cut.
    """
    if not sections or target_minutes <= 0:
        return sections

    total_minutes = sum(
        _article_read_minutes(a) for s in sections for a in s.articles
    )
    if total_minutes <= target_minutes:
        return sections

    allocations = [0] * len(sections)
    used_minutes = 0.0

    # Phase 1: guarantee 1 article per source, scarce sources first.
    # Weekly sources (2-3 articles) get placed before daily sources (15+)
    # so they aren't squeezed out if phase 1 hits the budget.
    # When articles_per_day is available (from feed_stats), use it for more
    # accurate scarcity ranking. Otherwise approximate from article count.
    scarce_order = sorted(
        range(len(sections)),
        key=lambda i: (
            sections[i].articles_per_day
            if sections[i].articles_per_day > 0
            else len(sections[i].articles) / 20.0  # normalize to ~daily rate
        ),
    )

    for i in scarce_order:
        if not sections[i].articles:
            continue
        t = _article_read_minutes(sections[i].articles[0])
        used_minutes += t
        allocations[i] = 1
        if used_minutes >= target_minutes:
            break

    # Phase 2: fill remaining time, scarce sources first.
    # In each pass, iterate sources ordered by available article count
    # (ascending) — weekly/low-frequency sources get filled up before
    # daily-high sources since their content won't be back for days.
    # Skip articles that would overshoot by more than 5 minutes.
    _OVERSHOOT_CAP = 5.0  # minutes
    changed = True
    while used_minutes < target_minutes and changed:
        changed = False
        for i in scarce_order:
            if used_minutes >= target_minutes:
                break
            if allocations[i] < len(sections[i].articles):
                next_idx = allocations[i]
                t = _article_read_minutes(sections[i].articles[next_idx])
                if used_minutes + t > target_minutes + _OVERSHOOT_CAP:
                    continue  # too long — try other sources
                allocations[i] += 1
                used_minutes += t
                changed = True

    # Apply allocations — drop sections with 0 articles
    result = []
    for i, section in enumerate(sections):
        if allocations[i] > 0:
            section.articles = section.articles[: allocations[i]]
            result.append(section)
    return result


# --- Feed fetching ---


_FEED_FETCH_TIMEOUT = 30  # seconds
_FETCH_CAP_PER_FEED = 20  # safety net — actual trimming done by apply_article_budget()


def _fetch_single_feed(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch a single RSS feed and extract articles."""
    # Bloomberg and Reuters use mobile APIs instead of RSS
    if "bloomberg.com" in urlparse(feed_cfg.url).netloc:
        return _fetch_bloomberg_feed(feed_cfg, config, cache=cache, seen_urls=seen_urls)
    if "reuters.com" in urlparse(feed_cfg.url).netloc:
        return _fetch_reuters_feed(feed_cfg, config, cache=cache, seen_urls=seen_urls)
    if "scientificamerican.com" in urlparse(feed_cfg.url).netloc:
        return _fetch_sciam_feed(feed_cfg, config, cache=cache, seen_urls=seen_urls)
    if "ft.com" in urlparse(feed_cfg.url).netloc:
        return _extract_ft_articles(feed_cfg, config, cache=cache, seen_urls=seen_urls)
    if "businessoffashion.com" in urlparse(feed_cfg.url).netloc:
        return _fetch_bof_feed(feed_cfg, config, cache=cache, seen_urls=seen_urls)

    section = Section(
        name=feed_cfg.name,
        category=feed_cfg.category,
        articles_per_day=feed_cfg.articles_per_day,
    )

    if not is_safe_url(feed_cfg.url):
        logger.warning("Blocked unsafe feed URL: %s", feed_cfg.url)
        return section

    # Check cache for parsed feed entries
    cached_entries = cache.get_feed(feed_cfg.url) if cache else None
    if cached_entries is not None:
        entries = cached_entries[: _FETCH_CAP_PER_FEED]
    else:
        def _timeout_handler(signum, frame):
            raise TimeoutError(f"Feed fetch timed out after {_FEED_FETCH_TIMEOUT}s")

        old_handler = signal.signal(signal.SIGALRM, _timeout_handler)
        signal.alarm(_FEED_FETCH_TIMEOUT)
        try:
            feed = feedparser.parse(feed_cfg.url)
        except TimeoutError:
            logger.warning("Feed fetch timed out: %s", feed_cfg.name)
            return section
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old_handler)

        if feed.bozo and not feed.entries:
            logger.error("Failed to parse feed %s: %s", feed_cfg.name, feed.bozo_exception)
            return section

        # Cache the full entries list so users with higher limits still benefit
        if cache:
            cache.set_feed(feed_cfg.url, feed.entries)

        entries = feed.entries[: _FETCH_CAP_PER_FEED]

    # Compute entry freshness counts for feed stats
    # Only count entries that would actually be attempted for extraction
    # (skip video, podcast, live, non-article URL patterns, premium titles)
    fresh_24h = 0
    fresh_48h = 0
    for e in entries:
        entry_url = e.get("link", "")
        entry_title = e.get("title", "")
        if any(seg in entry_url for seg in _SKIP_URL_SEGMENTS):
            continue
        if _should_skip_url(entry_url):
            continue
        if _should_skip_title(entry_title):
            continue
        if _is_premium_title(entry_title):
            continue
        age = _entry_age_hours(e)
        if age is not None:
            if age <= 24:
                fresh_24h += 1
            if age <= 48:
                fresh_48h += 1
        else:
            # No date — assume fresh
            fresh_24h += 1
            fresh_48h += 1

    # Look up per-feed consecutive failure threshold override
    feed_domain = urlparse(feed_cfg.url).netloc
    max_failures = _CONSECUTIVE_FAILURE_OVERRIDES.get(
        feed_domain, _MAX_CONSECUTIVE_FAILURES
    )

    max_age = _freshness_window_days(feed_cfg)
    consecutive_failures = 0
    attempted = 0
    for entry in entries:
        # Skip stale entries (per-feed freshness window)
        if _is_stale_entry(entry, max_age):
            logger.debug("Skipping stale entry: %s", entry.get("title", ""))
            continue
        # Skip entries explicitly marked as premium/subscriber-only by title
        entry_title = entry.get("title", "")
        if _is_premium_title(entry_title):
            logger.debug("Skipping premium entry: %s", entry_title)
            continue
        attempted += 1
        article = _extract_article(entry, config, cache=cache, seen_urls=seen_urls)
        if article:
            section.articles.append(article)
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            if consecutive_failures >= max_failures:
                logger.info(
                    "Aborting %s after %d consecutive extraction failures",
                    feed_cfg.name,
                    consecutive_failures,
                )
                break

    # Store entry info for observation computation
    _feed_entry_info[feed_cfg.url] = _FeedEntryInfo(
        total_entries=len(entries),
        fresh_24h=fresh_24h,
        fresh_48h=fresh_48h,
        attempted=attempted,
    )

    return section


def _extract_article(
    entry, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Article | None:
    """Extract full article content from a feed entry."""
    url = entry.get("link", "")
    title = entry.get("title", "Untitled")

    if not url or not is_safe_url(url):
        return None

    # Cross-feed URL deduplication
    if seen_urls is not None:
        if url in seen_urls:
            logger.debug("Skipping duplicate URL: %s", url)
            return None
        seen_urls.add(url)

    # Skip non-article URL patterns (Nature papers, ProPublica tools)
    if _should_skip_url(url):
        logger.debug("Skipping non-article URL pattern: %s", url)
        return None

    # Skip non-journalism titles (corrections, errata, affiliate roundups)
    if _should_skip_title(title):
        logger.debug("Skipping non-journalism title: %s", title)
        return None

    # Skip non-article pages (video, podcasts, live streams, PDFs, YouTube)
    if any(seg in url for seg in _SKIP_URL_SEGMENTS):
        logger.debug("Skipping non-article URL: %s", url)
        return None

    parsed_url = urlparse(url)
    if parsed_url.path.lower().endswith(".pdf"):
        logger.debug("Skipping PDF URL: %s", url)
        return None

    if parsed_url.netloc and (
        "youtube.com" in parsed_url.netloc or "youtu.be" in parsed_url.netloc
    ):
        logger.debug("Skipping YouTube URL: %s", url)
        return None

    # HN self-posts link to the comments page — use feed content directly
    if "news.ycombinator.com/item" in url:
        html_content = _get_feed_content(entry)
        if not html_content:
            logger.debug("Skipping HN self-post with no feed content: %s", title)
            return None
        author = entry.get("author")
        if not author and entry.get("authors"):
            author = entry["authors"][0].get("name")
        if author and author.startswith("By "):
            author = author[3:]
        date_str = entry.get("published") or entry.get("updated")
        return Article(
            title=title, url=url, author=author, date=date_str,
            html_content=html_content, images=[],
            word_count=_count_words(html_content),
        )

    include_images = config.newspaper.include_images

    # Check cache for previously extracted article HTML
    if cache:
        found, cached_html = cache.get_article(url, include_images)
        if found:
            html_content = cached_html
        else:
            html_content = _extract_article_content(url, include_images)
            cache.set_article(url, include_images, html_content)
    else:
        html_content = _extract_article_content(url, include_images)

    # Fall back to RSS feed content if extraction fails or is too short.
    # Some sites (e.g. Modern Farmer) return minimal page content but have
    # full articles in their RSS feed (common with WordPress full-content feeds).
    if not html_content or _count_words(html_content) < MIN_ARTICLE_WORDS:
        rss_content = _get_feed_content(entry)
        if rss_content and _count_words(rss_content) >= MIN_ARTICLE_WORDS:
            html_content = rss_content

    if not html_content:
        logger.debug("Skipping article with no content: %s", title)
        return None

    # Strip duplicate title heading from extracted content
    # (epub.py adds its own <h1> from Article.title)
    html_content = _strip_duplicate_title(html_content, title)

    # Downgrade any remaining <h1> to <h2> — epub.py adds its own <h1>
    html_content = _downgrade_body_headings(html_content)
    html_content = _dedup_consecutive_paragraphs(html_content)

    # Content filtering pipeline
    html_content = strip_junk(html_content)
    html_content = strip_lede_dupe(html_content)
    html_content = strip_sciencedaily_metadata(html_content)
    html_content = strip_bbc_related(html_content)
    html_content = strip_section_junk(html_content)
    html_content = strip_trailing_junk(html_content)
    if detect_paywall(html_content, url):
        logger.debug("Paywall detected, skipping: %s", title)
        return None
    if check_quality(html_content):
        logger.debug("Quality check failed, skipping: %s", title)
        return None

    # Reject oversized articles (database/tracker pages)
    word_count = _count_words(html_content)
    if word_count > MAX_ARTICLE_WORDS:
        logger.debug("Rejecting oversized article (%d words): %s", word_count, title)
        return None

    # Process images: download, optimize, rewrite HTML
    images: list[ArticleImage] = []
    if include_images and html_content:
        html_content, images = _process_article_images(
            html_content, config, cache=cache, article_url=url
        )
        # Figcaption dedup runs after image processing (which creates <figure>/<figcaption>)
        html_content = strip_figcaption_paragraph_dupe(html_content)

    # Extract author
    author = entry.get("author")
    if not author and entry.get("authors"):
        author = entry["authors"][0].get("name")
    # Strip "By " prefix from RSS dc:creator (e.g., Inside Climate News)
    if author and author.startswith("By "):
        author = author[3:]

    # Extract date
    date = entry.get("published") or entry.get("updated")

    return Article(
        title=title,
        url=url,
        author=author,
        date=date,
        html_content=html_content,
        images=images,
        word_count=word_count,
    )


def _count_words(html: str) -> int:
    """Count words in HTML by stripping tags."""
    text = re.sub(r"<[^>]+>", " ", html)
    return len(text.split())


def _has_paywall_markers(html: str, url: str) -> bool:
    """Check if extracted HTML is paywall teaser text.

    Runs strip_junk first to remove promotional CTAs that might cause false
    positives (e.g. Nature's "Enjoying our latest content?" nag), then checks
    for actual paywall phrases. Used inside _extract_article_content() to
    prevent paywall teasers from short-circuiting the fallback chain.
    """
    cleaned = strip_junk(html)
    return detect_paywall(cleaned, url)


def _extract_article_content(url: str, include_images: bool) -> str | None:
    """Multi-strategy article extraction with fallback for paywalled content.

    Note: Bloomberg and Reuters are handled at the feed level (_fetch_bloomberg_feed,
    _fetch_reuters_feed) and never reach this function.

    Strategy chain:
    0. Domain-specific: Project Syndicate → archive.today (registration wall)
    1. Standard trafilatura (default UA)
    1.5. Re-fetch with browser UA (bypasses interstitials)
    2. Re-fetch with bot UA → trafilatura
    3. JSON-LD structured data from bot-fetched page
    4. Archive.today proxy (for soft-paywalled sites)
    Returns the first result with >= MIN_ARTICLE_WORDS, or the best short
    result, or None.
    """
    domain = urlparse(url).netloc

    # Strategy 0a: Washington Post — Googlebot UA + __NEXT_DATA__ JSON.
    # Standard extraction fails (trafilatura hangs, paywall blocks content).
    # Technique from Calibre's wash_post.recipe by unkn0wn.
    if "washingtonpost.com" in domain:
        if "/interactive/" in url:
            logger.debug("Skipping WaPo interactive page: %s", url)
            return None
        return _extract_wapo_article(url, include_images)

    # Strategy 0b: Googlebot-only domains — sites that 403 all UAs except
    # Googlebot (e.g. Smithsonian Magazine).
    if any(d in domain for d in _GOOGLEBOT_DOMAINS):
        page = _fetch_page(url, _GOOGLEBOT_USER_AGENT)
        if page:
            result = _trafilatura_extract_from_html(page, include_images)
            if result and _count_words(result) >= MIN_ARTICLE_WORDS:
                logger.debug("Googlebot UA succeeded for %s", url)
                if include_images:
                    result = _recover_images_from_html(result, page, url)
                return _normalize_html(result)
        return None

    # Strategy 0c: Project Syndicate — registration wall, go straight to
    # archive.today.  Technique from Calibre's project_syndicate.recipe by
    # unkn0wn.  Normal strategies only return the teaser paragraph (~50 words).
    if "project-syndicate.org" in domain:
        return _extract_via_archive(url, include_images)

    # FT is now handled by _extract_ft_articles() feed-level handler
    # (Playwright headless Chromium to solve Cloudflare JS challenge)

    # Check domain strategy hints — skip S1 for domains where it always fails
    hint_start = 0
    for hint_domain, hint_level in _DOMAIN_STRATEGY_HINTS.items():
        if hint_domain in domain:
            hint_start = hint_level
            logger.debug("Domain hint: skipping to strategy level %d for %s", hint_level, url)
            break

    # Strategy 1: Standard trafilatura extraction (hint_start=2 → skip to S1.5)
    result = None if hint_start >= 2 else _trafilatura_extract(url, include_images)
    if result and _count_words(result) >= MIN_ARTICLE_WORDS:
        if not _has_paywall_markers(result, url):
            # Paginated articles: fetch continuation pages (e.g. Ars Technica)
            if "arstechnica.com" in url:
                raw_page = _fetch_page(url, _BROWSER_USER_AGENT)
                if raw_page:
                    extra = _extract_paginated_content(url, raw_page, include_images)
                    if extra:
                        result = result + "\n" + extra
                        logger.debug("Appended paginated content for %s", url)
                    # Recover images from the raw page we already fetched
                    if include_images:
                        result = _recover_images_from_html(result, raw_page, url)
            elif include_images and not _HAS_IMAGE_RE.search(result):
                # No images in S1 result — fetch raw HTML for recovery
                s1_page = _fetch_page(url, _BROWSER_USER_AGENT)
                if s1_page:
                    result = _recover_images_from_html(result, s1_page, url)
            return _normalize_html(result)
        logger.debug("Paywall detected in S1 result, trying fallbacks: %s", url)

    # Strategy 1.5: Re-fetch with browser UA (bypasses interstitials like
    # Nature's idp.nature.com cookie-setting redirect chain)
    if hint_start < 3:
        browser_page = _fetch_page(url, _BROWSER_USER_AGENT)
        if browser_page:
            browser_result = _trafilatura_extract_from_html(browser_page, include_images)
            if browser_result and _count_words(browser_result) >= MIN_ARTICLE_WORDS:
                if not _has_paywall_markers(browser_result, url):
                    logger.debug("Extraction strategy 'browser_ua' succeeded for %s", url)
                    if include_images:
                        browser_result = _recover_images_from_html(
                            browser_result, browser_page, url
                        )
                    return _normalize_html(browser_result)
                logger.debug("Paywall detected in S1.5 result, trying fallbacks: %s", url)

    # Strategies 1 and 1.5 both failed — record domain failure for adaptive
    # skipping of the more expensive strategies 2-4.  Recording here (after
    # 1.5) instead of after strategy 1 alone prevents sites like Nature
    # (where trafilatura's own fetcher fails but our _fetch_page succeeds)
    # from being prematurely domain-blocked.
    #
    # Only record a domain failure when extraction truly failed (no content
    # or too few words).  If S1/S1.5 returned paywalled content, the site IS
    # accessible — it just needs a different UA (e.g. bot/outbrain for FT).
    # Recording paywall hits as domain failures would block S2, which is
    # exactly the strategy that works for paywalled sites.
    #
    # Also skip recording when a domain hint skipped S1/S1.5 entirely —
    # the strategies weren't attempted, so there's no real failure to record.
    # Without this guard, hint_start>=2 causes result=None → domain blocked
    # after 2 articles → S2 (which works) is never reached (FT regression).
    s1_was_paywall = result and _count_words(result) >= MIN_ARTICLE_WORDS
    if not s1_was_paywall and hint_start < 2:
        _record_domain_failure(url)

    # If this domain has failed repeatedly, skip the expensive fallback chain
    if _domain_is_blocked(url):
        logger.debug("Domain blocked after repeated failures, skipping fallbacks: %s", url)
        if result:
            return _normalize_html(result)
        return None

    # Strategy 2: Re-fetch with bot UA
    bot_page = _fetch_page(url, _BOT_USER_AGENT)
    if bot_page:
        bot_result = _trafilatura_extract_from_html(bot_page, include_images)
        if bot_result and _count_words(bot_result) >= MIN_ARTICLE_WORDS:
            logger.debug("Extraction strategy 'bot_ua' succeeded for %s", url)
            if include_images:
                bot_result = _recover_images_from_html(bot_result, bot_page, url)
            return _normalize_html(bot_result)

        # Strategy 3: JSON-LD from the bot-fetched page
        json_ld_result = _extract_from_json_ld(bot_page)
        if json_ld_result and _count_words(json_ld_result) >= MIN_ARTICLE_WORDS:
            logger.debug("Extraction strategy 'json_ld' succeeded for %s", url)
            return _normalize_html(json_ld_result)

    # Strategy 4: Archive.today proxy (for soft-paywalled sites)
    archive_result = _extract_via_archive(url, include_images)
    if archive_result:
        logger.debug("Extraction strategy 'archive' succeeded for %s", url)
        return _normalize_html(archive_result)

    # Return best short result we have, normalized
    if result:
        return _normalize_html(result)
    return None


def _extract_wapo_article(url: str, include_images: bool) -> str | None:
    """Extract a Washington Post article via __NEXT_DATA__ JSON.

    Fetches the page with Googlebot UA + Google referrer headers, then parses
    the structured content from Next.js server-rendered data. This bypasses
    TWP's paywall because Google's crawler is whitelisted.
    Technique from Calibre's wash_post.recipe by unkn0wn.
    """
    page = _fetch_page(url, _GOOGLEBOT_USER_AGENT, _WAPO_HEADERS)
    if not page:
        return None

    m = re.search(
        r'<script\s+id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL
    )
    if not m:
        logger.debug("No __NEXT_DATA__ in WaPo page: %s", url)
        return None

    try:
        data = json.loads(m.group(1))
        gc = data.get("props", {}).get("pageProps", {}).get("globalContent", {})
        if not gc:
            return None
    except (json.JSONDecodeError, KeyError):
        logger.debug("Failed to parse WaPo __NEXT_DATA__: %s", url)
        return None

    parts: list[str] = []
    for el in gc.get("content_elements", []):
        el_type = el.get("type", "")
        if el_type == "text":
            parts.append(f"<p>{el.get('content', '')}</p>")
        elif el_type == "header":
            level = el.get("level", 2)
            parts.append(f"<h{level}>{el.get('content', '')}</h{level}>")
        elif el_type == "list":
            items = "".join(
                f"<li>{li.get('content', '')}</li>"
                for li in el.get("items", [])
                if li.get("content", "")
            )
            if items:
                list_type = el.get("list_type", "unordered")
                tag = "ol" if list_type == "ordered" else "ul"
                parts.append(f"<{tag}>{items}</{tag}>")
        elif el_type == "image" and include_images:
            img_url = el.get("url", "")
            caption = el.get("credits_caption_display", "")
            if img_url:
                parts.append(
                    f'<figure><img src="{img_url}" alt=""/>'
                    f"<figcaption>{caption}</figcaption></figure>"
                )

    body = "\n".join(parts)
    if _count_words(body) < MIN_ARTICLE_WORDS:
        return None
    return _normalize_html(body)


def _fetch_bloomberg_api(url: str) -> dict | list | None:
    """Fetch a Bloomberg mobile API endpoint and return parsed JSON.

    The CDN API returns gzip-encoded responses; handles decompression.
    Technique from Calibre's bloomberg.recipe by unkn0wn.
    """
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _BLOOMBERG_API_UA,
                "Accept-Encoding": "gzip",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            return json.loads(data.decode("utf-8"))
    except Exception:
        logger.debug("Bloomberg API fetch failed: %s", url, exc_info=True)
        return None


def _resolve_bloomberg_section(section_name: str) -> str | None:
    """Resolve a section name to its Bloomberg API href via the navigation API.

    section_name is the URL path segment (e.g. 'technology', 'markets').
    Returns the full API path (e.g. '/wssmobile/v1/pages/business/phx-technology').
    """
    nav = _fetch_bloomberg_api(_BLOOMBERG_NAV)
    if not nav:
        return None
    for group in nav.get("searchNav", []):
        for item in group.get("items", []):
            if item.get("id") == section_name:
                return item.get("links", {}).get("self", {}).get("href")
    return None


def _fetch_bloomberg_feed(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch articles from Bloomberg via the mobile app API.

    Bloomberg has no RSS feeds; the mobile CDN API returns section listings
    and full article HTML. Feed URL should be a bloomberg.com section URL
    (e.g. /technology/, /markets/) or /businessweek/ for the latest issue.
    Technique from Calibre's bloomberg.recipe by unkn0wn.
    """
    section = Section(name=feed_cfg.name, category=feed_cfg.category, articles_per_day=feed_cfg.articles_per_day)

    parsed = urlparse(feed_cfg.url)
    path = parsed.path.strip("/")
    # e.g. "technology", "markets", "businessweek"
    sec_name = path.split("/")[-1] if path else ""

    if sec_name == "businessweek":
        stories = _fetch_bloomberg_bw_stories()
    else:
        stories = _fetch_bloomberg_section_stories(sec_name)

    if not stories:
        logger.warning("Bloomberg API returned no stories for %s", feed_cfg.name)
        return section

    include_images = config.newspaper.include_images
    seen_ids: set[str] = set()

    for story in stories[:_FETCH_CAP_PER_FEED]:
        story_id = story.get("internalID") or story.get("id", "")
        if not story_id or story_id in seen_ids:
            continue
        seen_ids.add(story_id)

        # Build a canonical URL for cache keying and display
        long_url = story.get("longURL", f"https://www.bloomberg.com/news/articles/{story_id}")

        # Cross-feed URL dedup
        if seen_urls is not None:
            if long_url in seen_urls:
                logger.debug("Skipping duplicate URL: %s", long_url)
                continue
            seen_urls.add(long_url)

        # Check cache
        byline = story.get("byline")
        if cache:
            found, cached_html = cache.get_article(long_url, include_images)
            if found:
                html_content = cached_html
            else:
                html_content, api_byline = _extract_bloomberg_article(story_id)
                if not byline:
                    byline = api_byline
                cache.set_article(long_url, include_images, html_content)
        else:
            html_content, api_byline = _extract_bloomberg_article(story_id)
            if not byline:
                byline = api_byline

        if not html_content:
            continue

        # Normalize HTML
        html_content = _normalize_html(html_content)

        # Process images if requested
        images: list[ArticleImage] = []
        if include_images and html_content:
            html_content, images = _process_article_images(
                html_content, config, cache=cache, article_url=long_url
            )
            html_content = strip_figcaption_paragraph_dupe(html_content)

        article = Article(
            title=story.get("title", "Untitled"),
            url=long_url,
            author=byline,
            date=None,  # published is a unix timestamp; set below
            html_content=html_content,
            images=images,
        )

        # Convert unix timestamp to RFC 2822 date string
        published = story.get("published")
        if published:
            from email.utils import formatdate
            try:
                article.date = formatdate(int(published), usegmt=True)
            except (ValueError, TypeError):
                pass

        section.articles.append(article)

    return section


def _fetch_bloomberg_section_stories(section_name: str) -> list[dict]:
    """Fetch story list from a Bloomberg section via the mobile API."""
    api_path = _resolve_bloomberg_section(section_name)
    if not api_path:
        logger.warning("Bloomberg section not found: %s", section_name)
        return []

    data = _fetch_bloomberg_api(f"{_BLOOMBERG_CDN}{api_path}")
    if not data:
        return []

    stories: list[dict] = []
    seen_ids: set[str] = set()
    for module in data.get("modules", []):
        for story in module.get("stories", []):
            sid = story.get("internalID", "")
            if story.get("type") in ("article", "interactive") and sid not in seen_ids:
                seen_ids.add(sid)
                stories.append(story)

    return stories


def _fetch_bloomberg_bw_stories() -> list[dict]:
    """Fetch story list from the latest Bloomberg Businessweek issue."""
    data = _fetch_bloomberg_api(_BLOOMBERG_BW_LIST)
    if not data:
        return []

    magazines = data.get("magazines", [])
    if not magazines:
        return []

    mag_id = magazines[0].get("id")
    if not mag_id:
        return []

    toc_url = f"{_BLOOMBERG_CDN}/wssmobile/v1/bw/news/week/{mag_id}"
    toc = _fetch_bloomberg_api(toc_url)
    if not toc:
        return []

    stories: list[dict] = []
    for module in toc.get("modules", []):
        for article in module.get("articles", []):
            # BW articles use "id" not "internalID"
            stories.append(article)

    return stories


def _extract_bloomberg_article(story_id: str) -> tuple[str | None, str | None]:
    """Extract full article HTML from Bloomberg's mobile API.

    Uses the /bw/news/stories/ endpoint which returns pre-rendered HTML.
    Returns (html, byline) tuple.
    Technique from Calibre's bloomberg.recipe by unkn0wn.
    """
    data = _fetch_bloomberg_api(f"{_BLOOMBERG_BW_STORIES}{story_id}")
    if not data:
        return None, None
    html = data.get("html", "")
    byline = data.get("byline")
    if not html or _count_words(html) < MIN_ARTICLE_WORDS:
        return None, byline
    return html, byline


def _fetch_reuters_api(path: str) -> dict | list | None:
    """Fetch a Reuters mobile API endpoint and return parsed JSON.

    Technique from Calibre's reuters.recipe by unkn0wn.
    """
    url = f"{_REUTERS_BASE}/mobile/v1{path}?outputType=json"
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _REUTERS_API_UA,
                "Cookie": _REUTERS_GEO_COOKIE,
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        logger.debug("Reuters API fetch failed: %s", url, exc_info=True)
        return None


def _fetch_reuters_feed(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch articles from Reuters via the mobile app API.

    Reuters killed public RSS feeds; the mobile API returns structured JSON
    with full article content — no HTML extraction needed.
    Feed URL should be a reuters.com section URL (e.g. /world/, /business/).
    """
    section = Section(name=feed_cfg.name, category=feed_cfg.category, articles_per_day=feed_cfg.articles_per_day)

    # Derive the section path from the feed URL
    # e.g. "https://www.reuters.com/world/" → "/world/"
    parsed = urlparse(feed_cfg.url)
    sec_path = parsed.path.rstrip("/") + "/"
    if not sec_path.startswith("/"):
        sec_path = "/" + sec_path

    data = _fetch_reuters_api(sec_path)
    if not data:
        logger.warning("Reuters API returned no data for %s", feed_cfg.name)
        return section

    # Extract stories from the section listing
    stories: list[dict] = []
    items = data if isinstance(data, list) else [data]
    for item in items:
        if isinstance(item, dict):
            for story in item.get("data", {}).get("stories", []):
                stories.append(story)

    local_seen: set[str] = set()
    for story in stories[:_FETCH_CAP_PER_FEED]:
        story_url = story.get("url", "")
        if not story_url or story_url in local_seen:
            continue
        local_seen.add(story_url)

        full_url = _REUTERS_BASE + story_url

        # Cross-feed URL dedup
        if seen_urls is not None:
            if full_url in seen_urls:
                logger.debug("Skipping duplicate URL: %s", full_url)
                continue
            seen_urls.add(full_url)

        # Check cache
        include_images = config.newspaper.include_images
        if cache:
            found, cached_html = cache.get_article(full_url, include_images)
            if found:
                html_content = cached_html
            else:
                html_content = _extract_reuters_article(story_url, include_images)
                cache.set_article(full_url, include_images, html_content)
        else:
            html_content = _extract_reuters_article(story_url, include_images)

        if not html_content:
            continue

        # Content dedup (Reuters lede pattern: <em>Summary</em> <p>Summary</p>)
        html_content = strip_lede_dupe(html_content)

        # Process images if requested
        images: list[ArticleImage] = []
        if include_images and html_content:
            html_content, images = _process_article_images(
                html_content, config, cache=cache, article_url=full_url
            )
            html_content = strip_figcaption_paragraph_dupe(html_content)

        article = Article(
            title=story.get("title", "Untitled"),
            url=full_url,
            author=None,  # Set from article detail below if available
            date=story.get("display_time"),
            html_content=html_content,
            images=images,
        )
        section.articles.append(article)

    return section


def _extract_reuters_article(story_path: str, include_images: bool) -> str | None:
    """Extract a single Reuters article via the mobile API.

    Returns clean HTML built from the structured JSON content elements.
    """
    data = _fetch_reuters_api(story_path)
    if not data:
        return None

    items = data if isinstance(data, list) else [data]
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "article_detail":
            continue

        article = item.get("data", {}).get("article", {})
        parts: list[str] = []

        # Description as italic lead paragraph
        desc = article.get("description")
        if desc:
            parts.append(f"<p><em>{desc}</em></p>")

        # Authors
        authors = article.get("authors", [])
        if authors:
            bylines = ", ".join(a.get("byline", "") for a in authors if a.get("byline"))
            if bylines:
                parts.append(f"<p><small>By {bylines}</small></p>")

        # Lead image
        thumb = article.get("thumbnail")
        if include_images and thumb and thumb.get("type") == "image":
            resizer_url = thumb.get("resizer_url", "")
            if resizer_url:
                img_url = resizer_url.split("&")[0] + "&width=800"
                caption = thumb.get("caption", "")
                if caption:
                    parts.append(
                        f'<figure><img src="{img_url}" alt="" />'
                        f"<figcaption>{caption}</figcaption></figure>"
                    )
                else:
                    parts.append(f'<figure><img src="{img_url}" alt="" /></figure>')

        # Content elements
        for el in article.get("content_elements", []):
            el_type = el.get("type", "")
            if el_type == "paragraph":
                parts.append(f"<p>{el.get('content', '')}</p>")
            elif el_type == "header":
                parts.append(f"<h3>{el.get('content', '')}</h3>")
            elif el_type == "graphic" and include_images:
                resizer_url = el.get("resizer_url", "")
                if resizer_url:
                    img_url = resizer_url.split("&")[0] + "&width=800"
                    caption = el.get("description", "")
                    if caption:
                        parts.append(
                            f'<figure><img src="{img_url}" alt="" />'
                            f"<figcaption>{caption}</figcaption></figure>"
                        )
                    else:
                        parts.append(f'<figure><img src="{img_url}" alt="" /></figure>')

        # Sign-off
        sign_off = article.get("sign_off")
        if sign_off:
            parts.append(f"<p><small>{sign_off}</small></p>")

        html = "\n".join(parts)
        if _count_words(html) >= MIN_ARTICLE_WORDS:
            return html

    return None


def _fetch_sciam_feed(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch articles from Scientific American's latest magazine issue.

    SciAm has no working RSS feed. Instead, the issue page embeds a __DATA__
    JSON script with article metadata (title, slug, author, date, category).
    Articles are freely accessible via standard trafilatura extraction.
    Feed URL should be https://www.scientificamerican.com (auto-discovers
    latest issue) or a specific issue URL like /issue/sa/2026/03-01/.
    Technique from Calibre's scientific_american.recipe by Kovid Goyal.
    """
    section = Section(name=feed_cfg.name, category=feed_cfg.category, articles_per_day=feed_cfg.articles_per_day)

    try:
        articles_meta = _fetch_sciam_issue_articles(feed_cfg.url)
    except Exception:
        logger.warning("SciAm issue discovery failed for %s", feed_cfg.name, exc_info=True)
        return section

    if not articles_meta:
        logger.warning("SciAm returned no articles for %s", feed_cfg.name)
        return section

    # Build synthetic feedparser-like entries and delegate to _extract_article
    consecutive_failures = 0
    for meta in articles_meta[:_FETCH_CAP_PER_FEED]:
        slug = meta.get("slug", "")
        url = f"{_SCIAM_BASE}/article/{slug}"

        # Build author string from authors list
        authors = meta.get("authors", [])
        author = ", ".join(a.get("name", "") for a in authors if a.get("name"))

        # Synthetic feedparser entry
        entry = {
            "link": url,
            "title": meta.get("title", "Untitled"),
            "author": author or None,
            "published": meta.get("date_published"),
        }

        article = _extract_article(entry, config, cache=cache, seen_urls=seen_urls)
        if article:
            section.articles.append(article)
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                logger.info(
                    "Aborting %s after %d consecutive extraction failures",
                    feed_cfg.name,
                    consecutive_failures,
                )
                break

    return section


def _fetch_sciam_issue_articles(feed_url: str) -> list[dict]:
    """Discover articles from the latest Scientific American issue.

    Fetches the issue page (or homepage to find it), then parses the
    __DATA__ JSON script for article metadata.
    Returns list of article metadata dicts with keys:
    title, slug, authors, date_published, category, subtype.
    """
    parsed = urlparse(feed_url)
    path = parsed.path.strip("/")

    # If feed URL is a specific issue page, use it directly
    if path.startswith("issue/"):
        issue_url = f"{_SCIAM_BASE}/{path}"
    else:
        # Fetch homepage to find latest issue link
        req = urllib.request.Request(
            _SCIAM_BASE,
            headers={"User-Agent": _BROWSER_USER_AGENT},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except Exception:
            logger.warning("SciAm homepage fetch failed", exc_info=True)
            return []

        issue_match = re.search(r'href="(/issue/sa/[^"]+)"', html)
        if not issue_match:
            logger.warning("Could not find SciAm issue link on homepage")
            return []
        issue_url = f"{_SCIAM_BASE}{issue_match.group(1)}"

    # Fetch the issue page and parse __DATA__ JSON
    req = urllib.request.Request(
        issue_url,
        headers={"User-Agent": _BROWSER_USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception:
        logger.warning("SciAm issue page fetch failed: %s", issue_url, exc_info=True)
        return []

    script_match = re.search(
        r'<script[^>]*id="__DATA__"[^>]*>(.*?)</script>', html, re.DOTALL
    )
    if not script_match:
        logger.warning("No __DATA__ script found on SciAm issue page")
        return []

    raw = script_match.group(1)
    if "JSON.parse(`" not in raw:
        logger.warning("Unexpected __DATA__ format on SciAm issue page")
        return []

    try:
        json_str = raw.split("JSON.parse(`")[1].replace("\\\\", "\\")
        data = json.JSONDecoder().raw_decode(json_str)[0]
    except (json.JSONDecodeError, IndexError):
        logger.warning("Failed to parse SciAm __DATA__ JSON", exc_info=True)
        return []

    issue_info = data.get("initialData", {}).get("issueData", {})
    if not issue_info:
        logger.warning("No issueData in SciAm __DATA__ JSON")
        return []

    # Collect all articles across sections (features first, then rest)
    article_previews = issue_info.get("article_previews", {})
    articles: list[dict] = []

    # Features first (most substantial), then other sections
    for section_key in sorted(
        article_previews.keys(),
        key=lambda k: (not k.startswith("featur"), k),
    ):
        for article in article_previews[section_key]:
            articles.append(article)

    logger.info(
        "SciAm issue %s: %d articles discovered",
        issue_info.get("issue_date", "unknown"),
        len(articles),
    )
    return articles


def _fetch_bof_feed(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch articles from Business of Fashion via homepage + Fusion JSON.

    BoF's RSS feed is broken (500 error on Arc Publishing outboundfeeds
    endpoint). The site uses Arc Publishing (same as WaPo). Full article
    content is embedded in each page as a Fusion.globalContent JavaScript
    object, regardless of paywall status (client-side JS paywall only).
    """
    section = Section(name=feed_cfg.name, category=feed_cfg.category, articles_per_day=feed_cfg.articles_per_day)
    include_images = config.newspaper.include_images

    # Scrape article links from homepage
    homepage_url = "https://www.businessoffashion.com/"
    homepage = _fetch_page(homepage_url, _BROWSER_USER_AGENT)
    if not homepage:
        logger.warning("BoF homepage fetch failed")
        return section

    links = sorted(set(re.findall(r'href="(/articles/[^"]+)"', homepage)))
    if not links:
        logger.warning("No article links found on BoF homepage")
        return section

    for link in links[:_FETCH_CAP_PER_FEED]:
        url = f"https://www.businessoffashion.com{link}"

        if _should_skip_url(url):
            continue

        # Cross-feed URL dedup
        if seen_urls is not None:
            if url in seen_urls:
                logger.debug("Skipping duplicate URL: %s", url)
                continue
            seen_urls.add(url)

        # Check article cache
        if cache:
            found, cached_html = cache.get_article(url, include_images)
            if found:
                if cached_html:
                    # Build article from cached HTML — we don't have metadata
                    # cached, so use minimal defaults
                    section.articles.append(Article(
                        title="Untitled", url=url, html_content=cached_html,
                    ))
                continue

        page = _fetch_page(url, _BROWSER_USER_AGENT)
        if not page:
            if cache:
                cache.set_article(url, include_images, None)
            continue

        # Parse Fusion.globalContent JSON
        m = re.search(
            r"Fusion\.globalContent\s*=\s*(\{.*?\});\s*Fusion",
            page, re.DOTALL,
        )
        if not m:
            if cache:
                cache.set_article(url, include_images, None)
            continue

        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            if cache:
                cache.set_article(url, include_images, None)
            continue

        # Build HTML from content_elements (same structure as WaPo)
        elements = data.get("content_elements", [])
        html_parts: list[str] = []
        for el in elements:
            el_type = el.get("type", "")
            content = el.get("content", "")
            if el_type in ("text", "header", "raw_html") and content:
                html_parts.append(content)
            elif el_type == "image":
                img_url = el.get("url", "")
                if not img_url:
                    orig = el.get("additional_properties", {})
                    img_url = orig.get("originalUrl", "")
                if img_url:
                    alt = el.get("alt_text", "") or el.get("subtitle", "")
                    caption = el.get("caption", "")
                    img_html = f'<figure><img src="{img_url}" alt="{alt}"/>'
                    if caption:
                        img_html += f"<figcaption>{caption}</figcaption>"
                    img_html += "</figure>"
                    html_parts.append(img_html)
            elif el_type == "list":
                list_items = el.get("list_items", [])
                if list_items:
                    items_html = "".join(
                        f"<li>{item.get('content', '')}</li>"
                        for item in list_items
                    )
                    list_type = el.get("list_type", "unordered")
                    tag = "ol" if list_type == "ordered" else "ul"
                    html_parts.append(f"<{tag}>{items_html}</{tag}>")

        if not html_parts:
            if cache:
                cache.set_article(url, include_images, None)
            continue

        html_content = "\n".join(html_parts)
        html_content = _normalize_html(html_content)

        # Extract metadata from Fusion JSON
        title = data.get("headlines", {}).get("basic", "") or "Untitled"
        author = None
        credits = data.get("credits", {}).get("by", [])
        if credits:
            author = credits[0].get("name")
        date = data.get("display_date")

        # Title dedup + heading downgrade
        html_content = _strip_duplicate_title(html_content, title)
        html_content = _downgrade_body_headings(html_content)
        html_content = _dedup_consecutive_paragraphs(html_content)

        # Content filtering pipeline
        html_content = strip_junk(html_content)
        html_content = strip_lede_dupe(html_content)
        html_content = strip_section_junk(html_content)
        html_content = strip_trailing_junk(html_content)
        if detect_paywall(html_content, url):
            if cache:
                cache.set_article(url, include_images, None)
            continue
        if check_quality(html_content):
            if cache:
                cache.set_article(url, include_images, None)
            continue

        # Process images
        images: list[ArticleImage] = []
        if include_images and html_content:
            html_content, images = _process_article_images(
                html_content, config, cache=cache, article_url=url
            )
            html_content = strip_figcaption_paragraph_dupe(html_content)

        if cache:
            cache.set_article(url, include_images, html_content)

        section.articles.append(Article(
            title=title,
            url=url,
            author=author,
            date=date,
            html_content=html_content,
            images=images,
        ))

    return section


def _clean_ft_html(html: str) -> str:
    """Strip FT-specific CMS elements that don't render on e-readers."""
    try:
        from lxml.html import fragment_fromstring as _fragment
        from lxml import etree
    except ImportError:
        return html

    try:
        doc = _fragment(html, create_parent="div")
    except Exception:
        return html

    # 1. Remove non-renderable elements entirely
    for tag in ("video", "iframe", "button", "svg"):
        for el in doc.xpath(f"//{tag}"):
            el.getparent().remove(el)

    # 2. Remove Flourish chart containers (show error messages on e-readers)
    for el in doc.xpath('//*[contains(@class,"flourish")]'):
        el.getparent().remove(el)

    # 3. Remove o-expander widgets
    for el in doc.xpath('//*[contains(@class,"o-expander")]'):
        el.getparent().remove(el)

    # 4. Unwrap <picture> → keep inner <img>, remove <source> tags
    for picture in doc.xpath("//picture"):
        img = picture.find(".//img")
        if img is not None:
            picture.getparent().replace(picture, img)
        else:
            picture.getparent().remove(picture)

    # 5. Flatten n-content-layout wrappers (keep children)
    for el in doc.xpath('//*[contains(@class,"n-content-layout")]'):
        parent = el.getparent()
        if parent is not None:
            idx = list(parent).index(el)
            for child in reversed(list(el)):
                parent.insert(idx, child)
            parent.remove(el)

    # 6. Remove empty <li/> tags
    for li in doc.xpath("//li"):
        if li.text is None and len(li) == 0 and not (li.tail and li.tail.strip()):
            parent = li.getparent()
            if parent is not None:
                parent.remove(li)

    # 7. Prefer editorial figcaption over alt-text figcaption
    for figure in doc.xpath("//figure"):
        figcaptions = figure.findall("figcaption")
        if len(figcaptions) >= 2:
            editorial = [fc for fc in figcaptions
                         if fc.get("class") and "caption" in fc.get("class", "")]
            if editorial:
                for fc in figcaptions:
                    if fc not in editorial:
                        figure.remove(fc)
        elif len(figcaptions) == 1:
            fc = figcaptions[0]
            img = figure.find(".//img")
            if img is not None:
                alt = (img.get("alt") or "").strip()
                fc_text = fc.text_content().strip()
                if alt and fc_text and alt == fc_text:
                    figure.remove(fc)

    # Serialize back to HTML, stripping the wrapper <div>
    raw = etree.tostring(doc, encoding="unicode", method="html")
    if raw.startswith("<div>") and raw.endswith("</div>"):
        raw = raw[5:-6]
    return raw


def _extract_ft_articles(
    feed_cfg: FeedConfig, config: Config, cache: ContentCache | None = None,
    seen_urls: set[str] | None = None,
) -> Section:
    """Fetch FT articles using Playwright headless Chromium.

    FT is behind Cloudflare bot protection — only a real browser can solve
    the JS challenge. The outbrain UA grants full-text access once past CF.

    Returns empty section if playwright is not installed (graceful degradation).
    """
    section = Section(name=feed_cfg.name, category=feed_cfg.category, articles_per_day=feed_cfg.articles_per_day)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.info("Playwright not installed — skipping FT extraction")
        return section

    include_images = config.newspaper.include_images

    # Parse RSS feed (no browser needed for this — Cloudflare doesn't block RSS)
    cached_entries = cache.get_feed(feed_cfg.url) if cache else None
    if cached_entries is not None:
        entries = cached_entries[:_FETCH_CAP_PER_FEED]
    else:
        try:
            feed = feedparser.parse(feed_cfg.url)
        except Exception:
            logger.warning("FT RSS feed fetch failed: %s", feed_cfg.name)
            return section
        if feed.bozo and not feed.entries:
            logger.error("Failed to parse FT feed %s: %s", feed_cfg.name, feed.bozo_exception)
            return section
        if cache:
            cache.set_feed(feed_cfg.url, feed.entries)
        entries = feed.entries[:_FETCH_CAP_PER_FEED]

    if not entries:
        return section

    UA = "Mozilla/5.0 (Java) outbrain"
    max_age = _freshness_window_days(feed_cfg)
    # Same consecutive-failure abort as RSS feeds: when FT's bot protection
    # rejects the browser, every article times out (~11s each), so stop early
    # instead of burning ~3.5 min per feed.
    consecutive_failures = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=UA)

        for entry in entries:
            if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                logger.info(
                    "Aborting %s after %d consecutive extraction failures",
                    feed_cfg.name,
                    consecutive_failures,
                )
                break

            url = entry.get("link", "")
            title = entry.get("title", "Untitled")

            if not url or not is_safe_url(url):
                continue
            if _should_skip_url(url) or _should_skip_title(title):
                continue
            if _is_stale_entry(entry, max_age):
                continue
            if _is_premium_title(title):
                continue

            # Skip live blogs
            title_lower = title.lower()
            if "live:" in title_lower or "liveblog" in title_lower:
                logger.debug("Skipping FT live blog: %s", title)
                continue

            # Cross-feed URL dedup
            if seen_urls is not None:
                if url in seen_urls:
                    continue
                seen_urls.add(url)

            # Check article cache
            if cache:
                found, cached_html = cache.get_article(url, include_images)
                if found:
                    if cached_html:
                        author = entry.get("author")
                        if not author and entry.get("authors"):
                            author = entry["authors"][0].get("name")
                        if author and author.startswith("By "):
                            author = author[3:]
                        date = entry.get("published") or entry.get("updated")
                        section.articles.append(Article(
                            title=title, url=url, author=author, date=date,
                            html_content=cached_html,
                        ))
                    continue

            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_selector(
                    "#article-body, .barrier, .o-cookie-message",
                    timeout=10000,
                )
                article_el = page.query_selector("#article-body")
                if article_el:
                    html_content = article_el.inner_html()
                    html_content = _clean_ft_html(html_content)
                    html_content = _normalize_html(html_content)

                    # Title dedup + heading downgrade
                    html_content = _strip_duplicate_title(html_content, title)
                    html_content = _downgrade_body_headings(html_content)
                    html_content = _dedup_consecutive_paragraphs(html_content)

                    # Content filtering pipeline
                    html_content = strip_junk(html_content)
                    html_content = strip_lede_dupe(html_content)
                    html_content = strip_section_junk(html_content)
                    html_content = strip_trailing_junk(html_content)

                    if not detect_paywall(html_content, url) and not check_quality(html_content):
                        # Process images
                        images: list[ArticleImage] = []
                        if include_images:
                            html_content, images = _process_article_images(
                                html_content, config, cache=cache, article_url=url
                            )
                            html_content = strip_figcaption_paragraph_dupe(html_content)

                        if cache:
                            cache.set_article(url, include_images, html_content)

                        author = entry.get("author")
                        if not author and entry.get("authors"):
                            author = entry["authors"][0].get("name")
                        if author and author.startswith("By "):
                            author = author[3:]
                        date = entry.get("published") or entry.get("updated")

                        section.articles.append(Article(
                            title=title, url=url, author=author, date=date,
                            html_content=html_content, images=images,
                        ))
                        consecutive_failures = 0
                        continue

                # Failed extraction — cache as None
                consecutive_failures += 1
                if cache:
                    cache.set_article(url, include_images, None)

            except Exception:
                logger.debug("FT extraction failed: %s", url)
                consecutive_failures += 1
                if cache:
                    cache.set_article(url, include_images, None)
            finally:
                page.close()

        browser.close()

    return section


def _extract_via_archive(url: str, include_images: bool) -> str | None:
    """Fetch article via archive.today and extract with trafilatura.

    Tries multiple archive.today mirror TLDs (shuffled) until one succeeds.
    Technique from Calibre's project_syndicate.recipe by unkn0wn.

    Was previously skipped on LibreSSL (macOS system Python) but archive.today
    TLS now works with LibreSSL 2.8.3+.
    """
    if not _HAS_MODERN_SSL:
        logger.debug("Skipping archive.today (LibreSSL incompatible): %s", url)
        return None
    clean_url = url.split("?")[0]
    tlds = list(_ARCHIVE_TLDS)
    random.shuffle(tlds)
    for tld in tlds:
        archive_url = f"https://archive.{tld}/latest/{clean_url}"
        page = _fetch_page(archive_url, _BROWSER_USER_AGENT)
        if not page:
            continue
        extracted = _trafilatura_extract_from_html(page, include_images)
        if extracted and _count_words(extracted) >= MIN_ARTICLE_WORDS:
            return extracted
    return None


def _extract_paginated_content(
    url: str, raw_page: str, include_images: bool
) -> str | None:
    """Follow pagination links and concatenate content.

    Technique from Calibre's ars_technica.recipe by Kovid Goyal.
    """
    seen = {url.rstrip("/")}
    pages = []
    for match in _PAGINATION_LINK_RE.finditer(raw_page):
        page_url = match.group(1)
        page_num = int(match.group(2))
        if page_url.startswith("/"):
            parsed = urlparse(url)
            page_url = f"{parsed.scheme}://{parsed.netloc}{page_url}"
        if page_url.rstrip("/") in seen or page_num <= 1:
            continue
        seen.add(page_url.rstrip("/"))
        pages.append((page_num, page_url))

    if not pages:
        return None

    pages.sort()
    extra = []
    for _, page_url in pages:
        page_html = _fetch_page(page_url, _BROWSER_USER_AGENT)
        if page_html:
            extracted = _trafilatura_extract_from_html(page_html, include_images)
            if extracted:
                # Strip title heading from continuation pages
                extracted = re.sub(
                    r"^\s*<h[12]\b[^>]*>.*?</h[12]>\s*", "",
                    extracted, count=1, flags=re.DOTALL | re.IGNORECASE,
                )
                extra.append(_normalize_html(extracted))
    return "\n".join(extra) if extra else None


def _trafilatura_extract(url: str, include_images: bool) -> str | None:
    """Download and extract article content via trafilatura (default UA)."""
    try:
        downloaded = trafilatura.fetch_url(url)
        if downloaded:
            return trafilatura.extract(
                downloaded,
                include_images=include_images,
                include_links=False,
                output_format="html",
            )
        return None
    except Exception:
        logger.warning("Failed to extract article: %s", url, exc_info=True)
        return None


def _trafilatura_extract_from_html(
    html_source: str, include_images: bool
) -> str | None:
    """Extract article content from pre-downloaded HTML via trafilatura."""
    try:
        return trafilatura.extract(
            html_source,
            include_images=include_images,
            include_links=False,
            output_format="html",
        )
    except Exception:
        logger.debug("trafilatura extraction from HTML failed", exc_info=True)
        return None


class _LimitedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler with a lower limit to fail faster on redirect loops."""

    max_redirections = 5


def _fetch_page(
    url: str, user_agent: str, extra_headers: dict[str, str] | None = None
) -> str | None:
    """Download a web page and return HTML source.

    Uses a cookie jar so cookies set during redirects (e.g. Nature.com's
    idp.nature.com session cookie) persist across the redirect chain.
    Limits redirects to 5 (default is 10) and detects auth redirect loops.
    """
    if not is_safe_url(url):
        return None
    try:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            _LimitedRedirectHandler,
            urllib.request.HTTPCookieProcessor(jar),
        )
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        if extra_headers:
            for key, val in extra_headers.items():
                req.add_header(key, val)
        with opener.open(req, timeout=15) as resp:
            # Detect auth redirect loops — if final URL landed on a login page
            final_url = resp.url or ""
            parsed_final = urlparse(final_url)
            if parsed_final.netloc.startswith("idp.") or any(
                pat in parsed_final.path for pat in _AUTH_URL_PATTERNS
            ):
                logger.debug("Auth redirect detected, aborting: %s → %s", url, final_url)
                return None
            data = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return data.decode(charset, errors="replace")
    except Exception:
        logger.debug("Failed to fetch page: %s", url, exc_info=True)
        return None


def _extract_from_json_ld(html_source: str) -> str | None:
    """Extract article body from JSON-LD structured data.

    Many publishers embed full article text in <script type="application/ld+json">
    for SEO. This is the same data Google reads — publicly served structured data.
    """
    for match in _JSON_LD_RE.finditer(html_source):
        try:
            data = json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            continue

        # Handle both single objects and @graph arrays
        items: list[dict] = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            if "@graph" in data:
                graph = data["@graph"]
                items = graph if isinstance(graph, list) else []
            else:
                items = [data]

        for item in items:
            if not isinstance(item, dict):
                continue
            body = item.get("articleBody") or item.get("text")
            if not body or len(body) < 100:
                continue
            # Convert plain text to paragraph-wrapped HTML
            paragraphs = body.split("\n\n")
            if len(paragraphs) <= 1:
                paragraphs = body.split("\n")
            html_parts = [f"<p>{p.strip()}</p>" for p in paragraphs if p.strip()]
            if html_parts:
                return "\n".join(html_parts)

    return None


def _normalize_html(html: str) -> str:
    """Normalize extracted HTML for consistent EPUB output.

    Applied to ALL extraction paths (trafilatura, bot UA, JSON-LD) for
    consistent output. Rules applied sequentially from _NORMALIZE_RULES.
    """
    for pattern, replacement in _NORMALIZE_RULES:
        html = pattern.sub(replacement, html)
    html = _flatten_nested_figures(html)
    html = _EMPTY_OR_IMAGELESS_FIGURE_RE.sub("", html)
    return html.strip()


def _strip_duplicate_title(html: str, title: str) -> str:
    """Remove <h1>/<h2> from extracted HTML if it matches the article title.

    Scans ALL h1/h2 tags in the body (not just leading), removing any that
    fuzzy-match the title. This handles cases where a <figure> or other
    element precedes the title heading.
    """
    if not title or not html:
        return html

    # Normalize title for comparison (unescape HTML entities first —
    # feedparser may leave &#8217; etc. as literal strings)
    title_clean = re.sub(r"[^\w\s]", "", _html_mod.unescape(title).lower()).strip()
    if not title_clean:
        return html

    def _is_match(heading_html: str) -> bool:
        heading_text = re.sub(r"<[^>]+>", "", heading_html).strip()
        heading_clean = re.sub(
            r"[^\w\s]", "", _html_mod.unescape(heading_text).lower()
        ).strip()
        if not heading_clean:
            return False
        # Containment in both directions
        return heading_clean in title_clean or title_clean in heading_clean

    def _replace(match: re.Match) -> str:
        if _is_match(match.group(2)):
            return ""
        return match.group(0)

    return _ALL_HEADINGS_RE.sub(_replace, html)


def _downgrade_body_headings(html: str) -> str:
    """Downgrade all <h1> tags to <h2> in article body HTML.

    epub.py adds its own <h1> from Article.title, so any <h1> in the
    extracted body would create duplicate top-level headings.
    """
    html = re.sub(r"<h1\b", "<h2", html, flags=re.IGNORECASE)
    html = re.sub(r"</h1>", "</h2>", html, flags=re.IGNORECASE)
    return html


def _dedup_consecutive_paragraphs(html: str) -> str:
    """Remove consecutive duplicate block sequences.

    Detects repeated sequences of 1–4 block elements (p, h1–h6) with identical
    text content. Non-block elements (figures, divs) between blocks are skipped
    so that patterns like ``<h2>T</h2><p>S</p><figure/><h2>T</h2><p>S</p>``
    are caught (Verge subtitle duplication).

    Uses lxml for reliable DOM manipulation.
    """
    from lxml import html as lxml_html
    from lxml import etree

    doc = lxml_html.fragment_fromstring(html, create_parent="div")
    block_tags = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6"})

    # Collect block elements with their text
    blocks: list[tuple[str, object]] = []
    for child in doc:
        if child.tag in block_tags:
            text = (child.text_content() or "").strip()
            blocks.append((text, child))

    to_remove: list[object] = []
    i = 0
    while i < len(blocks):
        # Try sequence lengths 1–4 (longest first for greedy matching)
        matched = False
        for seq_len in range(min(4, (len(blocks) - i) // 2), 0, -1):
            seq_texts = [blocks[i + k][0] for k in range(seq_len)]
            next_texts = [blocks[i + seq_len + k][0] for k in range(seq_len)]
            if all(t for t in seq_texts) and seq_texts == next_texts:
                # Remove the duplicate (second occurrence)
                for k in range(seq_len):
                    to_remove.append(blocks[i + seq_len + k][1])
                i += seq_len * 2  # skip past both original + duplicate
                matched = True
                break
        if not matched:
            i += 1

    if not to_remove:
        return html
    for el in to_remove:
        el.getparent().remove(el)

    result = etree.tostring(doc, encoding="unicode", method="html")
    if result.startswith("<div>") and result.endswith("</div>"):
        result = result[5:-6]
    return result


def _get_feed_content(entry) -> str | None:
    """Extract content from the RSS feed entry itself (fallback)."""
    # Try content field first (often has full HTML)
    if entry.get("content"):
        for content in entry["content"]:
            if content.get("value"):
                return content["value"]

    # Try summary/description
    summary = entry.get("summary", "")
    if summary and len(summary) > 100:
        return summary

    return None


# --- Image recovery ---

# Regex to detect existing images in extracted HTML (img or TEI graphic tags)
_HAS_IMAGE_RE = re.compile(r"<(?:img|graphic)\b", re.IGNORECASE)

# Max images to recover from JSON data (prevents gallery floods)
_JSON_IMAGE_CAP = 5


def _extract_verge_images(raw_html: str) -> list[tuple[str, str, str]]:
    """Extract images from The Verge's __NEXT_DATA__ JSON.

    Returns list of (url, alt, caption) tuples.
    """
    m = re.search(
        r'<script\s+id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw_html, re.DOTALL
    )
    if not m:
        return []

    try:
        data = json.loads(m.group(1))
    except (json.JSONDecodeError, ValueError):
        return []

    images: list[tuple[str, str, str]] = []

    # Navigate to the article node
    try:
        responses = (
            data.get("props", {})
            .get("pageProps", {})
            .get("hydration", {})
            .get("responses", [])
        )
        if not responses:
            return []
        node = responses[0].get("data", {}).get("node", {})
    except (IndexError, AttributeError):
        return []

    # Hero image
    featured = node.get("featuredImage") or node.get("ledeMediaData") or {}
    img_data = featured.get("image", {})
    hero_url = img_data.get("originalUrl", "")
    if not hero_url:
        # Try thumbnail variants
        thumbs = img_data.get("thumbnails", {})
        for key in ("horizontal", "square", "social"):
            if key in thumbs:
                hero_url = thumbs[key].get("url", "")
                if hero_url:
                    break
    if hero_url:
        alt = img_data.get("alt", "")
        caption_data = featured.get("caption", {})
        caption = caption_data.get("plaintext", "") if isinstance(caption_data, dict) else ""
        images.append((hero_url, alt, caption))

    # Inline images from blocks
    for block in node.get("blocks", []):
        typename = block.get("__typename", "")
        if typename == "CoreImageBlockType":
            thumb = block.get("thumbnail", {})
            url = thumb.get("url", "")
            if url:
                alt = block.get("alt", "")
                cap_data = block.get("caption", {})
                cap = cap_data.get("plaintext", "") if isinstance(cap_data, dict) else ""
                images.append((url, alt, cap))
        elif typename == "CoreGalleryBlockType":
            for gi in block.get("images", []):
                gi_img = gi.get("image", {})
                thumbs = gi_img.get("thumbnails", {})
                url = thumbs.get("horizontal", {}).get("url", "")
                if url:
                    alt = gi.get("alt", "")
                    cap_data = gi.get("caption", {})
                    cap = cap_data.get("plaintext", "") if isinstance(cap_data, dict) else ""
                    images.append((url, alt, cap))

    return images[:_JSON_IMAGE_CAP]


def _extract_conde_nast_images(raw_html: str) -> list[tuple[str, str, str]]:
    """Extract images from Condé Nast's __PRELOADED_STATE__ JSON (Wired, New Yorker).

    Returns list of (url, alt, caption) tuples.
    """
    m = re.search(
        r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\});\s*(?:window\.|</script>)",
        raw_html,
        re.DOTALL,
    )
    if not m:
        return []

    try:
        data = json.loads(m.group(1))
    except (json.JSONDecodeError, ValueError):
        return []

    images: list[tuple[str, str, str]] = []

    article = data.get("transformed", {}).get("article", {})
    if not article:
        return []

    # Hero/lede image
    lede = article.get("headerProps", {}).get("lede", {})
    if lede and lede.get("contentType") == "photo":
        sources = lede.get("sources", {})
        # Pick a good resolution (xl > lg > md)
        for size_key in ("xl", "lg", "md"):
            src = sources.get(size_key, {})
            url = src.get("url", "")
            if url:
                alt = lede.get("altText", "")
                caption = lede.get("caption", "")
                credit = lede.get("credit", "")
                cap = caption or credit
                images.append((url, alt, cap))
                break

    # Inline images from JSONML body
    body = article.get("body", [])
    _walk_conde_nast_body(body, images)

    return images[:_JSON_IMAGE_CAP]


def _walk_conde_nast_body(
    elements: list, images: list[tuple[str, str, str]]
) -> None:
    """Recursively walk Condé Nast JSONML body to find inline-embed images."""
    if not isinstance(elements, list):
        return

    for el in elements:
        if not isinstance(el, list) or len(el) < 2:
            continue

        tag = el[0] if isinstance(el[0], str) else ""
        if tag == "inline-embed":
            attrs = el[1] if isinstance(el[1], dict) else {}
            props = attrs.get("props", {})
            image = props.get("image", {})
            if image and image.get("contentType") == "photo":
                sources = image.get("sources", {})
                for size_key in ("xl", "lg", "md"):
                    src = sources.get(size_key, {})
                    url = src.get("url", "")
                    if url:
                        alt = image.get("altText", "")
                        caption = props.get("dangerousCaption", "")
                        images.append((url, alt, caption))
                        break

            # Recurse into nested embeds (image groups)
            for child in el[2:]:
                if isinstance(child, list):
                    _walk_conde_nast_body([child], images)


# Domain → JSON image extractor mapping
_JSON_IMAGE_EXTRACTORS: dict[str, callable] = {
    "theverge.com": _extract_verge_images,
    "wired.com": _extract_conde_nast_images,
    "newyorker.com": _extract_conde_nast_images,
}


def _recover_images_from_json(raw_html: str, page_url: str) -> list[str]:
    """Try to recover images from embedded JSON data for supported domains.

    Returns a list of <img> tag strings, or empty list if not applicable.
    """
    if not page_url:
        return []

    domain = urlparse(page_url).netloc.replace("www.", "")
    extractor = None
    for d, fn in _JSON_IMAGE_EXTRACTORS.items():
        if d in domain:
            extractor = fn
            break

    if not extractor:
        return []

    try:
        images = extractor(raw_html)
    except Exception:
        logger.debug("JSON image extraction failed for %s", page_url)
        return []

    if not images:
        return []

    img_tags: list[str] = []
    seen: set[str] = set()
    for url, alt, caption in images:
        if not url or url in seen or _should_skip_image(url):
            continue
        seen.add(url)
        # Sanitize alt and pass editorial caption as title="..." for <figcaption>
        alt_esc = _html_mod.escape(alt or "", quote=True)
        if caption:
            cap_esc = _html_mod.escape(caption, quote=True)
            tag = f'<img src="{url}" alt="{alt_esc}" title="{cap_esc}"/>'
        else:
            tag = f'<img src="{url}" alt="{alt_esc}"/>'
        img_tags.append(tag)

    if img_tags:
        logger.debug("Recovered %d image(s) from JSON data for %s", len(img_tags), page_url)
    return img_tags


# Max images to recover from raw HTML containers (matches _JSON_IMAGE_CAP)
_HTML_IMAGE_RECOVERY_CAP = 5

# Max raw image download size (10 MB)
_MAX_IMAGE_BYTES = 10 * 1024 * 1024

_PICTURE_BLOCK_RE = re.compile(
    r"<picture\b[^>]*>(.*?)</picture>",
    re.IGNORECASE | re.DOTALL,
)
_SOURCE_TAG_RE = re.compile(r"<source\b[^>]*?/?>", re.IGNORECASE)


def _pick_best_srcset_url(srcset: str) -> str:
    """Pick the best e-reader resolution URL from an HTML srcset string.

    Handles CDN transform URLs containing commas (e.g. w_800,q_auto) by
    splitting only on comma-whitespace or comma before a new URL start.
    """
    if not srcset or not srcset.strip():
        return ""
    candidates: list[tuple[float, str]] = []
    for part in re.split(r",\s+(?=\S)|,(?=https?://|/|//)", srcset.strip()):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0].rstrip(",")
        if not url or url.lower().startswith("data:"):
            continue
        score = 1.0
        if len(tokens) >= 2:
            desc = tokens[1].lower()
            if desc.endswith("w"):
                try:
                    w = float(desc[:-1])
                    # Prefer ~600-1200w without pulling huge 4000w originals
                    score = w if w <= 1200 else 1200.0 + (1.0 / w)
                except ValueError:
                    pass
            elif desc.endswith("x"):
                try:
                    score = float(desc[:-1]) * 600.0
                except ValueError:
                    pass
        candidates.append((score, url))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _resolve_image_url(src: str, page_url: str = "") -> str:
    """Decode entities and resolve protocol-relative / relative image URLs."""
    if not src:
        return ""
    src = _html_mod.unescape(src.strip())
    if not src or src.lower().startswith(("data:", "javascript:", "blob:")):
        return ""
    if src.startswith("//"):
        if page_url:
            return urljoin(page_url, src)
        return "https:" + src
    if not src.startswith(("http://", "https://")):
        if page_url:
            return urljoin(page_url, src)
        return ""
    return src


def _extract_src_from_attrs(attrs: dict[str, str], page_url: str = "") -> str:
    """Extract and resolve the best image URL from tag attributes."""
    for key in ("data-src", "data-lazy-src", "data-original"):
        val = _resolve_image_url(attrs.get(key, ""), page_url)
        if val:
            return val
    for key in ("data-srcset",):
        picked = _pick_best_srcset_url(attrs.get(key, ""))
        val = _resolve_image_url(picked, page_url)
        if val:
            return val
    val = _resolve_image_url(attrs.get("src", ""), page_url)
    if val:
        return val
    picked = _pick_best_srcset_url(attrs.get("srcset", ""))
    return _resolve_image_url(picked, page_url)


def _unwrap_picture_tags(html: str) -> str:
    """Unwrap <picture> elements, promoting <source srcset> onto <img> if needed."""
    def _replace_picture(match: re.Match) -> str:
        inner = match.group(1)
        img_match = _IMG_TAG_RE.search(inner)
        if not img_match:
            # No <img> inside <picture>; try to build one from first <source>
            for src_match in _SOURCE_TAG_RE.finditer(inner):
                s_attrs = _parse_tag_attrs(src_match.group(0))
                best = _pick_best_srcset_url(
                    s_attrs.get("data-srcset") or s_attrs.get("srcset", "")
                )
                if best:
                    return f'<img src="{_html_mod.escape(best, quote=True)}" />'
            return ""
        img_tag = img_match.group(0)
        img_attrs = _parse_tag_attrs(img_tag)
        has_img_src = bool(
            img_attrs.get("data-src")
            or img_attrs.get("data-lazy-src")
            or img_attrs.get("data-original")
            or img_attrs.get("data-srcset")
            or img_attrs.get("srcset")
            or (
                img_attrs.get("src")
                and not img_attrs["src"].strip().lower().startswith("data:")
            )
        )
        if has_img_src:
            return img_tag
        # Promote <source> srcset onto <img> when <img> has missing/data: src
        for src_match in _SOURCE_TAG_RE.finditer(inner):
            s_attrs = _parse_tag_attrs(src_match.group(0))
            best = _pick_best_srcset_url(
                s_attrs.get("data-srcset") or s_attrs.get("srcset", "")
            )
            if best:
                alt = _html_mod.escape(img_attrs.get("alt", ""), quote=True)
                title = img_attrs.get("title", "")
                title_attr = (
                    f' title="{_html_mod.escape(title, quote=True)}"' if title else ""
                )
                return f'<img src="{_html_mod.escape(best, quote=True)}" alt="{alt}"{title_attr}/>'
        return img_tag

    return _PICTURE_BLOCK_RE.sub(_replace_picture, html)


def _recover_images_from_html(extracted: str, raw_html: str, page_url: str = "") -> str:
    """Recover images from raw HTML that trafilatura dropped.

    When trafilatura extracts text but misses images (common with <figure>
    elements outside its detected content boundary), parse the original HTML
    for images in content containers and inject them into the extracted content.

    Supports lazy attributes (data-src, data-lazy-src, data-original), srcset /
    data-srcset, <picture><source>, and protocol-relative/relative URLs via
    urljoin. Capped at 5 recovered images.
    """
    # Already has images — no recovery needed
    if _HAS_IMAGE_RE.search(extracted):
        return extracted

    # Try JSON-based extraction first (most precise, structured data)
    json_imgs = _recover_images_from_json(raw_html, page_url)
    if json_imgs:
        return "\n".join(json_imgs[:_HTML_IMAGE_RECOVERY_CAP]) + "\n" + extracted

    try:
        from lxml import html as lxml_html
        doc = lxml_html.fromstring(raw_html)
    except Exception:
        return extracted

    # Try domain-specific xpaths first (more precise, avoids carousel images)
    content_imgs: list = []
    if page_url:
        domain = urlparse(page_url).netloc.replace("www.", "")
        for d, xpaths in _DOMAIN_IMAGE_XPATHS.items():
            if d in domain:
                for xpath in xpaths:
                    found = doc.xpath(xpath)
                    if found:
                        content_imgs = found
                        break
                break

    # Fall back to generic content container xpaths
    if not content_imgs:
        for xpath in [
            "//article//img",
            "//main//img",
            '//*[@role="main"]//img',
            '//div[contains(@class,"article")]//img',
            '//div[contains(@class,"story")]//img',
            '//div[contains(@class,"post")]//img',
            "//figure//img",
        ]:
            found = doc.xpath(xpath)
            if found:
                content_imgs = found
                break

    if not content_imgs:
        return extracted

    # Deduplicate, filter, and collect valid image URLs (capped at 5)
    seen: set[str] = set()
    img_tags: list[str] = []
    for img in content_imgs:
        if len(img_tags) >= _HTML_IMAGE_RECOVERY_CAP:
            break

        img_attrs = {k.lower(): (v or "") for k, v in img.attrib.items()}
        src = _extract_src_from_attrs(img_attrs, page_url)

        # If inside <picture>, check sibling <source srcset|data-srcset> when <img> had none
        if not src:
            parent = img.getparent()
            if parent is not None and parent.tag == "picture":
                for source in parent.findall("source"):
                    picked = _pick_best_srcset_url(
                        source.get("data-srcset") or source.get("srcset") or ""
                    )
                    src = _resolve_image_url(picked, page_url)
                    if src:
                        break

        if not src or src in seen or _should_skip_image(src):
            continue
        seen.add(src)

        alt = _html_mod.escape(img.get("alt") or "", quote=True)
        title = img.get("title") or ""
        title_attr = f' title="{_html_mod.escape(title, quote=True)}"' if title else ""
        img_tags.append(f'<img src="{_html_mod.escape(src, quote=True)}" alt="{alt}"{title_attr}/>')

    if not img_tags:
        return extracted

    logger.debug("Recovered %d image(s) from raw HTML", len(img_tags))
    return "\n".join(img_tags) + "\n" + extracted


# --- Image processing pipeline ---


def _convert_graphics_to_imgs(html: str) -> str:
    """Convert TEI XML <graphic> tags to standard HTML <img> tags.

    trafilatura with output_format="html" and include_images=True emits
    <graphic src="..." alt="..."/> instead of <img> tags. These are invisible
    to e-readers, so we normalise them before the image pipeline runs.
    """
    return _GRAPHIC_TAG_RE.sub(r"<img\1/>", html)


def _clean_image_text(text: str) -> str:
    """Unescape and strip known junk/filename/placeholder image text."""
    cleaned = _html_mod.unescape(text or "").strip()
    if not cleaned:
        return ""
    if (
        _STOCK_ALT_RE.match(cleaned)
        or _FILENAME_ALT_RE.match(cleaned)
        or _JUNK_CAPTION_TEXT_RE.match(cleaned)
    ):
        return ""
    return cleaned


def _process_article_images(
    html: str,
    config: Config,
    cache: ContentCache | None = None,
    article_url: str = "",
) -> tuple[str, list[ArticleImage]]:
    """Download images from article HTML, optimize them, replace src with placeholders.

    Returns (rewritten_html, list_of_ArticleImage).
    Placeholder indices are always derived from len(images) right when appending
    so index desync is impossible. Cheap checks (cap, URL, dedup, UI icon drop)
    all run before downloading.
    """
    # Convert TEI XML <graphic> tags to <img> and unwrap <picture><source>
    html = _convert_graphics_to_imgs(html)
    html = _unwrap_picture_tags(html)

    max_images = getattr(config.newspaper, "image_max_per_article", 8)
    images: list[ArticleImage] = []
    seen_urls: set[str] = set()  # deduplicate identical images

    def _replace_img(match: re.Match) -> str:
        # Enforce per-article image cap BEFORE downloading
        if max_images > 0 and len(images) >= max_images:
            return ""

        tag = match.group(0)
        attrs = _parse_tag_attrs(tag)

        # Resolve image URL (supports lazy attrs, srcset, protocol-relative, relative)
        src = _extract_src_from_attrs(attrs, article_url)
        if not src or _should_skip_image(src):
            return ""

        # Skip duplicate images within the same article
        if src in seen_urls:
            return ""

        # Unescape raw alt/title and drop ONLY known UI icons / avatars BEFORE downloading
        raw_alt = _html_mod.unescape(attrs.get("alt", "")).strip()
        raw_title = _html_mod.unescape(attrs.get("title", "")).strip()
        if _should_drop_image_by_label(raw_title, raw_alt):
            logger.debug("Skipping UI icon / avatar image: %s", raw_title or raw_alt)
            return ""

        seen_urls.add(src)

        image_data = _download_image(src, cache=cache)
        if image_data is None:
            return ""

        optimized = optimize_image(
            image_data,
            max_width=config.newspaper.image_max_width,
            max_height=config.newspaper.image_max_height,
            quality=config.newspaper.image_quality,
            min_dimension=config.newspaper.image_min_dimension,
        )
        if optimized is None:
            return ""

        # Clean alt & editorial title (prefer title over alt for <figcaption>)
        alt = _clean_image_text(raw_alt)
        title = _clean_image_text(raw_title)
        caption = title or (alt if alt.lower() not in _GENERIC_ALT else "")

        # If caption/alt is junk (1-word label, ALL-CAPS, etc.), clear caption to ""
        # while KEEPING the photo!
        if caption and _is_junk_figcaption(caption, ""):
            caption = ""

        # Derive placeholder index strictly from len(images) right when appending
        idx = len(images)
        images.append(ArticleImage(data=optimized, alt=alt, caption=caption))

        placeholder = f"{IMG_PLACEHOLDER_PREFIX}{idx}__"
        alt_esc = _html_mod.escape(alt, quote=True)
        alt_attr = f' alt="{alt_esc}"' if alt else ""

        img_tag = f'<img src="{placeholder}"{alt_attr} />'
        if caption:
            cap_esc = _html_mod.escape(caption)
            return (
                f"<figure>{img_tag}"
                f"<figcaption>{cap_esc}</figcaption>"
                f"</figure>"
            )
        return f"<figure>{img_tag}</figure>"

    # Replace all <img> tags
    new_html = _IMG_TAG_RE.sub(_replace_img, html)

    # Flatten nested <figure> tags without duplicating <figcaption>
    new_html = _flatten_nested_figures(new_html)

    # Clean up empty <figure ...></figure> and orphaned image-less <figure><figcaption>...</figure>
    new_html = _EMPTY_OR_IMAGELESS_FIGURE_RE.sub("", new_html)

    return new_html, images


def _should_skip_image(url: str) -> bool:
    """Filter out ads, tracking pixels, icons, SVGs, favicons, and logos by URL."""
    parsed = urlparse(url)

    netloc = parsed.netloc.lower()
    for ad_domain in _AD_DOMAINS_FULL:
        if ad_domain in netloc:
            return True
    if netloc.startswith(_AD_SUBDOMAIN_PREFIXES):
        return True

    path_lower = parsed.path.lower()
    if path_lower.endswith((".svg", ".ico")):
        return True

    if _SKIP_PATTERNS.search(parsed.path):
        return True

    if any(
        seg in path_lower
        for seg in (
            "/ads/",
            "/ad/",
            "/tracking/",
            "/widgets/",
            "/social/",
            "/avatars/",
            "/avatar/",
            "/sprites/",
            "/icons/",
            "/badges/",
            "/buttons/",
        )
    ):
        return True

    return False


def _download_image(
    url: str, timeout: int = 10, cache: ContentCache | None = None
) -> bytes | None:
    """Download an image from a URL. Returns bytes or None on failure.

    Caps download size at 10 MB and rejects non-image Content-Types
    (such as text/html or image/svg+xml).
    """
    if not is_safe_url(url):
        return None

    # Check cache for previously downloaded image
    if cache:
        found, cached_data = cache.get_image(url)
        if found:
            return cached_data

    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": _PAPERBOY_USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ct = (
                resp.headers.get("Content-Type")
                if hasattr(resp, "headers") and resp.headers
                else None
            )
            if isinstance(ct, str) and ct.strip():
                mime = ct.split(";", 1)[0].strip().lower()
                if not mime.startswith("image/") or mime == "image/svg+xml":
                    logger.debug("Skipping non-image Content-Type %s for %s", mime, url)
                    if cache:
                        cache.set_image(url, None)
                    return None
            data = resp.read(_MAX_IMAGE_BYTES + 1)
            if len(data) > _MAX_IMAGE_BYTES:
                logger.debug("Skipping oversized image (>%d bytes): %s", _MAX_IMAGE_BYTES, url)
                if cache:
                    cache.set_image(url, None)
                return None
        if cache:
            cache.set_image(url, data)
        return data
    except Exception:
        logger.debug("Failed to download image: %s", url, exc_info=True)
        if cache:
            cache.set_image(url, None)
        return None


def optimize_image(
    image_data: bytes,
    max_width: int = 600,
    max_height: int = 900,
    quality: int = 72,
    min_dimension: int = 100,
) -> bytes | None:
    """Optimize an image for e-reader display.

    Applies EXIF orientation transpose, composites transparent modes onto white
    (255, 255, 255) before JPEG conversion, and performs a single-pass LANCZOS
    thumbnail resize. Returns None if too small or invalid.
    """
    try:
        img = Image.open(BytesIO(image_data))
        img = ImageOps.exif_transpose(img)
    except Exception:
        return None

    # Filter out tiny images (tracking pixels, icons, social buttons)
    if img.width < min_dimension or img.height < min_dimension:
        return None

    # Composite transparent modes onto white background before JPEG conversion
    if img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    ):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        img = background
    elif img.mode != "RGB":
        img = img.convert("RGB")

    # Single-pass aspect-preserving resize
    if img.width > max_width or img.height > max_height:
        img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

    # Save as optimized JPEG
    output = BytesIO()
    img.save(output, format="JPEG", quality=quality, optimize=True)
    return output.getvalue()
