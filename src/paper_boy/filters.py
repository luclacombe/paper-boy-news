"""Post-extraction content filters for article quality control.

General-purpose filters that operate on extracted HTML:
- strip_junk(): removes boilerplate elements (ads, social, newsletters)
- strip_section_junk(): removes multi-element junk sections (heading + list/content)
- strip_trailing_junk(): removes trailing metadata (wire bylines, editorial credits)
- strip_lede_dupe(): removes duplicate lede paragraphs repeating opening <em>
- strip_figcaption_paragraph_dupe(): removes <p> duplicating preceding <figcaption>
- detect_paywall(): detects paywalled/truncated articles
- check_quality(): enforces minimum quality standards
- sanitize_html(): sanitizes HTML for EPUB output
- sanitize_html_for_web(): strict HTML sanitization for web reader output
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re

# --- Shared text helpers ---

_SCRIPT_STYLE_RE = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
    re.IGNORECASE | re.DOTALL,
)

# Strip HTML tags for text-only comparison
_TAG_RE = re.compile(r"<[^>]+>")


def _normalize_quotes(text: str) -> str:
    """Normalize smart/curly quotes to ASCII equivalents for matching."""
    return (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


def _norm_ws_quotes(text: str) -> str:
    """Collapse whitespace (including &nbsp; / \\xa0) and normalize quotes."""
    return _normalize_quotes(" ".join(text.split()))


def _is_attached(el, root) -> bool:
    """Return True if el is still attached inside root."""
    cur = el
    while cur is not None:
        if cur is root:
            return True
        cur = cur.getparent()
    return False


def _remove_el_preserving_tail(el) -> None:
    """Remove an lxml element without losing its trailing text (.tail)."""
    parent = el.getparent()
    if parent is None:
        return
    tail = el.tail
    if tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
    parent.remove(el)


# --- Junk stripping ---

# Grouped junk patterns — each group has a category comment.
# Matched against normalized (collapsed-whitespace, ASCII-quote) text.
# All wildcards are bounded where necessary to avoid ReDoS backtracking.
_JUNK_PATTERN_GROUPS: list[list[str]] = [
    # --- Generic boilerplate ---
    [
        r"advertisement",
        r"share\s+this\s+article",
        r"share\s+on\s+\w+",
        r"related\s+articles?",
        # "Read more:" alone, or an inline related link ("Read more: <title of
        # another article>", The Conversation). Capped length so a long
        # paragraph that happens to open with "Read more:" is kept.
        r"read\s+more\s*:.{0,250}",
        # Short "See also:" / "Related:" links
        r"(?:see\s+also|related)\s*:\s*.{1,200}",
        # Standalone "Watch:" teasers (short < 180 chars)
        r"watch\s*:\s*.{1,170}",
        # "More from <brand/section>" — bounded and rejects full sentences ending in .!?
        r"more\s+from\b(?:(?![.!?](?:\s|$)).){0,60}",
        r"you\s+may\s+also\s+be\s+interested\s+in",
        r"partner\s+content\s+from\b.{0,200}",  # Eater sponsored content label
        r"this\s+(?:post|article|story|content)\s+(?:is\s+part\s+of\s+a\s+paid\s+partnership|was\s+created\s+in\s+partnership|is\s+sponsored\s+by)\b.{0,200}",
        r"eater's\s+editorial\s+(?:team|staff)\s+was\s+not\s+involved\b.{0,200}",
        r"explore\s+more\s+topics",  # The Atlantic standalone topic link block
    ],
    # --- Social / follow CTAs ---
    [
        r"follow\s+us\s+on\s+\w+.*",
        r"follow\s+(?:him|her|them|[\w.'-]+\s+[\w.'-]+)\s+on\s+(?:x|twitter|bluesky|instagram|linkedin|threads)\b.{0,120}",
        r"(?:bluesky|x|twitter|instagram|threads)\s*:\s*@?\S.{0,100}",
        r"go\s+to\s+bbc\w*\.com\s+for\s+more\b.*",
    ],
    # --- Newsletter / subscription CTAs ---
    [
        r"sign\s+up\s+(?:for|to)\b.*",
        r"subscribe\s+to\s+our\s+newsletter",
        r"you\s+are\s+now\s+subscribed",
        r"your\s+newsletter\s+sign.up\s+was\s+successful",
        r"want\s+to\s+add\s+more\s+newsletters\??",
        r"enjoying\s+our\s+latest\s+content\b.*",
        r"access\s+the\s+most\s+recent\s+journalism\b.*",
        r"explore\s+the\s+latest\s+features\b.*",
        r"thank\s+you\s+for\s+visiting\s+nature\.com\b.*",
        r"we'd\s+love\s+to\s+hear\s+from\s+you\b.*",  # SciAm email CTA
        r"marketing\s+brew\s+informs\s+marketing\s+pros\b.*",  # Morning Brew newsletter CTA
    ],
    # --- Wired / Space.com / ScienceDaily / Nature ---
    [
        r"power\s+up\s+with\s+unlimited\s+access\b.*",
        r"breaking\s+space\s+news\b.*",
        r"story\s+source:",
        r"cite\s+this\s+page:",
        r"doi\s*:\s*(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+",  # Nature DOI line
    ],
    # --- Fox News CTAs & sports-betting affiliate disclosures ---
    [
        r"click\s+here\s+to\s+(?:download|sign\s+up|get)\b.*",
        r"click\s+here\s+for\s+more\b.*",
        r"like\s+what\s+you're\s+reading\??\s*click\s+here\b.*",
        r"follow\s+fox\s+news\b.*",
        # App/podcast CTAs that don't start with "click here":
        # "OUTKICK IS NOW AVAILABLE ON THE FOX NEWS APP: CLICK HERE TO DOWNLOAD"
        r"outkick\s+is\s+now\s+(?:available\s+)?on\s+the\s+fox\s+(?:news\s+)?app\b.*",
        r".{0,120}:\s*click\s+here\s+to\s+(?:download|get|sign\s+up|subscribe)\b.*",
        r"get\s+fox\s+business\s+on\s+the\s+go\b.*",
        r".{0,150}\bdownload\s+(?:his|her|their|our)\s+daily\s+podcast\s+now!?",
        r"(?:must\s+be\s+21\+[\s.,]*)?(?:if\s+you\s+or\s+someone\s+you\s+know\s+has\s+a\s+)?gambling\s+problem\??\s*call\b.{0,250}",
        r".{0,120}\b(?:fox\s+news|outkick|espn)\b.{0,80}\b(?:gambling\s+problem|affiliate\s+(?:commission|links?)|sportsbook|betting\s+odds)\b.{0,200}",
        r"this\s+(?:story|article|post)\s+contains\s+affiliate\s+links\b.{0,200}",
    ],
    # --- Guardian inline markers / footers ---
    [
        r"(?:skip\s+past|after)\s+newsletter\s+promotion",  # leftover newsletter embed marker
        r"do\s+you\s+have\s+an\s+opinion\s+on\s+the\s+issues\s+raised\s+in\s+this\s+article\b.{0,220}letters\s+section\b.{0,80}",
    ],
    # --- Source-specific boilerplate preambles ---
    [
        r"agenda[- ]setting\s+intelligence,?\s+analysis\s+and\s+advice\b.*",  # BoF
        r"these\s+highlights\s+were\s+written\s+by\s+the\s+reporters\b.*",  # ProPublica
        r"we've\s+lifted\s+the\s+paywall\.?\s+foreign\s+policy's\b.*",  # Foreign Policy
        r"roula\s+khalaf,?\s+editor\s+of\s+the\s+ft,?\s+selects\b.*",  # FT
        r"roula\s+khalaf.{0,60}selects\s+her\s+favourite\s+stories.{0,80}newsletter.*",  # FT newsletter preamble variant
        r"this\s+article\s+is\s+an?\s+on[- ]site\s+version\s+of\s+our\b.{0,80}newsletter\b.*",  # FT on-site newsletter version
        r"get\s+your\s+daily\s+dose\s+of\s+health\b.*",  # STAT Morning Rounds
        r"good\s+morning\s+and\s+welcome\s+to\s+the\s+downshift\b.*",  # The Drive TDS
    ],
    # --- Navigation / related article CTAs ---
    [
        r"go\s+deeper\s*:.*",  # BoF
        r"learn\s+more\s*:.*",  # BoF
    ],
    # --- Guardian sign-up variant ---
    [
        r"sign\s+up\s*:.*",  # Guardian "Sign up: AU Breaking News email"
    ],
    # --- NPR / newsletter boilerplate ---
    [
        r"you're\s+reading\s+the\s+(?:up\s+first|morning)\s+newsletter\b.*",  # NPR
        r"good\s+morning\.?\s+you're\s+reading\s+the\s+(?:up\s+first|morning)\s+newsletter\b.*",  # NPR with greeting
        r"this\s+newsletter\s+was\s+edited\s+by\b.*",  # NPR
    ],
    # --- Post metadata ---
    [
        r"this\s+post\s+originally\s+published\b.*",  # TechCrunch
        r"materials\s+provided\s+by\b.{0,120}(?:note:\s+content\s+may\s+be\s+edited.{0,80})?",  # ScienceDaily
    ],
    # --- BBC trailing solicitation ---
    [
        r"if\s+you\s+have\s+information\s+about\s+this\s+story\b.{0,200}",
    ],
    # --- AP News section links ---
    [
        r"_{3,}",  # AP horizontal rule separator (3+ underscores)
        r"the\s+associated\s+press'\s+\w+\s+(?:and\s+\w+\s+)?coverage\s+receives\s+(?:financial\s+)?support\b.*",  # AP philanthropy boilerplate
    ],
    # --- Wired engagement sections ---
    [
        r"in\s+your\s+inbox(?:\s*:.*|$)",  # Wired (tightened: must have colon or be standalone)
        r"what\s+say\s+you\?.*",  # Wired
    ],
    # --- Kiplinger subscription/tagline (bounded quantifiers, ReDoS-safe) ---
    [
        r"profit\s+and\s+prosper\b.{0,200}",
        r"become\s+a\s+smarter.{0,80}\bsubscribe\s+from\b.{0,150}",
        r".{0,180}\bsign\s+up\s+for\s+.{1,60}\bour\s+free\b.{0,40}\bnewsletter\b.{0,150}",
        r"about\s+adviser\s+intel",
        r".{0,120}\bparticipant\s+in\s+kiplinger's\s+adviser\s+intel\s+program\b.{0,250}",
        r".{0,180}\bsubscribe\s+to\s+kiplinger's\s+free\s+newsletter\b.{0,150}",
        r".{0,220}\bsubscribe\s+to\s+help\s+you\s+make\s+more\s+money\b.{0,150}",
        r".{0,120}\bkiplinger\s+chose\s+the\s+best\b.{0,80}\brewards\b.{0,150}",
        r".{0,150}\bsign\s+up\s+for\s+kiplinger's\b.{0,50}\bfree\b.{0,150}",
        r".{0,80}\bfor\s+kiplinger\s+personal\s+finance\b",
    ],
    # --- Donation / partnership blocks ---
    [
        r"this\s+coverage\s+is\s+made\s+possible\s+through\s+a\s+partnership\b.*",  # Grist
        r"if\s+you've\s+ever\s+considered\s+going\s+solar\b.*",  # Electrek affiliate
        r"ftc:\s+we\s+use\s+income\s+earning\s+auto\s+affiliate\s+links\b.*",  # Electrek FTC disclosure
    ],
    # --- Free newsletter label ---
    [
        r"free\s+newsletter",  # New Scientist standalone label
    ],
    # --- Space.com ad break / comment system ---
    [
        r"article\s+continues\s+below",  # Space.com mid-article ad marker
        r"(?:you\s+must\s+)?(?:confirm|enter)\s+your\s+public\s+display\s+name\b.*",  # Space.com comment system
        r"please\s+log\s*out\s+and\s+then\s+log\s*in\s+again\b.*",  # Space.com comment system variant
    ],
    # --- FT myFT Digest CTAs & contact lines ---
    [
        r"simply\s+sign\s+up\s+to\s+the\b.{0,80}myft\s+digest\b.{0,120}",
        r"(?:[\w\s.'-]{0,60}\s+)?[\w.+-]+@ft\.com\.?",
    ],
    # --- Podcast CTAs (generalized + Bloomberg) ---
    [
        r"subscribe\s+to\s+(?:the\s+)?[^.!?]{0,80}\bpodcast\b.{0,140}(?:apple|spotify|google|amazon|iheart|podcast\s+platforms?)\b.{0,80}",
        r"subscribe\s+to\s+the\s+bloomberg\b.{0,80}\bpodcast\b.{0,120}",
    ],
    # --- Politico Playbook CTA ---
    [
        r"like\s+this\s+content\??\s*consider\s+sign(?:ing)?\s+up\b.*",
    ],
    # --- Author bios (Foreign Policy, Morning Brew / Marketing Brew) ---
    [
        r"[\w.'-]+(?:\s+[\w.'-]+){1,4}\s+is\s+(?:a|an|the)\s+.{0,80}\b(?:foreign\s+policy|marketing\s+brew|morning\s+brew)\b.{0,220}",
        r"[\w.'-]+(?:\s+[\w.'-]+){1,4}\s+(?:(?:writes|reports)\s+(?:about|for|on)|covers)\b.{0,100}\b(?:foreign\s+policy|marketing\s+brew|morning\s+brew)\b.{0,150}",
    ],
    # --- BoF runway gallery artifacts ---
    [
        r"\d+\s+of\s+\d+",  # "0 of 44" slideshow counter
        r"\w[\w\s]+\s+look\s+\d+\.\s*\(launchmetrics\b.*",  # "Brand AW26 look 1. (Launchmetrics...)"
    ],
]

# Compile once at import time
_JUNK_PATTERNS = re.compile(
    r"^(" + "|".join(p for group in _JUNK_PATTERN_GROUPS for p in group) + r")$",
    re.IGNORECASE | re.DOTALL,
)

# Block container tags used to detect whether a <div> or <li> is a leaf element
_BLOCK_CONTAINER_TAGS = frozenset({
    "div", "p", "ul", "ol", "table", "figure", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6", "article", "section", "aside",
})


def _has_block_descendant(el) -> bool:
    """Return True if el contains any nested block-level HTML element."""
    for child in el.iter():
        if child is el:
            continue
        if isinstance(child.tag, str) and child.tag in _BLOCK_CONTAINER_TAGS:
            return True
    return False


def strip_junk(html: str) -> str:
    """Remove boilerplate elements (ads, social CTAs, newsletter signups).

    Uses lxml.html DOM traversal so wrapper <div>s, nested <div>s, and HTML
    entities (&#8217;, &rsquo;, &nbsp;) are handled accurately. Inspects
    <p>, leaf <div>, <em>, <small>, leaf <li>, and <aside> elements, plus
    strips FT <aside class="n-content-recommended"> blocks.

    Only removes elements whose entire text content matches a junk pattern.
    Does NOT strip paragraphs that merely mention these phrases in longer context.
    """
    if not html or not html.strip():
        return html

    try:
        from lxml import etree
        from lxml import html as lxml_html
    except ImportError:
        return html

    try:
        doc = lxml_html.fragment_fromstring(html, create_parent="div")
    except Exception:
        return html

    modified = False

    # 1. Remove FT recommended-content <aside> blocks regardless of text
    for aside in list(doc.xpath('.//aside[contains(@class,"n-content-recommended")]')):
        if _is_attached(aside, doc):
            _remove_el_preserving_tail(aside)
            modified = True

    # 2. Check candidate elements against junk patterns
    for el in list(doc.iter("p", "div", "em", "small", "li", "aside")):
        if el is doc or not _is_attached(el, doc):
            continue
        if el.tag in ("div", "li") and _has_block_descendant(el):
            continue
        text = _norm_ws_quotes(el.text_content() or "")
        if not text or len(text) > 800:
            continue
        if _JUNK_PATTERNS.match(text):
            _remove_el_preserving_tail(el)
            modified = True

    if not modified:
        return html

    result = etree.tostring(doc, encoding="unicode", method="html")
    if result.startswith("<div>") and result.endswith("</div>"):
        result = result[5:-6]
    return result


# --- ScienceDaily metadata stripping ---

# Matches <ul> blocks containing ScienceDaily metadata fields
_SCIENCEDAILY_META_RE = re.compile(
    r"<ul\b[^>]*>(?:(?!</?ul\b).)*?<li>Date:</li>(?:(?!</?ul\b).)*?<li>Source:</li>(?:(?!</?ul\b).)*?</ul>",
    re.IGNORECASE | re.DOTALL,
)

# Matches "Story Source:" or "Journal Reference:" <p> tags and everything
# after them until the end of .article-body (these are always trailing metadata)
_SCIENCEDAILY_TRAILING_RE = re.compile(
    r"<p>\s*(?:Story Source|Journal References?|Cite This Page)\s*:\s*</p>.*",
    re.IGNORECASE | re.DOTALL,
)


def strip_sciencedaily_metadata(html: str) -> str:
    """Remove ScienceDaily metadata (Date/Source/Summary lists and trailing refs)."""
    html = _SCIENCEDAILY_META_RE.sub("", html)
    html = _SCIENCEDAILY_TRAILING_RE.sub("", html)
    return html


# --- BBC "Related topics" section ---

# BBC Sport/News appends a "Related topics" <h2> followed by a <ul> of links
# with images, dates, and article cards. Strip the heading and everything after.
_BBC_RELATED_RE = re.compile(
    r"<h2[^>]*>\s*Related\s+topics?\s*</h2>.*",
    re.IGNORECASE | re.DOTALL,
)


def strip_bbc_related(html: str) -> str:
    """Remove BBC 'Related topics' trailing sections."""
    return _BBC_RELATED_RE.sub("", html)


# --- Structural junk stripping (multi-element) ---

# Rules: (heading_text_pattern, scope)
# scope: "to_end" = remove heading + all siblings after
#        "to_next_heading" = remove heading + siblings until next h2/h3/h4/h5
#        "next_N" = remove heading + up to N siblings (stopping at next heading)
_SECTION_JUNK_RULES: list[tuple[re.Pattern, str]] = [
    # Rock Paper Shotgun "Read this next" + article list
    (re.compile(r"^Read this next$", re.IGNORECASE), "to_end"),
    # Al Jazeera "Recommended Stories" + article list (next_1 — only strip
    # the heading + the <ul> that follows, because AJ embeds this mid-article
    # with real content continuing after the list)
    (re.compile(r"^Recommended Stories$", re.IGNORECASE), "next_1"),
    # TechCrunch / Wired "Contact Us" / "Got a Tip?" sections
    (re.compile(r"^(?:Contact Us|Got a Tip\??)$", re.IGNORECASE), "to_next_heading"),
    # New Scientist newsletter signup blocks (h4 "Sign up to [Name]")
    (re.compile(r"^Sign up to\b", re.IGNORECASE), "next_3"),
    # Inside Climate News donation block — anchored to ICN-specific phrasing
    (re.compile(r"^(?:Support Our (?:Work|Mission|Reporting)|Donate to\b)", re.IGNORECASE), "to_next_heading"),
    # Kiplinger subscription CTA sections
    (re.compile(r"^(?:Subscribe|Join|Sign up)\s+(?:to|for)\s+Kiplinger", re.IGNORECASE), "to_next_heading"),
    # Kiplinger "Related content" / "Read More" trailing sections
    (re.compile(r"^(?:Related content|Read More)$", re.IGNORECASE), "to_end"),
    # STAT "What we're reading" trailing list
    (re.compile(r"^What we're reading$", re.IGNORECASE), "to_end"),
    # Rolling Stone "Behind the Scenes" production credits (to_end — everything after is crew)
    (re.compile(r"^Behind the Scenes$", re.IGNORECASE), "to_end"),
    # Electrek "Top comment by [username]" (to_next_heading — reader comment, not editorial)
    (re.compile(r"^Top comment by\b", re.IGNORECASE), "to_next_heading"),
    # SciAm "On supporting science journalism" heading + subscription paragraph
    (re.compile(r"^On supporting science journalism$", re.IGNORECASE), "next_1"),
    # ICN donation block — "This story is funded by readers like you" + everything after
    (re.compile(r"^This story is funded by readers like you\.?$", re.IGNORECASE), "to_end"),
    # ICN "About This Story" trailing section
    (re.compile(r"^About This Story$", re.IGNORECASE), "to_end"),
    # Morning Brew newsletter CTA — heading + up to 2 elements (description + branding)
    (re.compile(r"^Get marketing news you'll actually want to read$", re.IGNORECASE), "next_2"),
    # Kiplinger subscription heading + block
    (re.compile(r"^From just\b.*Kiplinger\b", re.IGNORECASE), "next_2"),
    # FT "Recommended newsletters for you" footer — everything after is promo
    (re.compile(r"^Recommended newsletters?\s+for\s+you$", re.IGNORECASE), "to_end"),
    # Fstoppers membership CTA after every article: heading + one <ul> of perks
    (re.compile(r"^Join the Fstoppers community\b", re.IGNORECASE), "next_1"),
    # The Atlantic "Explore More Topics" trailing block
    (re.compile(r"^Explore\s+More\s+Topics$", re.IGNORECASE), "to_end"),
]

_HEADING_TAGS = ("h2", "h3", "h4", "h5")


def _is_bold_heading_p(el) -> bool:
    """Return True if el is a <p> containing only a single <b> or <strong> child."""
    if el.tag != "p":
        return False
    if (el.text or "").strip():
        return False
    children = [c for c in el if isinstance(c.tag, str)]
    if len(children) != 1 or children[0].tag not in ("b", "strong"):
        return False
    return not (children[0].tail or "").strip()


def strip_section_junk(html: str) -> str:
    """Remove multi-element junk sections identified by heading text.

    Handles patterns that strip_junk() can't: heading + list,
    heading + multiple paragraphs, etc. Matches h2/h3/h4/h5 headings as well
    as bold-only <p><b>...</b></p> / <p><strong>...</strong></p> pseudo-headings.
    """
    if not _SECTION_JUNK_RULES or not html or not html.strip():
        return html

    try:
        from lxml import etree
        from lxml import html as lxml_html
    except ImportError:
        return html

    try:
        doc = lxml_html.fragment_fromstring(html, create_parent="div")
    except Exception:
        return html

    # Snapshot all candidate headings upfront so DOM mutations stay safe
    candidates = [
        el
        for el in doc.iter("h2", "h3", "h4", "h5", "p")
        if el.tag in _HEADING_TAGS or _is_bold_heading_p(el)
    ]

    modified = False
    for heading in candidates:
        if not _is_attached(heading, doc):
            continue
        text = _norm_ws_quotes(heading.text_content() or "")
        if not text:
            continue

        matched_scope: str | None = None
        for pattern, scope in _SECTION_JUNK_RULES:
            if pattern.match(text):
                matched_scope = scope
                break
        if matched_scope is None:
            continue

        parent = heading.getparent()
        if parent is None:
            continue

        if matched_scope == "to_end":
            remove = False
            for child in list(parent):
                if child is heading:
                    remove = True
                if remove:
                    parent.remove(child)
            modified = True
        elif matched_scope == "to_next_heading":
            to_remove = [heading]
            for sibling in heading.itersiblings():
                if isinstance(sibling.tag, str) and sibling.tag in _HEADING_TAGS:
                    break
                to_remove.append(sibling)
            for el in to_remove:
                parent.remove(el)
            modified = True
        elif matched_scope.startswith("next_"):
            limit = int(matched_scope.split("_", 1)[1])
            to_remove = [heading]
            for count, sibling in enumerate(heading.itersiblings()):
                if count >= limit:
                    break
                if isinstance(sibling.tag, str) and sibling.tag in _HEADING_TAGS:
                    break
                to_remove.append(sibling)
            for el in to_remove:
                parent.remove(el)
            modified = True

    if not modified:
        return html

    result = etree.tostring(doc, encoding="unicode", method="html")
    if result.startswith("<div>") and result.endswith("</div>"):
        result = result[5:-6]
    return result


# --- Trailing junk stripping ---

# Single-paragraph trailing removal (do NOT truncate content after a correction)
_TRAILING_CORRECTION_RE = re.compile(r"^Correction\s*:", re.IGNORECASE)

# Wire credit pattern — capped at <= 200 chars to avoid false positives on prose
_TRAILING_WIRE_CREDIT_RE = re.compile(
    r"^(?:Reporting|Writing|Compiled)\s+by\b",
    re.IGNORECASE,
)

# FT contact email line — capped at <= 150 chars
_TRAILING_FT_EMAIL_RE = re.compile(
    r"^(?:[\w\s.'-]{0,60}\s+)?[\w.+-]+@ft\.com\.?$",
    re.IGNORECASE,
)

# Patterns matching text of trailing elements; strips from match to end.
_TRAILING_JUNK_RULES: list[re.Pattern] = [
    # The Drive tip-line: "Got a tip? tips@thedrive.com"
    re.compile(r"^Got a tip\??", re.IGNORECASE),
    # BBC trailing email solicitation (multi-sentence)
    re.compile(r"^If you have information about this story", re.IGNORECASE),
    # AP News section link after separator
    re.compile(r"^AP\s+\w+:", re.IGNORECASE),
    # Wire "Edited by: Name"
    re.compile(r"^Edited\s+by:?\s+\w", re.IGNORECASE),
    # Wire "Additional reporting by"
    re.compile(r"^Additional\s+reporting\s+by\b", re.IGNORECASE),
    # AP / FP / Morning Brew author bio + social links (supports Unicode/initials)
    re.compile(
        r"^[\w.'-]+(?:\s+[\w.'-]+){1,4}\s+(?:(?:writes|reports)\s+(?:about|for|on)|covers)\b.+(?:the\s+AP|Associated\s+Press|Foreign\s+Policy|Marketing\s+Brew|Morning\s+Brew)\b",
        re.IGNORECASE,
    ),
    # PetaPixel "Image credits:"
    re.compile(r"^Image\s+credits?:", re.IGNORECASE),
    # Space.com / Foreign Policy / Morning Brew author bio (supports Unicode/initials)
    re.compile(
        r"^[\w.'-]+(?:\s+[\w.'-]+){1,4}\s+is\s+(?:Space\.com's\b|(?:a|an|the)\s+.{0,80}\b(?:Foreign\s+Policy|Marketing\s+Brew|Morning\s+Brew)\b)",
        re.IGNORECASE,
    ),
    # Standalone social handles (Bluesky:, X:, Twitter:)
    re.compile(r"^(?:Bluesky|X|Twitter)\s*:\s*@?\S", re.IGNORECASE),
    # Nature DOI citation line
    re.compile(r"^DOI\s*:\s*(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+", re.IGNORECASE),
    # Eater / partner content trailing disclosures
    re.compile(
        r"^(?:Partner\s+content\s+from|This\s+(?:post|article|story|content)\s+is\s+part\s+of\s+a\s+paid\s+partnership|Eater's\s+editorial\s+(?:team|staff)\s+was\s+not\s+involved)\b",
        re.IGNORECASE,
    ),
    # DPReview / CMS trailing comment widget & "About the Author:" bio blocks
    re.compile(
        r"^(?:About\s+the\s+Author\b|View\s+\d+\s+comments?|Loading\s+comments?(?:\.{3}|…)?|Comments\s+Forum\s+View)\b",
        re.IGNORECASE,
    ),
]

# Lowercase name particles allowed inside multi-word author names
_NAME_PARTICLES = frozenset({"de", "del", "della", "la", "le", "van", "von", "da", "di", "du", "der", "den", "bin", "al"})


def _is_name_token(tok: str) -> bool:
    """Return True if tok looks like a capitalized name/initial (Unicode-aware)."""
    if not tok or not tok[0].isupper():
        return False
    # Allow letters, apostrophes, hyphens, periods (e.g. José, J., O'Connor, Jean-Luc)
    for ch in tok:
        if not (ch.isalpha() or ch in ".'-"):
            return False
    return any(ch.isalpha() for ch in tok)


def _is_standalone_byline(text: str) -> bool:
    """Return True if text is a standalone 'By Author Name[, Author Two]' byline.

    Case-sensitive on 'By ' and capitalized name tokens so editorial sentences
    like 'By all accounts, the industry has changed.' are never matched.
    Supports Unicode/accented names ('José García') and initials ('J. R. Smith').
    """
    if not text.startswith("By ") or len(text) > 140:
        return False
    rest = text[3:].strip()
    if not rest:
        return False
    # Split multiple authors on commas or " and " / " & "
    author_parts = re.split(r"\s*,\s*|\s+(?:and|&)\s+", rest)
    author_parts = [p.strip() for p in author_parts if p.strip()]
    if not author_parts:
        return False
    for part in author_parts:
        tokens = part.split()
        # Require at least 2 tokens per author (avoids "By Tuesday")
        if len(tokens) < 2 or len(tokens) > 6:
            return False
        if not _is_name_token(tokens[0]) or not _is_name_token(tokens[-1]):
            return False
        for tok in tokens[1:-1]:
            if not (_is_name_token(tok) or tok.lower() in _NAME_PARTICLES):
                return False
    return True


def _matches_trailing_to_end(text: str) -> bool:
    """Return True if normalized text matches a trailing to-end junk rule."""
    if len(text) <= 200 and _TRAILING_WIRE_CREDIT_RE.match(text):
        return True
    if len(text) <= 150 and _TRAILING_FT_EMAIL_RE.match(text):
        return True
    return any(pattern.match(text) for pattern in _TRAILING_JUNK_RULES)


def strip_trailing_junk(html: str) -> str:
    """Remove trailing metadata (wire bylines, editorial credits, social handles).

    Unwraps a single wrapper <div>/<article> if present. Walks the last 10
    elements without breaking on the first match so multiple consecutive
    trailing junk elements are all stripped. Handles ^Correction: by removing
    only that single paragraph rather than truncating to the end.
    """
    if not html or not html.strip():
        return html

    try:
        from lxml import etree
        from lxml import html as lxml_html
    except ImportError:
        return html

    try:
        doc = lxml_html.fragment_fromstring(html, create_parent="div")
    except Exception:
        return html

    # Unwrap single wrapper <div> or <article>
    container = doc
    while (
        len(container) == 1
        and isinstance(container[0].tag, str)
        and container[0].tag in ("div", "article")
        and not (container.text or "").strip()
        and not (container[0].tail or "").strip()
    ):
        container = container[0]

    children = list(container)
    if not children:
        return html

    window_start = max(len(children) - 10, 0)
    to_end_cutoff: int | None = None
    single_removes: set[int] = set()

    # Walk backward across the last 10 elements — do NOT break on first match
    for i in range(len(children) - 1, window_start - 1, -1):
        child = children[i]
        # Skip non-element nodes (HTML comments, processing instructions).
        if not isinstance(child.tag, str):
            continue
        text = _norm_ws_quotes(child.text_content() or "")
        if not text:
            continue

        if _TRAILING_CORRECTION_RE.match(text):
            single_removes.add(i)
            continue

        if _matches_trailing_to_end(text):
            to_end_cutoff = i
            continue

        # Standalone "By First Last" byline: only strip when truly trailing
        # (not at index 0 above real body paragraphs)
        if i > 0 and _is_standalone_byline(text):
            trailing_only = True
            for j in range(i + 1, len(children)):
                if to_end_cutoff is not None and j >= to_end_cutoff:
                    break
                if j in single_removes:
                    continue
                if not isinstance(children[j].tag, str):
                    continue
                if _norm_ws_quotes(children[j].text_content() or ""):
                    trailing_only = False
                    break
            if trailing_only:
                to_end_cutoff = i

    if to_end_cutoff is None and not single_removes:
        return html

    indices_to_remove: set[int] = set(single_removes)
    if to_end_cutoff is not None:
        indices_to_remove.update(range(to_end_cutoff, len(children)))

    for idx in sorted(indices_to_remove, reverse=True):
        container.remove(children[idx])

    result = etree.tostring(doc, encoding="unicode", method="html")
    if result.startswith("<div>") and result.endswith("</div>"):
        result = result[5:-6]
    return result


# --- Lede dedup (Reuters pattern) ---


def strip_lede_dupe(html: str) -> str:
    """Remove duplicate lede paragraph that repeats an opening <em> block.

    Reuters mobile API produces: <em>Summary</em> <small>By Author</small>
    <p>Summary</p> (duplicate). This strips the duplicate <p> when its text
    closely matches the preceding <em> text (similarity ratio >= 0.7).
    """
    if not html or not html.strip():
        return html

    try:
        from lxml import etree
        from lxml import html as lxml_html
    except ImportError:
        return html

    try:
        doc = lxml_html.fragment_fromstring(html, create_parent="div")
    except Exception:
        return html

    # Find the first <em> — either as a direct child or the sole content of the first <p>.
    first_em = None
    em_parent = None
    for el in doc:
        if not isinstance(el.tag, str):
            continue
        if el.tag == "em":
            first_em = el
            em_parent = el
            break
        if el.tag == "p":
            children = [c for c in el if isinstance(c.tag, str)]
            if len(children) == 1 and children[0].tag == "em":
                em_only = (
                    not (el.text or "").strip()
                    and not (children[0].tail or "").strip()
                )
                if em_only:
                    first_em = children[0]
                    em_parent = el
                    break
            break  # First <p> doesn't have the pattern — stop
        if el.tag in ("h1", "h2", "h3", "h4", "h5", "h6", "figure", "div", "ul", "ol"):
            break

    if first_em is None:
        return html

    em_text = _norm_ws_quotes(first_em.text_content() or "").lower()
    if not em_text or len(em_text) < 20:
        return html

    # Scan siblings after the em_parent for a <p> with closely matching text.
    count = 0
    for sibling in em_parent.itersiblings():
        if not isinstance(sibling.tag, str):
            continue
        count += 1
        if count > 5:
            break
        if sibling.tag != "p":
            continue
        # Skip <p> containing only <small> (byline metadata)
        children = [c for c in sibling if isinstance(c.tag, str)]
        if (
            children
            and all(c.tag == "small" for c in children)
            and not (sibling.text or "").strip()
            and all(not (c.tail or "").strip() for c in children)
        ):
            continue
        p_text = _norm_ws_quotes(sibling.text_content() or "").lower()
        if not p_text or len(p_text) < 20:
            continue
        if SequenceMatcher(None, em_text, p_text).ratio() >= 0.7:
            sibling.getparent().remove(sibling)
            result = etree.tostring(doc, encoding="unicode", method="html")
            if result.startswith("<div>") and result.endswith("</div>"):
                result = result[5:-6]
            return result
        break  # First substantial <p> didn't match — stop

    return html


# --- Figcaption-to-paragraph dedup (NPR pattern) ---


def _norm_caption_text(text: str) -> str:
    """Normalize caption text for prefix comparison (whitespace, quotes, trailing punct)."""
    return _norm_ws_quotes(text).lower().rstrip(" .,;:\"'")


def strip_figcaption_paragraph_dupe(html: str) -> str:
    """Remove <p> elements that duplicate the preceding <figcaption> text.

    NPR articles produce: <figure>...<figcaption>Caption</figcaption></figure>
    <p>Caption. Photographer/Agency</p>. Skips empty <p></p> siblings between
    the figure and the duplicate caption paragraph, and normalizes whitespace,
    quotes, and trailing punctuation before comparing.
    """
    if not html or not html.strip():
        return html

    try:
        from lxml import etree
        from lxml import html as lxml_html
    except ImportError:
        return html

    try:
        doc = lxml_html.fragment_fromstring(html, create_parent="div")
    except Exception:
        return html

    modified = False
    for figure in list(doc.iter("figure")):
        figcaption = figure.find(".//figcaption")
        if figcaption is None:
            continue
        caption_norm = _norm_caption_text(figcaption.text_content() or "")
        if not caption_norm or len(caption_norm) < 10:
            continue

        # Advance past HTML comments and empty <p></p> siblings
        next_el = figure.getnext()
        while next_el is not None:
            if not isinstance(next_el.tag, str):
                next_el = next_el.getnext()
                continue
            if next_el.tag == "p" and not (next_el.text_content() or "").strip():
                next_el = next_el.getnext()
                continue
            break

        if next_el is None or next_el.tag != "p":
            continue

        p_norm = _norm_caption_text(next_el.text_content() or "")
        if p_norm and p_norm.startswith(caption_norm):
            next_el.getparent().remove(next_el)
            modified = True

    if not modified:
        return html

    result = etree.tostring(doc, encoding="unicode", method="html")
    if result.startswith("<div>") and result.endswith("</div>"):
        result = result[5:-6]
    return result


# --- Paywall detection ---

# Explicit paywall markers — always indicate a paywall regardless of length
_STRONG_PAYWALL_PHRASES = re.compile(
    r"("
    r"subscribe\s+to\s+read"
    r"|subscribe\s+for\s+full\s+access"
    r"|subscribe\s+to\s+continue"
    r"|subscribe\s+to\s+unlock"
    r"|this\s+article\s+is\s+for\s+subscribers"
    r"|this\s+content\s+is\s+available\s+to\s+subscribers"
    r"|this\s+is\s+a\s+preview\s+of\s+subscription\s+content"
    r"|exclusive\s+to\s+\w+\+?\s+subscribers"
    r")",
    re.IGNORECASE,
)

# Generic registration/login prompts — only flag when article is short (<= 600 words)
# so long free articles mentioning "register for free" (e.g. webinars/comments) aren't rejected.
_GENERIC_PAYWALL_PHRASES = re.compile(
    r"("
    r"log\s+in\s+to\s+continue"
    r"|log\s+in\s+or\s+create\s+an\s+account"
    r"|sign\s+in\s+to\s+continue"
    r"|register\s+for\s+free"
    r"|create\s+a\s+free\s+account\s+to\s+continue"
    r")",
    re.IGNORECASE,
)

# Backwards-compatible combined pattern alias
_PAYWALL_PHRASES = re.compile(
    _STRONG_PAYWALL_PHRASES.pattern + "|" + _GENERIC_PAYWALL_PHRASES.pattern,
    re.IGNORECASE,
)

# Short-URL truncation indicator (Project Syndicate pattern):
# last <p> or <a> contains only a short URL
_SHORT_URL_DOMAINS = ("prosyn.org", "bit.ly", "tinyurl.com", "t.co", "ow.ly")
_LAST_BLOCK_RE = re.compile(
    r"<(?:p|a)\b[^>]*>([^<]*)</(?:p|a)>\s*$",
    re.IGNORECASE,
)


def detect_paywall(html: str, url: str = "") -> bool:
    """Return True if article appears to be paywalled or truncated.

    Checks strong paywall phrases at any length, generic login/register phrases
    only when clean word count <= 600, and short-URL truncation at the end.
    """
    clean_html = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", clean_html)
    if _STRONG_PAYWALL_PHRASES.search(text):
        return True

    word_count = len(text.split())
    if word_count <= 600 and _GENERIC_PAYWALL_PHRASES.search(text):
        return True

    # Check for truncation: last block is just a short URL
    last_match = _LAST_BLOCK_RE.search(html)
    if last_match:
        last_text = last_match.group(1).strip()
        if last_text and any(domain in last_text.lower() for domain in _SHORT_URL_DOMAINS):
            return True

    return False


# --- Quality gate ---

MIN_CLEAN_WORDS = 200
MAX_CORRECTION_ONLY_WORDS = 400

_CORRECTION_RE = re.compile(
    r"^\s*(?:correction|author\s+correction|publisher\s+correction)\s*:",
    re.IGNORECASE,
)


def check_quality(html: str) -> bool:
    """Return True if article should be REJECTED (fails quality check).

    Runs AFTER strip_junk(). Strips <script>/<style> before counting words.
    Checks:
    - Correction-only notices (< 400 words starting with "Correction:")
    - Minimum word count (200 words post-cleaning)
    """
    stripped = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", stripped)
    words = text.split()
    word_count = len(words)

    # Check correction notices BEFORE < MIN_CLEAN_WORDS so notices 200-399 words are rejected
    if _CORRECTION_RE.match(text.strip()) and word_count < MAX_CORRECTION_ONLY_WORDS:
        return True

    if word_count < MIN_CLEAN_WORDS:
        return True

    return False


# --- HTML sanitization for EPUB output ---

# Safe tags for e-reader EPUB content
_SANITIZE_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "img", "figure", "figcaption",
    "a", "em", "strong", "b", "i", "u", "s", "del",
    "ul", "ol", "li",
    "blockquote",
    "table", "thead", "tbody", "tfoot", "tr", "td", "th", "caption",
    "pre", "code", "kbd", "samp",
    "br", "hr",
    "span", "div", "small", "sub", "sup",
    "dl", "dt", "dd",
}

_SANITIZE_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
    "*": {"class"},
}


def sanitize_html(html: str) -> str:
    """Sanitize HTML for safe EPUB inclusion.

    Strips <script>, <style>, <iframe>, <object>, <embed>, event handlers,
    javascript: URIs, and data: URIs on src attributes.
    """
    if not html:
        return html

    try:
        import nh3
    except ImportError:
        # Graceful fallback: strip the most dangerous patterns manually
        html = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<style[^>]*>.*?</style>", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<iframe[^>]*>.*?</iframe>", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<object[^>]*>.*?</object>", "", html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r"<embed[^>]*>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"\bon\w+\s*=", "", html, flags=re.IGNORECASE)
        html = re.sub(r"javascript:", "", html, flags=re.IGNORECASE)
        return html

    return nh3.clean(
        html,
        tags=_SANITIZE_TAGS,
        attributes=_SANITIZE_ATTRIBUTES,
        url_schemes={"http", "https"},
    )


# --- HTML sanitization for web reader output ---

_WEB_SANITIZE_TAGS = {
    "p", "br", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "ul", "ol", "li", "dl", "dt", "dd",
    "em", "strong", "i", "b", "u", "s", "del", "sub", "sup",
    "a", "figure", "figcaption", "img",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
    "hr", "pre", "code", "kbd", "samp",
    "abbr", "cite", "q", "mark", "small", "span", "div",
}

_WEB_SANITIZE_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
}

_ALLOWED_WEB_IMG_PREFIXES = ("__paperboy_img_", "pb-img:")
_WEB_IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>", re.IGNORECASE)
_WEB_IMG_SRC_RE = re.compile(r'\bsrc\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.IGNORECASE)


def _web_attribute_filter(tag: str, attr: str, value: str) -> str | None:
    """Allow pb-img: and __paperboy_img_ ONLY on <img src>, never on <a href>."""
    if tag == "img" and attr == "src":
        if not value.startswith(_ALLOWED_WEB_IMG_PREFIXES):
            return None
    elif attr == "href" and value.lstrip().lower().startswith("pb-img:"):
        return None
    return value


def _strip_disallowed_web_imgs(html: str) -> str:
    """Remove any <img> whose src does not start with __paperboy_img_ or pb-img:."""
    def _filter_img(match: re.Match) -> str:
        tag = match.group(0)
        m = _WEB_IMG_SRC_RE.search(tag)
        if not m:
            return ""
        src = m.group(1) if m.group(1) is not None else m.group(2)
        if src.startswith(_ALLOWED_WEB_IMG_PREFIXES):
            return tag
        return ""

    return _WEB_IMG_TAG_RE.sub(_filter_img, html)


def sanitize_html_for_web(html: str) -> str:
    """Strict HTML sanitization for web reader display.

    Allows only safe content tags with NO class, id, or style attributes on any
    tag, forces rel="noopener noreferrer" on links, restricts URL schemes to
    http/https (plus pb-img: exclusively on <img> placeholders), and strips any
    <img> whose src does not start with __paperboy_img_ or pb-img:.
    """
    if not html:
        return html

    try:
        import nh3
    except ImportError:
        cleaned = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<style[^>]*>.*?</style>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<iframe[^>]*>.*?</iframe>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<object[^>]*>.*?</object>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<embed[^>]*>", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bon\w+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+(?:class|id|style)\s*=\s*(?:\"[^\"]*\"|'[^']*')", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"javascript:", "", cleaned, flags=re.IGNORECASE)
        return _strip_disallowed_web_imgs(cleaned)

    cleaned = nh3.clean(
        html,
        tags=_WEB_SANITIZE_TAGS,
        attributes=_WEB_SANITIZE_ATTRIBUTES,
        link_rel="noopener noreferrer",
        url_schemes={"http", "https", "pb-img"},
        attribute_filter=_web_attribute_filter,
    )
    return _strip_disallowed_web_imgs(cleaned)
