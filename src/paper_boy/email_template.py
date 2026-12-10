"""Branded HTML email templates for delivery and failure notifications."""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as _escape

# Paper Boy News color palette
_NEWSPRINT = "#f0e8d0"
_INK = "#1a1008"
_WARM_GRAY = "#ddd5c0"
_RULE_GRAY = "#a09080"
_CAPTION = "#6b5e50"
_EDITION_RED = "#8B2500"

# Shared email wrapper — newspaper broadsheet aesthetic
_WRAPPER_START = f"""\
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0;padding:0;background-color:{_NEWSPRINT};font-family:Georgia,'Times New Roman',serif;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{_NEWSPRINT};">
<tr><td align="center" style="padding:40px 16px;">
<table role="presentation" width="520" cellpadding="0" cellspacing="0" style="max-width:520px;width:100%;">

  <!-- Top rule (thick) -->
  <tr><td style="border-top:4px solid {_INK};padding:0;font-size:0;line-height:0;">&nbsp;</td></tr>
  <tr><td style="border-top:1px solid {_INK};padding:0;font-size:0;line-height:0;">&nbsp;</td></tr>

  <!-- Masthead -->
  <tr><td style="padding:16px 0 12px;text-align:center;">
    <h1 style="margin:0;font-size:32px;font-weight:900;color:{_INK};letter-spacing:2px;text-transform:uppercase;font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      Paper Boy News
    </h1>
    <p style="margin:4px 0 0;font-size:11px;color:{_CAPTION};letter-spacing:3px;text-transform:uppercase;">
      Your morning edition, set in type
    </p>
  </td></tr>

  <!-- Bottom rule -->
  <tr><td style="border-top:1px solid {_INK};border-bottom:3px double {_INK};padding:0;font-size:0;line-height:0;">&nbsp;</td></tr>
"""

_WRAPPER_END = f"""\
  <!-- Footer rule -->
  <tr><td style="border-top:1px solid {_RULE_GRAY};padding:20px 0 0;text-align:center;">
    <p style="margin:0;font-size:11px;color:{_CAPTION};line-height:1.5;font-style:italic;">
      <a href="https://www.paper-boy-news.com" style="color:{_CAPTION};text-decoration:none;">
        www.paper-boy-news.com
      </a>
    </p>
  </td></tr>

</table>
</td></tr>
</table>
</body>
</html>"""


def render_delivery_email(
    title: str,
    edition_date: str,
    article_count: int,
    source_count: int,
    device: str = "other",
) -> str:
    """Render a newspaper-style HTML email for EPUB delivery.

    Args:
        title: Newspaper title (e.g. "Morning Digest").
        edition_date: Human-readable date (e.g. "March 18, 2026").
        article_count: Number of articles in the edition.
        source_count: Number of sources in the edition.
        device: Target device type (kindle, kobo, remarkable, or other).
    """
    # Stats line (only if we have data)
    if article_count > 0:
        stats = (
            f'{article_count} article{"s" if article_count != 1 else ""} from '
            f'{source_count} source{"s" if source_count != 1 else ""}'
        )
    else:
        stats = "Fresh off the press"

    # Device-specific tip (compact, one line)
    if device == "kindle":
        tip = "Your paper will appear in your Kindle library automatically."
    elif device == "kobo":
        tip = "Open the attached file with your Kobo, or transfer via USB."
    elif device == "remarkable":
        tip = "Forward this email to your reMarkable, or transfer via USB."
    else:
        # "other" — covers phones, tablets, computers
        tip = (
            "On iPhone/iPad, tap the attachment, then tap the share icon and select Books."
            "<br>"
            "On Mac/Windows, open the attachment with Calibre or any EPUB reader."
        )

    return f"""\
{_WRAPPER_START}
  <!-- Content -->
  <tr><td style="padding:28px 0 8px;text-align:center;">
    <p style="margin:0;font-size:24px;font-weight:700;color:{_INK};font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      {_escape(title)}
    </p>
    <p style="margin:6px 0 0;font-size:13px;color:{_CAPTION};font-style:italic;">
      {_escape(edition_date)}
    </p>
  </td></tr>

  <!-- Thin rule -->
  <tr><td style="padding:12px 40px;"><div style="border-top:1px solid {_WARM_GRAY};"></div></td></tr>

  <!-- Body -->
  <tr><td style="padding:4px 0 20px;text-align:center;">
    <p style="margin:0 0 8px;font-size:16px;line-height:1.7;color:{_INK};">
      Good morning. Your edition is attached, {stats.lower()}.
    </p>
    <p style="margin:0;font-size:16px;line-height:1.7;color:{_INK};">
      Happy reading.
    </p>
  </td></tr>

  <!-- Tip -->
  <tr><td style="padding:0 0 16px;text-align:center;">
    <p style="margin:0;font-size:12px;color:{_CAPTION};line-height:1.6;">
      {tip}
    </p>
  </td></tr>

  <!-- Settings link -->
  <tr><td style="padding:0 0 20px;text-align:center;">
    <p style="margin:0;font-size:13px;line-height:1.6;color:{_CAPTION};">
      Manage your sources, schedule, and reading time from your
      <a href="https://www.paper-boy-news.com/settings" style="color:{_EDITION_RED};text-decoration:underline;">settings</a>.
    </p>
  </td></tr>

{_WRAPPER_END}"""


