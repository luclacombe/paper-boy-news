"""Tests for the structured web edition bundle generator."""

from __future__ import annotations

from datetime import date

from paper_boy.feeds import Article, ArticleImage, Section
from paper_boy.web_edition import WebEditionBundle, build_web_edition


class TestBuildWebEdition:
    def test_basic_structure_and_metadata(self, local_config, make_article):
        sections = [
            Section(
                name="The Guardian",
                category="World News",
                articles=[
                    make_article(
                        title="Summit Concludes",
                        url="https://www.theguardian.com/world/summit",
                        author="Jane Reporter",
                        date="2026-12-10T06:00:00Z",
                        html_content="<p>" + "word " * 250 + "</p>",
                    )
                ],
            ),
            Section(
                name="Ars Technica",
                category="Technology",
                articles=[
                    make_article(
                        title="RISC-V Laptops Arrive",
                        url="https://arstechnica.com/tech/riscv",
                        author="Alex Writer",
                        date="Thu, 10 Dec 2026 08:30:00 GMT",
                        html_content="<p>" + "chip " * 500 + "</p>",
                    )
                ],
            ),
        ]

        bundle = build_web_edition(sections, local_config, edition_date="2026-12-10")

        assert isinstance(bundle, WebEditionBundle)
        payload = bundle.content_json
        assert payload["version"] == 1
        assert payload["title"] == local_config.newspaper.title
        assert payload["editionDate"] == "2026-12-10"
        assert payload["generatedAt"].endswith("Z")
        assert payload["articleCount"] == 2
        assert payload["sourceCount"] == 2
        assert payload["totalReadMinutes"] == bundle.estimated_read_min
        assert bundle.estimated_read_min == 3  # 750 / 238 = 3.15 -> 3
        assert isinstance(payload["signOff"], str) and len(payload["signOff"]) > 5

        assert [c["name"] for c in payload["categories"]] == ["World News", "Technology"]
        art0 = payload["categories"][0]["sections"][0]["articles"][0]
        assert art0["id"] == "art-0"
        assert art0["title"] == "Summit Concludes"
        assert art0["author"] == "Jane Reporter"
        assert art0["published"] == "December 10, 2026"
        assert art0["url"] == "https://www.theguardian.com/world/summit"
        assert art0["domain"] == "theguardian.com"
        assert art0["wordCount"] == 250
        assert art0["readMinutes"] == 1

        art1 = payload["categories"][1]["sections"][0]["articles"][0]
        assert art1["id"] == "art-1"
        assert art1["domain"] == "arstechnica.com"
        assert art1["published"] == "December 10, 2026"
        assert art1["wordCount"] == 500
        assert art1["readMinutes"] == 2

        assert bundle.article_urls == [
            "https://www.theguardian.com/world/summit",
            "https://arstechnica.com/tech/riscv",
        ]

    def test_defaults_uncategorized_sections_to_news(self, local_config, make_article):
        sections = [
            Section(
                name="Independent Feed",
                category="",
                articles=[make_article(title="Story One")],
            )
        ]

        bundle = build_web_edition(sections, local_config, edition_date=date(2026, 12, 10))
        assert bundle.content_json["editionDate"] == "2026-12-10"
        assert bundle.content_json["categories"][0]["name"] == "News"

    def test_deduplicates_images_across_articles_by_sha256(self, local_config, make_article):
        shared_bytes = b"\xff\xd8\xff\xe0shared-jpeg-bytes"
        unique_bytes = b"\xff\xd8\xff\xe0unique-jpeg-bytes"

        sections = [
            Section(
                name="Photo Desk",
                category="World News",
                articles=[
                    make_article(
                        title="First",
                        url="https://example.com/1",
                        html_content=(
                            '<p>Intro</p>'
                            '<figure><img src="__paperboy_img_0__" alt="A"/></figure>'
                            '<figure><img src="__paperboy_img_1__" alt="B"/></figure>'
                        ),
                        images=[
                            ArticleImage(data=shared_bytes, alt="A"),
                            ArticleImage(data=unique_bytes, alt="B"),
                        ],
                    ),
                    make_article(
                        title="Second",
                        url="https://example.com/2",
                        html_content='<p>Body</p><img src="__paperboy_img_0__" alt="Same"/>',
                        images=[ArticleImage(data=shared_bytes, alt="Same")],
                    ),
                ],
            )
        ]

        bundle = build_web_edition(sections, local_config, edition_date="2026-12-10")

        assert len(bundle.images) == 2
        assert bundle.images[0] == ("img_000.jpg", shared_bytes)
        assert bundle.images[1] == ("img_001.jpg", unique_bytes)

        arts = bundle.content_json["categories"][0]["sections"][0]["articles"]
        assert "pb-img:img_000.jpg" in arts[0]["html"]
        assert "pb-img:img_001.jpg" in arts[0]["html"]
        assert "pb-img:img_000.jpg" in arts[1]["html"]
        assert "__paperboy_img_" not in arts[0]["html"]
        assert "__paperboy_img_" not in arts[1]["html"]

    def test_strips_dangling_unreplaced_image_placeholders(self, local_config, make_article):
        sections = [
            Section(
                name="News",
                category="World News",
                articles=[
                    make_article(
                        title="Broken Image Story",
                        html_content=(
                            '<p>Good text.</p>'
                            '<figure><img src="__paperboy_img_99__" alt="Missing"/></figure>'
                            '<p>More text.</p>'
                        ),
                        images=[],
                    )
                ],
            )
        ]

        bundle = build_web_edition(sections, local_config, edition_date="2026-12-10")
        html = bundle.content_json["categories"][0]["sections"][0]["articles"][0]["html"]
        assert "__paperboy_img_" not in html
        assert "<img" not in html
        assert "Good text." in html
        assert "More text." in html
        assert bundle.images == []

    def test_sanitizes_dangerous_html_and_rejects_unsafe_urls(
        self, local_config, make_article
    ):
        sections = [
            Section(
                name="Security Test",
                category="Technology",
                articles=[
                    make_article(
                        title="XSS Attempt",
                        url="javascript:alert(1)",
                        html_content=(
                            '<p onclick="alert(1)">Hello</p>'
                            '<script>alert("xss")</script>'
                            '<iframe src="https://evil.com"></iframe>'
                            '<a href="javascript:void(0)">Bad link</a>'
                            '<a href="https://safe.example.com/page">Good link</a>'
                        ),
                    )
                ],
            )
        ]

        bundle = build_web_edition(sections, local_config, edition_date="2026-12-10")
        art = bundle.content_json["categories"][0]["sections"][0]["articles"][0]

        assert "<script" not in art["html"].lower()
        assert "<iframe" not in art["html"].lower()
        assert "onclick" not in art["html"].lower()
        assert "javascript:" not in art["html"].lower()
        assert "https://safe.example.com/page" in art["html"]
        assert art["url"] == ""
        assert art["domain"] == ""
        assert bundle.article_urls == []

    def test_skips_empty_sections(self, local_config, make_article):
        sections = [
            Section(name="Empty Feed", category="Science", articles=[]),
            Section(
                name="Active Feed",
                category="Science",
                articles=[make_article(title="Real Story")],
            ),
        ]

        bundle = build_web_edition(sections, local_config, edition_date="2026-12-10")
        assert bundle.content_json["articleCount"] == 1
        assert bundle.content_json["sourceCount"] == 1
        assert len(bundle.content_json["categories"][0]["sections"]) == 1
