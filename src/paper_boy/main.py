"""Main orchestration — fetch, build, deliver."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import List

from paper_boy.cache import ContentCache
from paper_boy.config import Config
from paper_boy.delivery import deliver
from paper_boy.epub import build_epub
from paper_boy.feeds import FeedObservation, Section, fetch_feeds, get_feed_observations
from paper_boy.web_edition import WebEditionBundle, build_web_edition

logger = logging.getLogger(__name__)


class EmptyEditionError(RuntimeError):
    """All configured feeds returned zero usable articles for this edition.

    Raised by `build_newspaper` to distinguish "user's feeds were quiet"
    from a generic system failure. The build runner catches this
    separately and sends an explanatory empty-edition email instead of
    the failure email — empty isn't an outage, it's a content drought.

    Inherits from RuntimeError so callers with a broad `except RuntimeError`
    keep working unchanged.
    """

    def __init__(self, feed_names: List[str] | None = None):
        super().__init__("No articles were extracted from any feed")
        self.feed_names: List[str] = list(feed_names or [])


@dataclass
class BuildResult:
    """Result of a newspaper build, including the fetched content."""

    epub_path: Path | None
    sections: List[Section]
    total_articles: int
    feed_observations: List[FeedObservation] = field(default_factory=list)
    article_urls: List[str] = field(default_factory=list)
    web_edition: WebEditionBundle | None = None
    file_size_bytes: int = 0


def build_newspaper(
    config: Config,
    output_path: str | Path | None = None,
    issue_date: date | None = None,
    cache: ContentCache | None = None,
    *,
    exclude_urls: set[str] | None = None,
    build_epub_file: bool = True,
    build_web_bundle: bool = False,
) -> BuildResult:
    """Fetch feeds and build the newspaper EPUB and/or web edition bundle.

    Returns a BuildResult with the EPUB path (when built), fetched sections,
    collected article URLs, and optional WebEditionBundle.
    """
    if issue_date is None:
        issue_date = date.today()

    logger.info("Building %s for %s", config.newspaper.title, issue_date)

    # Fetch all feeds (only pass exclude_urls when provided so existing mocks
    # expecting fetch_feeds(config, cache=...) keep working cleanly)
    logger.info("Fetching %d feed(s)...", len(config.feeds))
    if exclude_urls is not None:
        sections = fetch_feeds(config, cache=cache, exclude_urls=exclude_urls)
    else:
        sections = fetch_feeds(config, cache=cache)

    total_articles = sum(len(s.articles) for s in sections)
    if total_articles == 0:
        raise EmptyEditionError(feed_names=[f.name for f in config.feeds])

    logger.info(
        "Extracted %d articles across %d sections",
        total_articles,
        len(sections),
    )

    # Collect unique article URLs in presentation order for cross-edition dedup
    article_urls: list[str] = []
    seen_urls: set[str] = set()
    for section in sections:
        for article in section.articles:
            if article.url and article.url not in seen_urls:
                seen_urls.add(article.url)
                article_urls.append(article.url)

    # Optional structured web reader bundle
    web_edition: WebEditionBundle | None = None
    if build_web_bundle:
        web_edition = build_web_edition(
            sections, config, edition_date=issue_date.isoformat()
        )
        logger.info(
            "Built web edition bundle (%d articles, %d images)",
            total_articles,
            len(web_edition.images),
        )

    # Optional EPUB generation
    epub_path: Path | None = None
    file_size_bytes = 0
    if build_epub_file:
        epub_path = build_epub(sections, config, issue_date, output_path)
        logger.info("Built EPUB: %s", epub_path)
        if epub_path is not None and epub_path.exists():
            file_size_bytes = epub_path.stat().st_size
    elif web_edition is not None:
        json_size = len(json.dumps(web_edition.content_json).encode("utf-8"))
        img_size = sum(len(data) for _, data in web_edition.images)
        file_size_bytes = json_size + img_size

    return BuildResult(
        epub_path=epub_path,
        sections=sections,
        total_articles=total_articles,
        feed_observations=get_feed_observations(),
        article_urls=article_urls,
        web_edition=web_edition,
        file_size_bytes=file_size_bytes,
    )


def build_and_deliver(
    config: Config,
    output_path: str | Path | None = None,
    issue_date: date | None = None,
    cache: ContentCache | None = None,
) -> BuildResult:
    """Build the newspaper and deliver it."""
    result = build_newspaper(config, output_path, issue_date, cache=cache)

    # Deliver
    deliver(
        result.epub_path, config,
        article_count=result.total_articles,
        source_count=len(result.sections),
    )

    return result