def render_web_delivery_email(
    title: str,
    edition_date: str,
    article_count: int,
    source_count: int,
    read_url: str,
    *,
    sections: list[dict] | None = None,
    estimated_read_min: int | None = None,
    expiry_hours: int = 24,
    unopened_days: int = 7,
) -> str:
    """Render a broadsheet-styled email linking to a private expiring web edition.

    Args:
        title: Newspaper title (e.g. "Morning Digest").
        edition_date: Human-readable date (e.g. "December 10, 2026").
        article_count: Number of articles in the edition.
        source_count: Number of sources in the edition.
        read_url: Private capability-token URL for reading this edition.
        sections: Optional list of ``{"name": str, "headlines": [str, ...]}``
            used to preview up to 6 top headlines grouped by section.
        estimated_read_min: Optional estimated reading time in minutes.
        expiry_hours: Hours the edition stays readable after first open.
        unopened_days: Days before an unopened link expires.
    """
    stats_parts: list[str] = []
    if article_count > 0:
        stats_parts.append(
            f'{article_count} article{"s" if article_count != 1 else ""} from '
            f'{source_count} source{"s" if source_count != 1 else ""}'
        )
    else:
        stats_parts.append("Fresh off the press")

    if estimated_read_min is not None and estimated_read_min > 0:
        stats_parts.append(f"~{estimated_read_min} min read")

    stats_badge = " &middot; ".join(stats_parts)
    safe_read_url = _escape(read_url, quote=True)

    # Preview up to 6 headlines grouped by section
    headlines_block = ""
    if sections:
        preview_groups: list[str] = []
        shown = 0
        max_headlines = 6
        for sec in sections:
            if shown >= max_headlines:
                break
            sec_name = str(sec.get("name") or "").strip()
            sec_headlines = sec.get("headlines") or []
            picked: list[str] = []
            for h in sec_headlines:
                if shown >= max_headlines:
                    break
                headline_text = str(h).strip()
                if headline_text:
                    picked.append(headline_text)
                    shown += 1
            if not picked:
                continue
            items_html = "".join(
                f'<li style="margin:4px 0;font-size:14px;line-height:1.45;color:{_INK};">'
                f'<span style="color:{_EDITION_RED};margin-right:6px;">&#9656;</span>'
                f"{_escape(hl)}</li>"
                for hl in picked
            )
            sec_header = (
                f'<p style="margin:10px 0 4px;font-size:11px;font-weight:700;'
                f'letter-spacing:1.2px;text-transform:uppercase;color:{_CAPTION};">'
                f"{_escape(sec_name)}</p>"
                if sec_name
                else ""
            )
            preview_groups.append(
                f"{sec_header}"
                f'<ul style="margin:0 0 6px;padding:0;list-style:none;">{items_html}</ul>'
            )

        if preview_groups:
            headlines_block = f"""\
  <!-- Headlines preview -->
  <tr><td style="padding:8px 12px 20px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-top:1px solid {_RULE_GRAY};border-bottom:1px solid {_RULE_GRAY};padding:12px 8px;">
      <tr><td style="padding:10px 8px;">
        <p style="margin:0 0 6px;font-size:10px;letter-spacing:2px;text-transform:uppercase;color:{_CAPTION};text-align:center;">
          Inside Today&rsquo;s Edition
        </p>
        {"".join(preview_groups)}
      </td></tr>
    </table>
  </td></tr>
"""

    return f"""\
{_WRAPPER_START}
  <!-- Content -->
  <tr><td style="padding:28px 0 8px;text-align:center;">
    <p style="margin:0;font-size:24px;font-weight:700;color:{_INK};font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      {_escape(title)}
    </p>
    <p style="margin:6px 0 0;font-size:13px;color:{_CAPTION};font-style:italic;">
      {_escape(edition_date)}
    </p>
    <p style="margin:10px 0 0;font-size:12px;letter-spacing:0.5px;color:{_CAPTION};">
      {stats_badge}
    </p>
  </td></tr>

  <!-- Thin rule -->
  <tr><td style="padding:12px 40px;"><div style="border-top:1px solid {_WARM_GRAY};"></div></td></tr>

  <!-- Primary Read CTA -->
  <tr><td style="padding:8px 0 20px;text-align:center;">
    <p style="margin:0 0 18px;font-size:16px;line-height:1.7;color:{_INK};">
      Good morning. Your private morning edition is ready to read.
    </p>
    <table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:0 auto;">
      <tr>
        <td align="center" style="background-color:{_EDITION_RED};border:1px solid {_INK};">
          <a href="{safe_read_url}" style="display:inline-block;padding:13px 28px;font-family:'Palatino Linotype',Palatino,Georgia,serif;font-size:15px;font-weight:700;letter-spacing:0.6px;color:{_NEWSPRINT};text-decoration:none;">
            Read Today&rsquo;s Edition &rarr;
          </a>
        </td>
      </tr>
    </table>
  </td></tr>

{headlines_block}
  <!-- Privacy & expiry notice -->
  <tr><td style="padding:0 16px 16px;text-align:center;">
    <p style="margin:0;font-size:12px;color:{_CAPTION};line-height:1.6;">
      This private link expires {expiry_hours} hours after you open it (or after {unopened_days} days if unopened).
    </p>
  </td></tr>

  <!-- Account management links -->
  <tr><td style="padding:0 0 20px;text-align:center;">
    <p style="margin:0;font-size:13px;line-height:1.6;color:{_CAPTION};">
      Manage your subscription from your
      <a href="https://www.paper-boy-news.com/dashboard" style="color:{_EDITION_RED};text-decoration:underline;">Dashboard</a>
      or update sources in
      <a href="https://www.paper-boy-news.com/settings" style="color:{_EDITION_RED};text-decoration:underline;">Settings</a>.
    </p>
  </td></tr>

{_WRAPPER_END}"""


