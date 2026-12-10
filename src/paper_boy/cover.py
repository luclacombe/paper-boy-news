"""Cover image generation for the newspaper EPUB."""

from __future__ import annotations

import html as _html_mod
import logging
import re
from datetime import date
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from paper_boy.feeds import Section

logger = logging.getLogger(__name__)

# Cover dimensions optimized for e-readers
COVER_WIDTH = 600
COVER_HEIGHT = 900

# Colors
BG_COLOR = "#FAFAF8"
TEXT_COLOR = "#1A1A1A"
ACCENT_COLOR = "#333333"
RULE_COLOR = "#888888"
MUTED_COLOR = "#555555"
SECTION_COLOR = "#888888"
LEAD_RULE_COLOR = "#C83232"  # Red accent for lead story rule

# Layout constants
MARGIN = 40
INNER_MARGIN = 50

# Bundled font path (Playfair Display, OFL-licensed variable font)
_BUNDLED_FONT = Path(__file__).parent / "fonts" / "PlayfairDisplay.ttf"

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(text: str) -> str:
    """Strip HTML tags, unescape HTML entities, and collapse whitespace."""
    if not text:
        return ""
    cleaned = _HTML_TAG_RE.sub("", text)
    cleaned = _html_mod.unescape(cleaned)
    return " ".join(cleaned.split())


