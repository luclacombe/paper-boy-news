"""Tests for article image extraction, optimization, and EPUB embedding."""

import tempfile
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

from PIL import Image

from paper_boy.config import Config, DeliveryConfig, FeedConfig, NewspaperConfig
from paper_boy.epub import build_epub
from paper_boy.feeds import (
    IMG_PLACEHOLDER_PREFIX,
    Article,
    ArticleImage,
    Section,
    _convert_graphics_to_imgs,
    _process_article_images,
    _should_skip_image,
    optimize_image,
)


def _make_test_image(width: int = 400, height: int = 300, color: str = "red") -> bytes:
    """Create a test JPEG image of the given size."""
    img = Image.new("RGB", (width, height), color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_config(include_images: bool = True) -> Config:
    return Config(
        newspaper=NewspaperConfig(
            title="Test Digest",
            include_images=include_images,
            image_max_width=800,
            image_max_height=1200,
            image_quality=80,
            image_min_dimension=100,
        ),
        feeds=[FeedConfig(name="News", url="https://example.com/rss")],
        delivery=DeliveryConfig(method="local"),
    )


# --- optimize_image tests ---


class TestOptimizeImage:
    def test_returns_jpeg_bytes(self):
        raw = _make_test_image(400, 300)
        result = optimize_image(raw)
        assert result is not None
        img = Image.open(BytesIO(result))
        assert img.format == "JPEG"

    def test_resizes_wide_image(self):
        raw = _make_test_image(2000, 1000)
        result = optimize_image(raw, max_width=800)
        assert result is not None
        img = Image.open(BytesIO(result))
        assert img.width <= 800

    def test_resizes_tall_image(self):
        raw = _make_test_image(600, 3000)
        result = optimize_image(raw, max_height=1200)
        assert result is not None
        img = Image.open(BytesIO(result))
        assert img.height <= 1200

    def test_skips_tiny_image(self):
        raw = _make_test_image(50, 50)
        result = optimize_image(raw, min_dimension=100)
        assert result is None

    def test_converts_rgba_to_rgb(self):
        img = Image.new("RGBA", (200, 200), (255, 0, 0, 128))
        buf = BytesIO()
        img.save(buf, format="PNG")
        result = optimize_image(buf.getvalue())
        assert result is not None
        out = Image.open(BytesIO(result))
        assert out.mode == "RGB"

    def test_invalid_data_returns_none(self):
        result = optimize_image(b"not an image")
        assert result is None

    def test_preserves_small_image_dimensions(self):
        raw = _make_test_image(200, 150)
        result = optimize_image(raw, max_width=800)
        assert result is not None
        img = Image.open(BytesIO(result))
        assert img.width == 200
        assert img.height == 150

    def test_default_dimensions_600x900(self):
        raw = _make_test_image(1200, 800)
        result = optimize_image(raw)
        assert result is not None
        img = Image.open(BytesIO(result))
        assert img.width <= 600
        assert img.height <= 900

    def test_rgba_transparent_composited_onto_white(self):
        """Transparent RGBA pixels become white (255, 255, 255), not black."""
        img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        buf = BytesIO()
        img.save(buf, format="PNG")
        result = optimize_image(buf.getvalue())
        assert result is not None
        out = Image.open(BytesIO(result))
        assert out.mode == "RGB"
        r, g, b = out.getpixel((100, 100))
        assert (r, g, b) == (255, 255, 255)

    def test_palette_png_with_transparency_composited_onto_white(self):
        """Palette 'P' PNG with transparency info composites onto white."""
        img = Image.new("RGBA", (200, 200), (0, 0, 0, 0)).convert("P")
        buf = BytesIO()
        img.save(buf, format="PNG", transparency=0)
        result = optimize_image(buf.getvalue())
        assert result is not None
        out = Image.open(BytesIO(result))
        r, g, b = out.getpixel((100, 100))
        assert r >= 250 and g >= 250 and b >= 250

    def test_exif_transpose_applied(self):
        """Image with EXIF orientation=6 (90 deg CW) is transposed to portrait."""
        img = Image.new("RGB", (400, 200), "green")
        exif = img.getexif()
        exif[274] = 6  # Orientation: Rotate 90 CW -> 400x200 becomes 200x400
        buf = BytesIO()
        img.save(buf, format="JPEG", exif=exif.tobytes())
        result = optimize_image(buf.getvalue())
        assert result is not None
        out = Image.open(BytesIO(result))
        assert out.size == (200, 400)


# --- _should_skip_image tests ---


class TestShouldSkipImage:
    def test_skips_ad_domains(self):
        assert _should_skip_image("https://ads.example.com/img.jpg")
        assert _should_skip_image("https://www.doubleclick.net/pixel.gif")

    def test_skips_tracking_paths(self):
        assert _should_skip_image("https://example.com/ads/banner.jpg")
        assert _should_skip_image("https://example.com/tracking/pixel.gif")

    def test_skips_logo_patterns(self):
        assert _should_skip_image("https://example.com/images/logo.png")
        assert _should_skip_image("https://example.com/images/social-icon.png")

    def test_allows_normal_images(self):
        assert not _should_skip_image("https://example.com/photos/article-hero.jpg")
        assert not _should_skip_image("https://cdn.example.com/2026/03/protest.jpg")

    def test_delimiter_boundaries_do_not_falsely_skip_editorial_filenames(self):
        """road-trip.jpg, silicon-valley.jpg, avatar-movie.jpg, jenson-button.jpg must pass."""
        assert not _should_skip_image("https://cdn.example.com/photos/road-trip.jpg")
        assert not _should_skip_image("https://cdn.example.com/photos/silicon-valley.jpg")
        assert not _should_skip_image("https://cdn.example.com/photos/avatar-movie.jpg")
        assert not _should_skip_image("https://cdn.example.com/photos/jenson-button.jpg")

    def test_skips_svg_and_ico_extensions(self):
        assert _should_skip_image("https://cdn.example.com/diagram.svg")
        assert _should_skip_image("https://cdn.example.com/favicon.ico")
        assert _should_skip_image("https://cdn.example.com/images/author-avatar.png")
        assert _should_skip_image("https://cdn.example.com/images/share-button.png")


# --- _convert_graphics_to_imgs tests ---


class TestConvertGraphicsToImgs:
    def test_converts_self_closing_graphic(self):
        html = '<graphic src="https://ichef.bbci.co.uk/news/480/photo.jpg" alt="A protest"/>'
        result = _convert_graphics_to_imgs(html)
        assert "<graphic" not in result
        assert '<img src="https://ichef.bbci.co.uk/news/480/photo.jpg" alt="A protest"/>' in result

    def test_converts_non_self_closing_graphic(self):
        html = '<graphic src="https://example.com/img.jpg" alt="desc">'
        result = _convert_graphics_to_imgs(html)
        assert "<graphic" not in result
        assert '<img src="https://example.com/img.jpg" alt="desc"/>' in result

    def test_preserves_existing_img_tags(self):
        html = '<img src="https://example.com/photo.jpg" alt="ok" />'
        result = _convert_graphics_to_imgs(html)
        assert result == html

    def test_handles_mixed_img_and_graphic(self):
        html = (
            '<img src="https://a.com/1.jpg" />'
            '<graphic src="https://b.com/2.jpg" alt="two"/>'
            '<img src="https://c.com/3.jpg" />'
        )
        result = _convert_graphics_to_imgs(html)
        assert "<graphic" not in result
        assert 'src="https://a.com/1.jpg"' in result
        assert 'src="https://b.com/2.jpg"' in result
        assert 'src="https://c.com/3.jpg"' in result

    def test_graphic_with_no_attributes(self):
        html = "<graphic/>"
        result = _convert_graphics_to_imgs(html)
        assert result == "<img/>"

    def test_multiple_graphics(self):
        html = (
            '<p>Text</p><graphic src="https://x.com/1.jpg" alt="one"/>'
            '<p>More</p><graphic src="https://x.com/2.jpg" alt="two"/>'
        )
        result = _convert_graphics_to_imgs(html)
        assert result.count("<img") == 2
        assert "<graphic" not in result

    def test_case_insensitive(self):
        html = '<GRAPHIC src="https://example.com/img.jpg" ALT="test"/>'
        result = _convert_graphics_to_imgs(html)
        assert "<GRAPHIC" not in result
        assert "<img" in result

    def test_no_graphics_returns_unchanged(self):
        html = "<p>No images here at all.</p>"
        result = _convert_graphics_to_imgs(html)
        assert result == html


# --- _process_article_images tests ---


class TestProcessArticleImages:
    def test_replaces_img_src_with_placeholder(self):
        # We can't download real images in tests, but we can test the
        # filtering and structural behavior. Test with HTML that has
        # no downloadable images — they get removed.
        html = '<p>Text</p><img src="https://ads.example.com/pixel.gif" /><p>More</p>'
        config = _make_config()
        new_html, images = _process_article_images(html, config)
        assert len(images) == 0
        assert "ads.example.com" not in new_html

    def test_removes_filtered_images(self):
        html = '<p>Hello</p><img src="https://example.com/logo.png" alt="Logo" />'
        config = _make_config()
        new_html, images = _process_article_images(html, config)
        assert len(images) == 0
        assert "<img" not in new_html

    def test_converts_graphic_tags_before_processing(self):
        """<graphic> tags from trafilatura are converted then processed like <img>."""
        # Use an ad-domain URL so the image gets filtered (no download needed)
        html = '<p>Text</p><graphic src="https://ads.example.com/pixel.gif" alt="ad"/><p>More</p>'
        config = _make_config()
        new_html, images = _process_article_images(html, config)
        assert "<graphic" not in new_html
        assert len(images) == 0

    def test_graphic_with_normal_url_gets_download_attempt(self):
        """<graphic> with a non-filtered URL triggers the download path."""
        from unittest.mock import patch

        html = '<graphic src="https://cdn.example.com/photos/hero.jpg" alt="Hero"/>'
        config = _make_config()

        # Mock _download_image to return None (simulates download failure)
        with patch("paper_boy.feeds._download_image", return_value=None):
            new_html, images = _process_article_images(html, config)

        # graphic tag should be gone (converted to img, then removed since download failed)
        assert "<graphic" not in new_html
        assert len(images) == 0

    def test_placeholder_indices_stay_in_sync_when_images_skipped(self):
        """Placeholder indices always match len(images) with no gaps or desync."""
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "blue")
        html = (
            '<img src="https://cdn.example.com/1.jpg" alt="Share"/>'  # dropped UI icon
            '<img src="https://cdn.example.com/2.jpg" alt="First real photo"/>'
            '<img src="https://cdn.example.com/3.jpg" alt="Broken download"/>'
            '<img src="https://cdn.example.com/4.jpg" alt="Second real photo"/>'
        )

        def _fake_dl(url, **kw):
            if "3.jpg" in url:
                return None
            return valid_jpg

        config = _make_config()
        with patch("paper_boy.feeds._download_image", side_effect=_fake_dl) as mock_dl:
            new_html, images = _process_article_images(html, config)

        # UI icon 'Share' was dropped BEFORE downloading!
        called_urls = [c[0][0] for c in mock_dl.call_args_list]
        assert "https://cdn.example.com/1.jpg" not in called_urls
        assert len(images) == 2
        assert f"{IMG_PLACEHOLDER_PREFIX}0__" in new_html
        assert f"{IMG_PLACEHOLDER_PREFIX}1__" in new_html
        assert f"{IMG_PLACEHOLDER_PREFIX}2__" not in new_html

    def test_attr_re_preserves_apostrophe_in_double_quoted_alt(self):
        """alt="Biden's speech at summit" is NOT truncated at the apostrophe."""
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "purple")
        html = '<img src="https://cdn.example.com/a.jpg" alt="Biden\'s speech at summit"/>'
        config = _make_config()
        with patch("paper_boy.feeds._download_image", return_value=valid_jpg):
            new_html, images = _process_article_images(html, config)

        assert len(images) == 1
        assert images[0].alt == "Biden's speech at summit"
        assert "Biden&#x27;s speech at summit" in new_html or "Biden's speech at summit" in new_html

    def test_one_word_alt_keeps_photo_and_clears_caption(self):
        """1-word alt text clears caption to '' while keeping the photo; UI icon drops image."""
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "orange")
        html = (
            '<img src="https://cdn.example.com/cuba.jpg" alt="Cuba"/>'
            '<img src="https://cdn.example.com/avatar.jpg" alt="Jane Doe\'s avatar"/>'
            '<img src="https://cdn.example.com/cms.jpg" alt="Image may contain two people smiling"/>'
            '<img src="https://cdn.example.com/stock.jpg" alt="Shutterstock ID 99887766"/>'
            '<img src="https://cdn.example.com/file.jpg" alt="my hero photo.jpg"/>'
        )
        config = _make_config()
        with patch("paper_boy.feeds._download_image", return_value=valid_jpg):
            new_html, images = _process_article_images(html, config)

        # 4 photos kept (avatar dropped), all 4 junk captions cleared to ""
        assert len(images) == 4
        assert all(img.caption == "" for img in images)
        assert "<figcaption>" not in new_html

    def test_resolves_protocol_relative_and_relative_urls_via_urljoin(self):
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "teal")
        html = (
            '<img src="//media.nature.com/lw767/photo.jpg" alt="Nature study diagram"/>'
            '<img src="images/local-chart.jpg" alt="Local chart caption"/>'
        )
        downloaded: list[str] = []

        def _fake_dl(url, **kw):
            downloaded.append(url)
            return valid_jpg

        config = _make_config()
        with patch("paper_boy.feeds._download_image", side_effect=_fake_dl):
            _, images = _process_article_images(
                html, config, article_url="https://www.nature.com/articles/d41586-026-001"
            )

        assert len(images) == 2
        assert "https://media.nature.com/lw767/photo.jpg" in downloaded
        assert "https://www.nature.com/articles/images/local-chart.jpg" in downloaded

    def test_enforces_image_max_per_article_before_downloading(self):
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "cyan")
        html = "".join(
            f'<img src="https://cdn.example.com/pic{i}.jpg" alt="Photo number {i}"/>'
            for i in range(12)
        )
        config = _make_config()
        config.newspaper.image_max_per_article = 3
        with patch("paper_boy.feeds._download_image", return_value=valid_jpg) as mock_dl:
            _, images = _process_article_images(html, config)

        assert len(images) == 3
        assert mock_dl.call_count == 3

    def test_supports_srcset_lazy_attrs_and_picture_source(self):
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "yellow")
        html = (
            '<img data-lazy-src="https://cdn.example.com/lazy1.jpg" alt="Lazy one"/>'
            '<img data-original="https://cdn.example.com/orig2.jpg" alt="Orig two"/>'
            '<img srcset="https://cdn.example.com/w_400,q_auto/s.jpg 400w, https://cdn.example.com/w_1000,q_auto/l.jpg 1000w" alt="Srcset three"/>'
            '<picture><source srcset="https://cdn.example.com/pic4.jpg 800w"/><img src="data:image/gif;base64,R0lGOD" alt="Picture four"/></picture>'
        )
        downloaded: list[str] = []

        def _fake_dl(url, **kw):
            downloaded.append(url)
            return valid_jpg

        config = _make_config()
        with patch("paper_boy.feeds._download_image", side_effect=_fake_dl):
            _, images = _process_article_images(html, config)

        assert len(images) == 4
        assert "https://cdn.example.com/lazy1.jpg" in downloaded
        assert "https://cdn.example.com/orig2.jpg" in downloaded
        assert "https://cdn.example.com/w_1000,q_auto/l.jpg" in downloaded
        assert "https://cdn.example.com/pic4.jpg" in downloaded

    def test_strips_orphan_imageless_figure_and_dedups_nested_figcaption(self):
        from unittest.mock import patch

        valid_jpg = _make_test_image(300, 200, "pink")
        html = (
            '<figure class="lead"><img src="https://cdn.example.com/good.jpg" alt="Alt text here"/>'
            "<figcaption>Editorial caption from source</figcaption></figure>"
            '<figure class="broken"><img src="https://ads.example.com/ad.gif"/>'
            "<figcaption>Orphan caption</figcaption></figure>"
        )
        config = _make_config()
        with patch("paper_boy.feeds._download_image", return_value=valid_jpg):
            new_html, images = _process_article_images(html, config)

        assert len(images) == 1
        assert new_html.count("<figcaption>") == 1
        assert "Editorial caption from source" in new_html
        assert "Orphan caption" not in new_html
        assert '<figure class="broken">' not in new_html

    def test_download_image_rejects_non_image_content_type_and_oversized(self):
        from unittest.mock import MagicMock, patch
        from paper_boy.feeds import _download_image

        # Non-image Content-Type (text/html)
        resp_html = MagicMock()
        resp_html.headers = {"Content-Type": "text/html; charset=utf-8"}
        resp_html.read.return_value = b"<html>404</html>"
        resp_html.__enter__ = MagicMock(return_value=resp_html)
        resp_html.__exit__ = MagicMock(return_value=False)

        with patch("paper_boy.feeds.urllib.request.urlopen", return_value=resp_html):
            assert _download_image("https://example.com/not-an-img.jpg") is None

        # SVG Content-Type
        resp_svg = MagicMock()
        resp_svg.headers = {"Content-Type": "image/svg+xml"}
        resp_svg.read.return_value = b"<svg></svg>"
        resp_svg.__enter__ = MagicMock(return_value=resp_svg)
        resp_svg.__exit__ = MagicMock(return_value=False)

        with patch("paper_boy.feeds.urllib.request.urlopen", return_value=resp_svg):
            assert _download_image("https://example.com/vector.png") is None

        # Oversized (> 10 MB)
        resp_big = MagicMock()
        resp_big.headers = {"Content-Type": "image/jpeg"}
        resp_big.read.return_value = b"x" * (10 * 1024 * 1024 + 1)
        resp_big.__enter__ = MagicMock(return_value=resp_big)
        resp_big.__exit__ = MagicMock(return_value=False)

        with patch("paper_boy.feeds.urllib.request.urlopen", return_value=resp_big):
            assert _download_image("https://example.com/huge.jpg") is None


