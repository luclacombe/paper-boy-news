/**
 * Pure helpers and types for the private expiring web edition reader (/read/[token]).
 */

export const WEB_READER_TOKEN_RE = /^[a-f0-9]{64}$/;

export interface WebEditionArticle {
  id: string;
  title: string;
  author: string | null;
  published: string | null;
  url: string;
  domain: string;
  readMinutes: number;
  wordCount: number;
  html: string;
}

export interface WebEditionSection {
  name: string;
  articles: WebEditionArticle[];
}

export interface WebEditionCategory {
  name: string;
  sections: WebEditionSection[];
}

export interface WebEditionContent {
  version: number;
  title: string;
  editionDate: string;
  generatedAt: string;
  articleCount: number;
  sourceCount: number;
  totalReadMinutes: number;
  signOff: string;
  categories: WebEditionCategory[];
}

export interface FlatReaderArticle extends WebEditionArticle {
  categoryName: string;
  sectionName: string;
  index: number;
}

export function isValidReadToken(token: string): boolean {
  return typeof token === "string" && WEB_READER_TOKEN_RE.test(token);
}

function toDate(value: Date | string): Date {
  return value instanceof Date ? value : new Date(value);
}

export function isWebEditionExpired(
  row: { expiresAt: Date | string; purgedAt: Date | string | null },
  now: Date = new Date()
): boolean {
  if (row.purgedAt != null) {
    return true;
  }
  const expires = toDate(row.expiresAt);
  if (Number.isNaN(expires.getTime())) {
    return true;
  }
  return expires.getTime() <= now.getTime();
}

export function formatExpiryCountdown(
  expiresAt: Date | string,
  hasOpened: boolean,
  now: Date = new Date()
): string {
  const expires = toDate(expiresAt);
  const diffMs = expires.getTime() - now.getTime();

  if (Number.isNaN(diffMs) || diffMs <= 0) {
    return "Expired";
  }

  const minuteMs = 60_000;
  const hourMs = 3_600_000;
  const dayMs = 86_400_000;

  if (diffMs < hourMs) {
    const minutes = Math.max(1, Math.ceil(diffMs / minuteMs));
    return `Expires in ${minutes}m`;
  }

  if (diffMs < dayMs) {
    const hours = Math.floor(diffMs / hourMs);
    return `Expires in ${hours}h`;
  }

  if (hasOpened) {
    // Opened editions cap at 24h; display hours cleanly if right at the 24h boundary.
    const hours = Math.ceil(diffMs / hourMs);
    return `Expires in ${hours}h`;
  }

  const days = Math.floor(diffMs / dayMs);
  return `Expires in ${days}d (24h once opened)`;
}

export function flattenEditionArticles(
  content: WebEditionContent
): FlatReaderArticle[] {
  const flat: FlatReaderArticle[] = [];
  for (const category of content.categories ?? []) {
    for (const section of category.sections ?? []) {
      for (const article of section.articles ?? []) {
        flat.push({
          ...article,
          categoryName: category.name,
          sectionName: section.name,
          index: flat.length,
        });
      }
    }
  }
  return flat;
}

export function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url || typeof url !== "string") {
    return false;
  }
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

const IMG_TAG_RE = /<img\b[^>]*>/gi;
const SRC_ATTR_RE = /\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')/i;
const LOADING_ATTR_RE = /\bloading\s*=/i;
const EMPTY_FIGURE_RE =
  /<figure\b[^>]*>\s*(?:<figcaption\b[^>]*>[\s\S]*?<\/figcaption>\s*)?<\/figure>/gi;

/**
 * Replace `pb-img:{filename}` placeholders in sanitized article HTML with
 * short-lived signed URLs. Removes any `<img>` tag whose key is missing or
 * unsafe so broken image icons never appear.
 */
export function replaceImagePlaceholders(
  html: string,
  signedUrlMap: Record<string, string>
): string {
  if (!html) {
    return "";
  }

  let removedAny = false;

  const replaced = html.replace(IMG_TAG_RE, (tag) => {
    const srcMatch = tag.match(SRC_ATTR_RE);
    if (!srcMatch) {
      return tag;
    }
    const rawSrc = (srcMatch[1] ?? srcMatch[2] ?? "").trim();

    if (rawSrc.startsWith("__paperboy_img_")) {
      removedAny = true;
      return "";
    }

    if (!rawSrc.startsWith("pb-img:")) {
      return tag;
    }

    const key = rawSrc.slice("pb-img:".length);
    const hasKey = Object.prototype.hasOwnProperty.call(signedUrlMap, key);
    const signedUrl = hasKey ? signedUrlMap[key] : undefined;

    if (!signedUrl || !isSafeHttpUrl(signedUrl)) {
      removedAny = true;
      return "";
    }

    const escapedUrl = escapeHtmlAttr(signedUrl);
    let updatedTag = tag.replace(SRC_ATTR_RE, `src="${escapedUrl}"`);

    if (!LOADING_ATTR_RE.test(updatedTag)) {
      updatedTag = updatedTag.replace(/(\s*\/?>)$/, ' loading="lazy"$1');
    }

    return updatedTag;
  });

  if (!removedAny) {
    return replaced;
  }

  return replaced.replace(EMPTY_FIGURE_RE, (fig) =>
    /<img\b/i.test(fig) ? fig : ""
  );
}

/**
 * Format an ISO `YYYY-MM-DD` edition date into a broadsheet dateline
 * without timezone drift.
 */
export function formatEditionLongDate(editionDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(editionDate.trim());
  if (!match) {
    return editionDate;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  return dt.toLocaleDateString("en-US", {
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
}
