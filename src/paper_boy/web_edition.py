"""Structured web edition bundle generator for the private expiring web reader."""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from paper_boy import filters as _filters
from paper_boy.config import Config
from paper_boy.epub import (
    _END_PAGE_SIGN_OFFS,
    _format_article_date,
    _group_sections_by_category,
)
from paper_boy.feeds import IMG_PLACEHOLDER_PREFIX, WORDS_PER_MINUTE, Section

_TAG_RE = re.compile(r"<[^>]+>")
_DANGLING_IMG_RE = re.compile(
    rf'<img\b[^>]*\bsrc\s*=\s*["\'][^"\']*{re.escape(IMG_PLACEHOLDER_PREFIX)}[^"\']*["\'][^>]*/?>',
    re.IGNORECASE,
)
_EMPTY_FIGURE_RE = re.compile(
    r"<figure\b[^>]*>\s*(?:<figcaption\b[^>]*>.*?</figcaption>\s*)?</figure>",
    re.IGNORECASE | re.DOTALL,
)

# Strict web-safe allowlist used only if paper_boy.filters.sanitize_html_for_web
# is not yet available (e.g. during isolated tests).
_WEB_SANITIZE_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "img", "figure", "figcaption",
    "a", "em", "strong", "b", "i", "u", "s", "del", "mark",
    "ul", "ol", "li",
    "blockquote", "q", "cite", "abbr",
    "pre", "code",
    "table", "caption", "thead", "tbody", "tfoot", "tr", "td", "th",
    "br", "hr",
    "span", "div", "small", "sub", "sup",
    "dl", "dt", "dd",
}

_WEB_SANITIZE_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
    "abbr": {"title"},
}


@dataclass
class WebEditionBundle:
    """Serialized web edition payload + deduplicated images ready for upload."""

    content_json: dict
    images: list[tuple[str, bytes]] = field(default_factory=list)
    article_urls: list[str] = field(default_factory=list)
    estimated_read_min: int = 0


def _sanitize_for_web(html: str) -> str:
    """Sanitize article HTML for rendering in a web browser."""
    if not html:
        return ""

    sanitize_fn = getattr(_filters, "sanitize_html_for_web", None)
    if callable(sanitize_fn):
        return sanitize_fn(html)

    try:
        import nh3
    except ImportError:
        return _filters.sanitize_html(html)

    return nh3.clean(
        html,
        tags=_WEB_SANITIZE_TAGS,
        attributes=_WEB_SANITIZE_ATTRIBUTES,
        url_schemes={"http", "https"},
        link_rel="noopener noreferrer",
    )


def _validate_http_url(url: str | None) -> tuple[str, str]:
    """Return (clean_url, domain) if URL is http(s) with a host, else ('', '')."""
    if not url or not isinstance(url, str):
        return "", ""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return "", ""
    domain = parsed.netloc.lower().removeprefix("www.")
    return cleaned, domain


def _strip_dangling_image_placeholders(html: str) -> str:
    """Remove any <img> tags still referencing unreplaced __paperboy_img_ keys."""
    if IMG_PLACEHOLDER_PREFIX not in html:
        return html
    cleaned = _DANGLING_IMG_RE.sub("", html)
    # Remove any <figure> that became image-less after stripping a broken placeholder
    cleaned = _EMPTY_FIGURE_RE.sub(
        lambda m: "" if "<img" not in m.group(0).lower() else m.group(0),
        cleaned,
    )
    return cleaned