# --- EPUB with embedded images tests ---


def _make_sections_with_images():
    """Create test sections with pre-built ArticleImage objects."""
    img_data = _make_test_image(400, 300, "blue")
    return [
        Section(
            name="World",
            articles=[
                Article(
                    title="Article With Image",
                    url="https://example.com/1",
                    author="Alice",
                    html_content=(
                        "<p>Before image.</p>"
                        f'<figure><img src="{IMG_PLACEHOLDER_PREFIX}0__" '
                        'alt="Protest photo" />'
                        "<figcaption>Protesters in London</figcaption></figure>"
                        "<p>After image.</p>"
                    ),
                    images=[
                        ArticleImage(
                            data=img_data,
                            alt="Protest photo",
                            caption="Protesters in London",
                        ),
                    ],
                ),
                Article(
                    title="Article Without Image",
                    url="https://example.com/2",
                    html_content="<p>No images here.</p>",
                ),
            ],
        ),
    ]


def test_epub_contains_embedded_images():
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir) / "test.epub"
        sections = _make_sections_with_images()
        build_epub(sections, _make_config(), date(2026, 3, 1), output)

        with zipfile.ZipFile(output) as z:
            names = z.namelist()
            image_files = [n for n in names if n.startswith("EPUB/images/article_")]
            assert len(image_files) == 1
            assert any("article_001_01.jpg" in n for n in image_files)