def render_failure_email(title: str, edition_date: str) -> str:
    """Render a branded email notifying the user their edition could not be delivered.

    Args:
        title: Newspaper title (e.g. "Morning Digest").
        edition_date: Human-readable date (e.g. "March 18, 2026").
    """
    return f"""\
{_WRAPPER_START}
  <!-- Content -->
  <tr><td style="padding:28px 0 8px;text-align:center;">
    <p style="margin:0;font-size:24px;font-weight:700;color:{_INK};font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      {_escape(title)}
    </p>
    <p style="margin:6px 0 0;font-size:13px;color:{_CAPTION};font-style:italic;">
      {_escape(edition_date)}
    </p>
  </td></tr>

  <!-- Thin rule -->
  <tr><td style="padding:12px 40px;"><div style="border-top:1px solid {_WARM_GRAY};"></div></td></tr>

  <!-- Body -->
  <tr><td style="padding:4px 0 20px;text-align:center;">
    <p style="margin:0 0 8px;font-size:16px;line-height:1.7;color:{_INK};">
      We weren't able to deliver your edition today.
    </p>
    <p style="margin:0;font-size:16px;line-height:1.7;color:{_INK};">
      We've been notified and are looking into it. Your next edition will arrive on schedule.
    </p>
  </td></tr>

  <!-- Dashboard link -->
  <tr><td style="padding:0 0 20px;text-align:center;">
    <p style="margin:0;font-size:13px;line-height:1.6;color:{_CAPTION};">
      You can also try again from your
      <a href="https://www.paper-boy-news.com/dashboard" style="color:{_EDITION_RED};text-decoration:underline;">dashboard</a>.
    </p>
  </td></tr>

{_WRAPPER_END}"""


