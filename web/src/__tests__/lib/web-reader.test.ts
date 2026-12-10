import { describe, it, expect } from "vitest";
import {
  WEB_READER_TOKEN_RE,
  isValidReadToken,
  isWebEditionExpired,
  formatExpiryCountdown,
  flattenEditionArticles,
  replaceImagePlaceholders,
  isSafeHttpUrl,
  formatEditionLongDate,
  type WebEditionContent,
} from "@/lib/web-reader";

const SAMPLE_EDITION: WebEditionContent = {
  version: 1,
  title: "Morning Digest",
  editionDate: "2026-12-10",
  generatedAt: "2026-12-10T06:00:00Z",
  articleCount: 3,
  sourceCount: 2,
  totalReadMinutes: 8,
  signOff: "You're all caught up. Go start your day.",
  categories: [
    {
      name: "World News",
      sections: [
        {
          name: "BBC News",
          articles: [
            {
              id: "art-0",
              title: "First Headline",
              author: "Alice",
              published: "December 10, 2026",
              url: "https://bbc.com/first",
              domain: "bbc.com",
              readMinutes: 3,
              wordCount: 700,
              html: "<p>First</p>",
            },
            {
              id: "art-1",
              title: "Second Headline",
              author: null,
              published: null,
              url: "https://bbc.com/second",
              domain: "bbc.com",
              readMinutes: 2,
              wordCount: 450,
              html: "<p>Second</p>",
            },
          ],
        },
      ],
    },
    {
      name: "Technology",
      sections: [
        {
          name: "Ars Technica",
          articles: [
            {
              id: "art-2",
              title: "Third Headline",
              author: "Bob",
              published: "December 10, 2026",
              url: "https://arstechnica.com/third",
              domain: "arstechnica.com",
              readMinutes: 3,
              wordCount: 650,
              html: "<p>Third</p>",
            },
          ],
        },
      ],
    },
  ],
};

describe("isValidReadToken", () => {
  it("accepts a 64-character lowercase hex token", () => {
    const valid = "0123456789abcdef".repeat(4);
    expect(WEB_READER_TOKEN_RE.test(valid)).toBe(true);
    expect(isValidReadToken(valid)).toBe(true);
  });

  it("rejects uppercase, wrong length, or non-hex strings", () => {
    expect(isValidReadToken("A".repeat(64))).toBe(false);
    expect(isValidReadToken("a".repeat(63))).toBe(false);
    expect(isValidReadToken("a".repeat(65))).toBe(false);
    expect(isValidReadToken("g".repeat(64))).toBe(false);
    expect(isValidReadToken("")).toBe(false);
    expect(isValidReadToken("../etc/passwd")).toBe(false);
  });
});

describe("isWebEditionExpired", () => {
  const now = new Date("2026-12-10T12:00:00Z");

  it("returns false when expiresAt is in the future and purgedAt is null", () => {
    expect(
      isWebEditionExpired(
        { expiresAt: new Date("2026-12-11T12:00:00Z"), purgedAt: null },
        now
      )
    ).toBe(false);
  });

  it("returns true when purgedAt is set even if expiresAt is future", () => {
    expect(
      isWebEditionExpired(
        {
          expiresAt: new Date("2026-12-15T12:00:00Z"),
          purgedAt: new Date("2026-12-10T11:00:00Z"),
        },
        now
      )
    ).toBe(true);
  });

  it("returns true when expiresAt is in the past or equal to now", () => {
    expect(
      isWebEditionExpired(
        { expiresAt: "2026-12-10T12:00:00Z", purgedAt: null },
        now
      )
    ).toBe(true);
    expect(
      isWebEditionExpired(
        { expiresAt: "2026-12-09T12:00:00Z", purgedAt: null },
        now
      )
    ).toBe(true);
  });
});