def build_web_edition(
    sections: list[Section],
    config: Config,
    edition_date: str | date | None = None,
) -> WebEditionBundle:
    """Build a structured JSON + deduplicated image bundle for the web reader.

    Reuses EPUB category grouping order (defaulting uncategorized editions to
    "News"), sanitizes HTML strictly for web browsers, deduplicates images by
    SHA-256 into ``pb-img:img_NNN.jpg`` references, and strips any dangling
    image placeholders.
    """
    if edition_date is None:
        edition_date_str = date.today().isoformat()
    elif isinstance(edition_date, date):
        edition_date_str = edition_date.isoformat()
    else:
        edition_date_str = str(edition_date)

    category_groups = _group_sections_by_category(sections)

    images: list[tuple[str, bytes]] = []
    hash_to_filename: dict[str, str] = {}
    article_urls: list[str] = []
    seen_article_urls: set[str] = set()

    categories_payload: list[dict] = []
    article_counter = 0
    source_count = 0
    total_words = 0

    for raw_cat_name, cat_sections in category_groups:
        cat_name = raw_cat_name if raw_cat_name else "News"
        sections_payload: list[dict] = []

        for section in cat_sections:
            if not section.articles:
                continue

            source_count += 1
            articles_payload: list[dict] = []

            for article in section.articles:
                # 1. Sanitize BEFORE substituting pb-img: so URL scheme filtering
                # doesn't strip pb-img: placeholders while still allowing relative
                # __paperboy_img_N__ markers.
                safe_html = _sanitize_for_web(article.html_content or "")

                # 2. Deduplicate images across the whole edition by SHA-256 and
                # map __paperboy_img_N__ -> pb-img:img_NNN.jpg
                for img_idx, img in enumerate(article.images):
                    placeholder = f"{IMG_PLACEHOLDER_PREFIX}{img_idx}__"
                    if not img.data or placeholder not in safe_html:
                        continue
                    digest = hashlib.sha256(img.data).hexdigest()
                    filename = hash_to_filename.get(digest)
                    if filename is None:
                        filename = f"img_{len(images):03d}.jpg"
                        hash_to_filename[digest] = filename
                        images.append((filename, img.data))
                    safe_html = safe_html.replace(placeholder, f"pb-img:{filename}")

                # 3. Strip any dangling unreplaced image placeholder tags
                safe_html = _strip_dangling_image_placeholders(safe_html)

                # 4. Word count & reading time
                plain_text = _TAG_RE.sub(" ", safe_html)
                words = plain_text.split()
                word_count = len(words) if words else max(0, article.word_count)
                read_minutes = max(1, round(word_count / WORDS_PER_MINUTE))
                total_words += word_count

                # 5. Validate original URL & extract clean domain
                clean_url, domain = _validate_http_url(article.url)
                if clean_url and clean_url not in seen_article_urls:
                    seen_article_urls.add(clean_url)
                    article_urls.append(clean_url)

                published = (
                    _format_article_date(article.date)
                    if article.date
                    else None
                )
                author = article.author.strip() if article.author else None

                articles_payload.append(
                    {
                        "id": f"art-{article_counter}",
                        "title": article.title,
                        "author": author or None,
                        "published": published,
                        "url": clean_url,
                        "domain": domain,
                        "readMinutes": read_minutes,
                        "wordCount": word_count,
                        "html": safe_html,
                    }
                )
                article_counter += 1

            if articles_payload:
                sections_payload.append(
                    {
                        "name": section.name,
                        "articles": articles_payload,
                    }
                )

        if sections_payload:
            categories_payload.append(
                {
                    "name": cat_name,
                    "sections": sections_payload,
                }
            )

    estimated_read_min = (
        max(1, round(total_words / WORDS_PER_MINUTE)) if article_counter > 0 else 0
    )

    sign_off_line1, sign_off_line2 = random.choice(_END_PAGE_SIGN_OFFS)
    sign_off = f"{sign_off_line1} {sign_off_line2}"

    content_json = {
        "version": 1,
        "title": config.newspaper.title,
        "editionDate": edition_date_str,
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "articleCount": article_counter,
        "sourceCount": source_count,
        "totalReadMinutes": estimated_read_min,
        "signOff": sign_off,
        "categories": categories_payload,
    }

    return WebEditionBundle(
        content_json=content_json,
        images=images,
        article_urls=article_urls,
        estimated_read_min=estimated_read_min,
    )