def render_empty_edition_email(
    title: str,
    edition_date: str,
    feed_names: list[str],
) -> str:
    """Render the "your sources were quiet today" email.

    Distinct from `render_failure_email` because empty editions are NOT an
    outage — the user's configured feeds simply published nothing publishable
    in the freshness window. This template explicitly calls that out and
    invites the user to broaden their sources rather than implying we're
    broken.

    Args:
        title: Newspaper title (e.g. "Morning Digest").
        edition_date: Human-readable date (e.g. "May 3, 2026").
        feed_names: Names of feeds we tried (for inline display so the user
            can see at a glance which sources came up empty).
    """
    if feed_names:
        feed_items = "".join(
            f'<li style="margin:2px 0;color:{_CAPTION};font-size:12px;">{_escape(n)}</li>'
            for n in feed_names
        )
        feeds_block = f"""\
  <!-- Sources we tried -->
  <tr><td style="padding:4px 40px 16px;">
    <p style="margin:0 0 6px;font-size:11px;color:{_CAPTION};letter-spacing:1px;text-transform:uppercase;text-align:center;">
      Sources we tried
    </p>
    <ul style="margin:0;padding:0;list-style:none;text-align:center;">
      {feed_items}
    </ul>
  </td></tr>
"""
    else:
        feeds_block = ""

    return f"""\
{_WRAPPER_START}
  <!-- Content -->
  <tr><td style="padding:28px 0 8px;text-align:center;">
    <p style="margin:0;font-size:24px;font-weight:700;color:{_INK};font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      {_escape(title)}
    </p>
    <p style="margin:6px 0 0;font-size:13px;color:{_CAPTION};font-style:italic;">
      {_escape(edition_date)}
    </p>
  </td></tr>

  <!-- Thin rule -->
  <tr><td style="padding:12px 40px;"><div style="border-top:1px solid {_WARM_GRAY};"></div></td></tr>

  <!-- Body -->
  <tr><td style="padding:4px 0 16px;text-align:center;">
    <p style="margin:0 0 8px;font-size:16px;line-height:1.7;color:{_INK};">
      Your sources were quiet today.
    </p>
    <p style="margin:0;font-size:14px;line-height:1.7;color:{_CAPTION};">
      Nothing fresh worth printing — your next edition will arrive on schedule.
    </p>
  </td></tr>

{feeds_block}
  <!-- Settings CTA -->
  <tr><td style="padding:0 0 20px;text-align:center;">
    <p style="margin:0;font-size:13px;line-height:1.6;color:{_CAPTION};">
      Want a fuller paper? Add more sources from your
      <a href="https://www.paper-boy-news.com/settings?open=sources" style="color:{_EDITION_RED};text-decoration:underline;">settings</a>.
    </p>
  </td></tr>

{_WRAPPER_END}"""


def render_admin_alert_email(
    record_id: str,
    user_id: str,
    delivery_method: str,
    edition_date: str,
    error_message: str,
) -> str:
    """Render a debug email for the admin when a build or delivery fails.

    Args:
        record_id: delivery_history row ID.
        user_id: user_profiles row ID.
        delivery_method: The delivery method (email, google_drive, local, koreader).
        edition_date: Edition date string (ISO format).
        error_message: The error message (up to 500 chars).
    """
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    return f"""\
{_WRAPPER_START}
  <!-- Content -->
  <tr><td style="padding:28px 0 8px;text-align:center;">
    <p style="margin:0;font-size:20px;font-weight:700;color:{_EDITION_RED};font-family:'Palatino Linotype',Palatino,Georgia,serif;">
      Build / Delivery Failure
    </p>
    <p style="margin:6px 0 0;font-size:13px;color:{_CAPTION};font-style:italic;">
      {_escape(timestamp)}
    </p>
  </td></tr>

  <!-- Thin rule -->
  <tr><td style="padding:12px 40px;"><div style="border-top:1px solid {_WARM_GRAY};"></div></td></tr>

  <!-- Debug details -->
  <tr><td style="padding:4px 20px 20px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:14px;color:{_INK};line-height:1.8;">
      <tr>
        <td style="font-weight:700;padding-right:12px;white-space:nowrap;vertical-align:top;">Record</td>
        <td style="font-family:monospace;font-size:12px;">{_escape(record_id)}</td>
      </tr>
      <tr>
        <td style="font-weight:700;padding-right:12px;white-space:nowrap;vertical-align:top;">User</td>
        <td style="font-family:monospace;font-size:12px;">{_escape(user_id)}</td>
      </tr>
      <tr>
        <td style="font-weight:700;padding-right:12px;white-space:nowrap;vertical-align:top;">Method</td>
        <td>{_escape(delivery_method)}</td>
      </tr>
      <tr>
        <td style="font-weight:700;padding-right:12px;white-space:nowrap;vertical-align:top;">Edition</td>
        <td>{_escape(edition_date)}</td>
      </tr>
      <tr>
        <td style="font-weight:700;padding-right:12px;white-space:nowrap;vertical-align:top;">Error</td>
        <td style="color:{_EDITION_RED};">{_escape(error_message)}</td>
      </tr>
    </table>
  </td></tr>

{_WRAPPER_END}"""