def test_epub_image_is_valid_jpeg():
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir) / "test.epub"
        sections = _make_sections_with_images()
        build_epub(sections, _make_config(), date(2026, 3, 1), output)

        with zipfile.ZipFile(output) as z:
            image_files = [n for n in z.namelist() if "article_001_01.jpg" in n]
            assert image_files
            img_data = z.read(image_files[0])
            img = Image.open(BytesIO(img_data))
            assert img.format == "JPEG"


def test_epub_article_html_references_image():
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir) / "test.epub"
        sections = _make_sections_with_images()
        build_epub(sections, _make_config(), date(2026, 3, 1), output)

        with zipfile.ZipFile(output) as z:
            article_files = [n for n in z.namelist() if "article_001.xhtml" in n]
            assert article_files
            html = z.read(article_files[0]).decode("utf-8")
            # Placeholder should be replaced with actual filename
            assert IMG_PLACEHOLDER_PREFIX not in html
            assert "images/article_001_01.jpg" in html
            assert "<figcaption>Protesters in London</figcaption>" in html


def test_epub_without_images_still_works():
    """Articles with no images should build normally."""
    sections = [
        Section(
            name="Tech",
            articles=[
                Article(
                    title="Plain Article",
                    url="https://example.com/1",
                    html_content="<p>Just text.</p>",
                ),
            ],
        ),
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir) / "test.epub"
        build_epub(sections, _make_config(), date(2026, 3, 1), output)
        assert output.exists()
        with zipfile.ZipFile(output) as z:
            image_files = [n for n in z.namelist() if n.startswith("EPUB/images/article_")]
            assert len(image_files) == 0


def test_epub_multiple_images_per_article():
    """Multiple images in a single article are all embedded."""
    img1 = _make_test_image(300, 200, "red")
    img2 = _make_test_image(500, 400, "green")

    sections = [
        Section(
            name="News",
            articles=[
                Article(
                    title="Multi-Image Article",
                    url="https://example.com/1",
                    html_content=(
                        f'<figure><img src="{IMG_PLACEHOLDER_PREFIX}0__" alt="First" /></figure>'
                        "<p>Some text between images.</p>"
                        f'<figure><img src="{IMG_PLACEHOLDER_PREFIX}1__" alt="Second" /></figure>'
                    ),
                    images=[
                        ArticleImage(data=img1, alt="First", caption=""),
                        ArticleImage(data=img2, alt="Second", caption=""),
                    ],
                ),
            ],
        ),
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir) / "test.epub"
        build_epub(sections, _make_config(), date(2026, 3, 1), output)

        with zipfile.ZipFile(output) as z:
            names = z.namelist()
            article_images = [n for n in names if n.startswith("EPUB/images/article_")]
            assert len(article_images) == 2
            assert any("article_001_01.jpg" in n for n in article_images)
            assert any("article_001_02.jpg" in n for n in article_images)