def _load_font(
    size: int, weight: str = "Regular"
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the bundled Playfair Display font at the given size and weight.

    Falls back to system serif fonts, then to Pillow's built-in default.
    The bundled font is a variable-weight TTF supporting Regular through Black.
    """
    # Try bundled font first (works on all platforms including CI)
    if _BUNDLED_FONT.exists():
        try:
            font = ImageFont.truetype(str(_BUNDLED_FONT), size)
            try:
                font.set_variation_by_name(weight)
            except Exception:
                pass  # Older Pillow or non-variable font — use default weight
            return font
        except (OSError, IOError):
            pass

    # Fallback to system fonts
    system_fonts = [
        "/System/Library/Fonts/NewYork.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    ]
    for path in system_fonts:
        try:
            return ImageFont.truetype(path, size)
        except (OSError, IOError):
            continue

    logger.warning("No TrueType font found — cover will use bitmap fallback")
    return ImageFont.load_default()


def _draw_double_rule(
    draw: ImageDraw.ImageDraw, y: int, x_start: int, x_end: int
) -> int:
    """Draw a thick + thin double rule. Returns the y position after the rule."""
    draw.line([(x_start, y), (x_end, y)], fill=ACCENT_COLOR, width=3)
    draw.line([(x_start, y + 5), (x_end, y + 5)], fill=ACCENT_COLOR, width=1)
    return y + 10


def _draw_text_centered(
    draw: ImageDraw.ImageDraw,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: str,
) -> int:
    """Draw centered text. Returns the y position after the text."""
    bbox = draw.textbbox((0, 0), text, font=font)
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]
    x = (COVER_WIDTH - text_width) // 2
    draw.text((x, y), text, fill=fill, font=font)
    return y + text_height


def _truncate_line_to_width(
    draw: ImageDraw.ImageDraw,
    line: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> str:
    """Append '…' and trim words/characters until the line fits max_width."""
    ellipsis = "\u2026"
    candidate = line.rstrip(" ,;:-") + ellipsis
    if draw.textlength(candidate, font=font) <= max_width:
        return candidate

    # Drop trailing words first for clean breaks
    words = line.split()
    while len(words) > 1:
        words.pop()
        candidate = " ".join(words).rstrip(" ,;:-") + ellipsis
        if draw.textlength(candidate, font=font) <= max_width:
            return candidate

    # Single overly long word — trim characters
    base = words[0] if words else line
    while len(base) > 1:
        base = base[:-1]
        candidate = base.rstrip(" ,;:-") + ellipsis
        if draw.textlength(candidate, font=font) <= max_width:
            return candidate
    return ellipsis


def _wrap_text_pixels(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 3,
) -> list[str]:
    """Pixel-accurate word wrapping using draw.textlength() with '…' truncation."""
    cleaned = _clean_text(text)
    if not cleaned or max_lines <= 0:
        return []

    words = cleaned.split()
    lines: list[str] = []
    current = ""
    truncated = False

    for i, word in enumerate(words):
        if not current:
            if draw.textlength(word, font=font) <= max_width:
                current = word
            else:
                # Single word wider than max_width — truncate it on this line
                if len(lines) + 1 >= max_lines:
                    lines.append(_truncate_line_to_width(draw, word, font, max_width))
                    truncated = False  # already ellipsized
                    current = ""
                    break
                lines.append(_truncate_line_to_width(draw, word, font, max_width))
                current = ""
        else:
            candidate = f"{current} {word}"
            if draw.textlength(candidate, font=font) <= max_width:
                current = candidate
            else:
                lines.append(current)
                if len(lines) >= max_lines:
                    truncated = True
                    current = ""
                    break
                if draw.textlength(word, font=font) <= max_width:
                    current = word
                else:
                    if len(lines) + 1 >= max_lines:
                        lines.append(_truncate_line_to_width(draw, word, font, max_width))
                        current = ""
                        break
                    lines.append(_truncate_line_to_width(draw, word, font, max_width))
                    current = ""

    if current and len(lines) < max_lines:
        lines.append(current)
    elif current and len(lines) >= max_lines:
        truncated = True

    if truncated and lines:
        lines[-1] = _truncate_line_to_width(draw, lines[-1], font, max_width)

    return lines


def _wrap_and_draw(
    draw: ImageDraw.ImageDraw,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: str,
    max_width: int,
    max_lines: int = 3,
    line_spacing: int = 4,
    centered: bool = False,
) -> int:
    """Word-wrap text pixel-accurately to fit max_width and draw it."""
    lines = _wrap_text_pixels(draw, text, font, max_width, max_lines=max_lines)

    for line in lines:
        line_bbox = draw.textbbox((0, 0), line, font=font)
        line_height = line_bbox[3] - line_bbox[1]
        if centered:
            line_width = line_bbox[2] - line_bbox[0]
            x = (COVER_WIDTH - line_width) // 2
        else:
            x = INNER_MARGIN
        draw.text((x, y), line, fill=fill, font=font)
        y += line_height + line_spacing

    return y


def _measure_text_height(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 3,
    line_spacing: int = 4,
) -> int:
    """Measure the pixel-accurate height of wrapped text without drawing."""
    lines = _wrap_text_pixels(draw, text, font, max_width, max_lines=max_lines)
    total = 0
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        total += (bbox[3] - bbox[1]) + line_spacing
    return total


def generate_cover(
    title: str,
    sections: list[Section],
    issue_date: date | None = None,
) -> bytes:
    """Generate a newspaper-style cover image.

    Layout inspired by broadsheet front pages:
    - Double-rule masthead with title and date
    - Lead headline displayed prominently
    - Secondary headlines grouped by section
    - Thin rules between sections

    Returns JPEG bytes (600x900px).
    """
    if issue_date is None:
        issue_date = date.today()

    clean_title = _clean_text(title) or "Morning Digest"

    img = Image.new("RGB", (COVER_WIDTH, COVER_HEIGHT), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # Load fonts at different sizes and weights
    date_font = _load_font(14, "Regular")
    tagline_font = _load_font(11, "Regular")
    lead_font = _load_font(26, "Bold")
    headline_font = _load_font(15, "SemiBold")
    section_font = _load_font(10, "Medium")

    # Scale masthead font to fit within margins
    usable_masthead = COVER_WIDTH - 2 * MARGIN
    masthead_size = 46
    masthead_font = _load_font(masthead_size, "ExtraBold")
    title_w = draw.textlength(clean_title, font=masthead_font)
    while title_w > usable_masthead and masthead_size > 20:
        masthead_size -= 2
        masthead_font = _load_font(masthead_size, "ExtraBold")
        title_w = draw.textlength(clean_title, font=masthead_font)

    y = MARGIN

    # === Masthead ===

    # Top double rule
    y = _draw_double_rule(draw, y, MARGIN, COVER_WIDTH - MARGIN)
    y += 16

    # Newspaper title (centered, large)
    y = _draw_text_centered(draw, y, clean_title, masthead_font, TEXT_COLOR)
    y += 8

    # Date line (centered)
    date_str = issue_date.strftime("%A, %B %d, %Y")
    y = _draw_text_centered(draw, y, date_str, date_font, MUTED_COLOR)
    y += 4

    # Tagline
    y = _draw_text_centered(draw, y, "Your daily briefing", tagline_font, SECTION_COLOR)
    y += 10

    # Bottom double rule
    y = _draw_double_rule(draw, y, MARGIN, COVER_WIDTH - MARGIN)
    y += 20

    # === Headlines ===
    # Every source appears with at least one article. Remaining space is
    # filled round-robin so no single source dominates the cover.
    has_categories = any(
        s.category and s.category != "Custom" for s in sections if s.articles
    )

    # Build source groups preserving section/source order
    source_groups: list[tuple[str, str, list]] = []
    for section in sections:
        if not section.articles:
            continue
        cat = _clean_text(section.category) if has_categories and section.category else ""
        source_groups.append((cat, _clean_text(section.name), list(section.articles)))

    usable_width = COVER_WIDTH - 2 * INNER_MARGIN
    footer_y = COVER_HEIGHT - MARGIN
    # Strict footer collision guard: stay cleanly above the top footer rule (footer_y - 5)
    y_max = footer_y - 20

    if source_groups:
        lead_cat = source_groups[0][0]
        lead_src = source_groups[0][1]
        lead_article = source_groups[0][2][0]

        # --- Measure lead height to compute remaining budget ---
        lead_h = 16  # category/source label
        lead_h += _measure_text_height(
            draw, lead_article.title, lead_font, usable_width,
            max_lines=3, line_spacing=6,
        )
        lead_h += 8 + 16  # red rule + spacing
        y_after_lead = y + lead_h

        # Simulate secondary headline layout height for a given allocation
        def _sim_height(counts: list[int]) -> int:
            sy = y_after_lead
            pc, ps = lead_cat, lead_src
            for i, (ct, sr, arts) in enumerate(source_groups):
                start = 1 if i == 0 else 0
                for j in range(start, min(counts[i], len(arts))):
                    if ct and ct != pc:
                        sy += 22  # thin rule + category label
                    if sr != ps:
                        sy += 14  # source label
                    sy += _measure_text_height(
                        draw, arts[j].title, headline_font, usable_width,
                        max_lines=2, line_spacing=3,
                    )
                    sy += 6
                    pc, ps = ct, sr
            return sy

        # Phase 1: one article per source (all sources represented)
        per_source = [1] * len(source_groups)

        # Phase 2: round-robin extras while space permits
        if _sim_height(per_source) <= y_max:
            expanding = True
            while expanding:
                expanding = False
                for i in range(len(source_groups)):
                    if per_source[i] >= len(source_groups[i][2]):
                        continue
                    per_source[i] += 1
                    if _sim_height(per_source) > y_max:
                        per_source[i] -= 1
                    else:
                        expanding = True

        # Build flat article list in original section/source order
        all_articles: list[tuple[str, str, object]] = []
        for i, (cat, src, arts) in enumerate(source_groups):
            for art in arts[: per_source[i]]:
                all_articles.append((cat, src, art))

        # --- Render lead headline ---
        lead_label = (lead_cat or lead_src).upper()
        draw.text(
            (INNER_MARGIN, y), lead_label,
            fill=LEAD_RULE_COLOR, font=section_font,
        )
        y += 16

        y = _wrap_and_draw(
            draw, y, lead_article.title, lead_font, TEXT_COLOR,
            max_width=usable_width, max_lines=3, line_spacing=6,
        )
        y += 8

        draw.line(
            [(INNER_MARGIN, y), (INNER_MARGIN + 80, y)],
            fill=LEAD_RULE_COLOR, width=2,
        )
        y += 16

        # --- Render secondary headlines ---
        prev_cat = lead_cat
        prev_src = lead_src

        for cat, src, article in all_articles[1:]:
            # Pre-check full block height so no headline can collide with the footer
            block_h = 0
            if cat and cat != prev_cat:
                block_h += 22
            if src != prev_src:
                block_h += 14
            block_h += _measure_text_height(
                draw, article.title, headline_font, usable_width,
                max_lines=2, line_spacing=3,
            )
            block_h += 6
            if y + block_h > y_max:
                break

            # Category label when category changes
            if cat and cat != prev_cat:
                draw.line(
                    [(INNER_MARGIN, y), (COVER_WIDTH - INNER_MARGIN, y)],
                    fill="#DDDDDD", width=1,
                )
                y += 8
                draw.text(
                    (INNER_MARGIN, y), cat.upper(),
                    fill=LEAD_RULE_COLOR, font=section_font,
                )
                y += 14

            # Source label when source changes
            if src != prev_src:
                draw.text(
                    (INNER_MARGIN, y), src.upper(),
                    fill=SECTION_COLOR, font=section_font,
                )
                y += 14

            # Headline
            y = _wrap_and_draw(
                draw, y, article.title, headline_font, TEXT_COLOR,
                max_width=usable_width, max_lines=2, line_spacing=3,
            )
            y += 6

            prev_cat = cat
            prev_src = src

    # === Footer ===

    # Bottom double rule
    draw.line(
        [(MARGIN, footer_y - 5), (COVER_WIDTH - MARGIN, footer_y - 5)],
        fill=ACCENT_COLOR, width=1,
    )
    draw.line(
        [(MARGIN, footer_y), (COVER_WIDTH - MARGIN, footer_y)],
        fill=ACCENT_COLOR, width=3,
    )

    # Small logo centered in the space below the bottom rule
    logo_path = Path(__file__).parent / "assets" / "pb_logo.png"
    if logo_path.exists():
        try:
            logo = Image.open(logo_path).convert("RGBA")
            logo_size = 24
            logo.thumbnail((logo_size, logo_size), Image.Resampling.LANCZOS)
            # Center horizontally and vertically in remaining space below rule
            logo_x = (COVER_WIDTH - logo.width) // 2
            space_below_rule = COVER_HEIGHT - (footer_y + 3)  # 3 = thick rule height
            logo_y = footer_y + 3 + (space_below_rule - logo.height) // 2
            img.paste(logo, (logo_x, logo_y), logo)
        except Exception:
            pass  # Skip logo if anything goes wrong

    # Output as optimized JPEG
    output = BytesIO()
    img.save(output, format="JPEG", quality=82, optimize=True)
    return output.getvalue()
