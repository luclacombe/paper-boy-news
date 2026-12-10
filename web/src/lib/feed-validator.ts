import { isIP } from "node:net";

export interface FeedParseResult {
  valid: boolean;
  name: string | null;
  error: string | null;
}

export type DnsResolver = {
  resolve4: (hostname: string) => Promise<string[]>;
  resolve6: (hostname: string) => Promise<string[]>;
};

const SSRF_BLOCKED_MSG =
  "URL not allowed: only public HTTP/HTTPS URLs are accepted";

const LOCALHOST_ALIASES = new Set([
  "localhost",
  "0.0.0.0",
  "[::]",
  "[::1]",
  "127.0.0.1",
  "::1",
]);

export function isPrivateIp(rawIp: string): boolean {
  const ip = rawIp.trim().toLowerCase().replace(/^\[|\]$/g, "");

  // Handle IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1 or ::ffff:10.0.0.1)
  if (ip.startsWith("::ffff:")) {
    const mapped = ip.slice("::ffff:".length);
    if (mapped.includes(".")) {
      return isPrivateIp(mapped);
    }
  }

  // IPv4 private / reserved ranges
  if (
    ip.startsWith("10.") ||
    ip.startsWith("192.168.") ||
    ip.startsWith("127.") ||
    ip.startsWith("0.")
  ) {
    return true;
  }
  if (ip.startsWith("172.")) {
    const second = parseInt(ip.split(".")[1], 10);
    if (second >= 16 && second <= 31) return true;
  }
  // Carrier-grade NAT (100.64.0.0/10)
  if (ip.startsWith("100.")) {
    const second = parseInt(ip.split(".")[1], 10);
    if (second >= 64 && second <= 127) return true;
  }
  // Link-local
  if (ip.startsWith("169.254.")) return true;
  // Loopback / unspecified
  if (ip === "0.0.0.0" || ip === "::1" || ip === "::") return true;
  // IPv6 private / link-local
  if (ip.startsWith("fc") || ip.startsWith("fd") || ip.startsWith("fe80")) {
    return true;
  }

  return false;
}

/**
 * SSRF protection — reject private IPs, localhost, non-HTTP schemes.
 * Checks literal IP hostnames as well as resolved A/AAAA records.
 */
export async function checkSsrf(
  url: string,
  dnsResolver?: DnsResolver
): Promise<string | null> {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return "Invalid URL";
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return SSRF_BLOCKED_MSG;
  }

  const hostname = parsed.hostname.toLowerCase();
  if (!hostname) return "Invalid URL";

  if (LOCALHOST_ALIASES.has(hostname) || hostname.endsWith(".localhost")) {
    return SSRF_BLOCKED_MSG;
  }

  const strippedHost = hostname.replace(/^\[|\]$/g, "");
  if (isIP(strippedHost) !== 0) {
    return isPrivateIp(strippedHost) ? SSRF_BLOCKED_MSG : null;
  }

  // DNS resolution + private IP check
  try {
    const resolver = dnsResolver ?? (await import("node:dns/promises"));

    const ips: string[] = [];
    try {
      ips.push(...(await resolver.resolve4(hostname)));
    } catch {
      /* no A records */
    }
    try {
      ips.push(...(await resolver.resolve6(hostname)));
    } catch {
      /* no AAAA records */
    }

    for (const ip of ips) {
      if (isPrivateIp(ip)) {
        return SSRF_BLOCKED_MSG;
      }
    }
  } catch {
    // DNS resolution failed — let the fetch handle the error
  }

  return null;
}

function decodeXmlEntities(text: string): string {
  return text
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&#x27;/gi, "'");
}

/** Extract feed title from XML, stripping optional CDATA wrappers and basic entities. */
export function extractXmlFeedTitle(xml: string): string | null {
  const titleMatch = xml.match(
    /<title[^>]*>\s*(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?\s*<\/title>/i
  );
  const raw = titleMatch?.[1]?.trim();
  if (!raw) return null;
  const cleaned = decodeXmlEntities(raw).replace(/\s+/g, " ").trim();
  return cleaned || null;
}

function hostnameFallback(url: string): string | null {
  try {
    return new URL(url).hostname.replace(/^www\./, "") || null;
  } catch {
    return null;
  }
}

/** Validate an RSS/Atom XML body or a supported JSON feed body (WP REST, ESPN, JSON Feed). */
export function parseFeedBody(
  text: string,
  contentType: string | null,
  sourceUrl: string
): FeedParseResult {
  const ct = (contentType ?? "").toLowerCase();
  const trimmed = text.trim();

  const looksLikeJson =
    ct.includes("application/json") ||
    ct.includes("application/feed+json") ||
    trimmed.startsWith("{") ||
    trimmed.startsWith("[");

  if (looksLikeJson) {
    try {
      const parsed: unknown = JSON.parse(trimmed);

      // WordPress REST API posts array (wp/v2/posts)
      if (Array.isArray(parsed)) {
        if (parsed.length === 0) {
          return { valid: false, name: null, error: "No articles found in feed" };
        }
        const first = parsed[0];
        if (
          first &&
          typeof first === "object" &&
          ("title" in first || "link" in first || "content" in first)
        ) {
          return {
            valid: true,
            name: hostnameFallback(sourceUrl),
            error: null,
          };
        }
      } else if (parsed && typeof parsed === "object") {
        const obj = parsed as Record<string, unknown>;

        // ESPN JSON news API ({ headlines: [...] })
        if (Array.isArray(obj.headlines)) {
          if (obj.headlines.length === 0) {
            return { valid: false, name: null, error: "No articles found in feed" };
          }
          const header =
            typeof obj.header === "string" && obj.header.trim()
              ? obj.header.trim()
              : hostnameFallback(sourceUrl);
          return { valid: true, name: header, error: null };
        }

        // Standard JSON Feed ({ version, title, items: [...] })
        if (Array.isArray(obj.items)) {
          if (obj.items.length === 0) {
            return { valid: false, name: null, error: "No articles found in feed" };
          }
          const title =
            typeof obj.title === "string" && obj.title.trim()
              ? obj.title.trim()
              : hostnameFallback(sourceUrl);
          return { valid: true, name: title, error: null };
        }
      }
    } catch {
      // Not valid JSON — fall through to RSS/Atom check
    }
  }

  // Check for RSS or Atom markers
  const isRss =
    text.includes("<rss") ||
    text.includes("<feed") ||
    text.includes("<channel");
  if (!isRss) {
    return {
      valid: false,
      name: null,
      error: "No RSS or Atom feed found at this URL",
    };
  }

  const name = extractXmlFeedTitle(text);

  // Check for at least one item/entry
  const hasItems = text.includes("<item") || text.includes("<entry");
  if (!hasItems) {
    return {
      valid: false,
      name: null,
      error: "No articles found in feed",
    };
  }

  return { valid: true, name, error: null };
}