describe("formatExpiryCountdown", () => {
  const now = new Date("2026-12-10T12:00:00Z");

  it("formats opened edition with hours remaining", () => {
    const expires = new Date(now.getTime() + 23.5 * 3_600_000);
    expect(formatExpiryCountdown(expires, true, now)).toBe("Expires in 23h");
  });

  it("formats unopened multi-day edition with 24h-once-opened hint", () => {
    const expires = new Date(now.getTime() + 6.5 * 86_400_000);
    expect(formatExpiryCountdown(expires, false, now)).toBe(
      "Expires in 6d (24h once opened)"
    );
  });

  it("formats under-one-hour remaining in minutes", () => {
    const expires = new Date(now.getTime() + 42 * 60_000);
    expect(formatExpiryCountdown(expires, true, now)).toBe("Expires in 42m");
  });

  it("returns Expired when past due", () => {
    const expires = new Date(now.getTime() - 1000);
    expect(formatExpiryCountdown(expires, true, now)).toBe("Expired");
  });
});

describe("flattenEditionArticles", () => {
  it("flattens categories and sections with sequential indices", () => {
    const flat = flattenEditionArticles(SAMPLE_EDITION);
    expect(flat).toHaveLength(3);
    expect(flat.map((a) => [a.index, a.id, a.categoryName, a.sectionName])).toEqual([
      [0, "art-0", "World News", "BBC News"],
      [1, "art-1", "World News", "BBC News"],
      [2, "art-2", "Technology", "Ars Technica"],
    ]);
  });
});

describe("replaceImagePlaceholders", () => {
  it("replaces pb-img placeholders with escaped signed URLs and adds lazy loading", () => {
    const html =
      '<p>Lead</p><figure><img src="pb-img:img_000.jpg" alt="Photo"/><figcaption>Cap</figcaption></figure>';
    const result = replaceImagePlaceholders(html, {
      "img_000.jpg":
        "https://storage.example.com/signed/img_000.jpg?token=abc&sig=123",
    });

    expect(result).toContain(
      'src="https://storage.example.com/signed/img_000.jpg?token=abc&amp;sig=123"'
    );
    expect(result).toContain('loading="lazy"');
    expect(result).toContain("<figcaption>Cap</figcaption>");
    expect(result).not.toContain("pb-img:");
  });

  it("removes img tags and empty figures when signed URL is missing or unsafe", () => {
    const html =
      '<p>Before</p>' +
      '<figure><img src="pb-img:missing.jpg" alt="Missing"/><figcaption>Gone</figcaption></figure>' +
      '<img src="pb-img:evil.jpg" alt="Bad">' +
      '<img src="__paperboy_img_5__" alt="Leftover">' +
      "<p>After</p>";

    const result = replaceImagePlaceholders(html, {
      "evil.jpg": "javascript:alert(1)",
    });

    expect(result).not.toContain("<img");
    expect(result).not.toContain("<figure");
    expect(result).toContain("<p>Before</p>");
    expect(result).toContain("<p>After</p>");
  });

  it("protects against prototype key lookup (e.g. constructor / toString)", () => {
    const html = '<img src="pb-img:toString" alt="proto"/>';
    const result = replaceImagePlaceholders(html, {});
    expect(result).toBe("");
  });
});

describe("isSafeHttpUrl", () => {
  it("accepts http and https URLs", () => {
    expect(isSafeHttpUrl("https://example.com/story")).toBe(true);
    expect(isSafeHttpUrl("http://example.com/story")).toBe(true);
  });

  it("rejects javascript, data, empty, and malformed URLs", () => {
    expect(isSafeHttpUrl("javascript:alert(1)")).toBe(false);
    expect(isSafeHttpUrl("data:text/html,hi")).toBe(false);
    expect(isSafeHttpUrl("not a url")).toBe(false);
    expect(isSafeHttpUrl("")).toBe(false);
    expect(isSafeHttpUrl(null)).toBe(false);
    expect(isSafeHttpUrl(undefined)).toBe(false);
  });
});

describe("formatEditionLongDate", () => {
  it("formats ISO dates without timezone shift", () => {
    expect(formatEditionLongDate("2026-12-10")).toBe(
      "Thursday, December 10, 2026"
    );
  });

  it("returns raw string for non-ISO dates", () => {
    expect(formatEditionLongDate("December 10, 2026")).toBe(
      "December 10, 2026"
    );
  });
});
