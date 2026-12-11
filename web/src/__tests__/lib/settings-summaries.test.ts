import { describe, it, expect } from "vitest";
import {
  getSourcesSummary,
  getDeliverySummary,
  getScheduleSummary,
  getPaperSummary,
  getAccountSummary,
  parseReadingTimeMinutes,
  formatReadingTimeMinutes,
} from "@/components/settings-accordion";
import type { Feed } from "@/types";

function makeFeed(overrides: Partial<Feed> = {}): Feed {
  return {
    id: "1",
    userId: "u1",
    name: "Test Feed",
    url: "https://example.com/feed",
    category: "Tech",
    position: 0,
    createdAt: new Date().toISOString(),
    ...overrides,
  };
}

describe("getSourcesSummary", () => {
  it("returns 'No sources yet' for empty feeds", () => {
    expect(getSourcesSummary([])).toBe("No sources yet");
  });

  it("returns singular forms for 1 source, 1 category", () => {
    const feeds = [makeFeed({ category: "Tech" })];
    expect(getSourcesSummary(feeds)).toBe("1 source · 1 category");
  });

  it("returns plural forms for multiple sources and categories", () => {
    const feeds = [
      makeFeed({ id: "1", category: "Tech" }),
      makeFeed({ id: "2", category: "Tech" }),
      makeFeed({ id: "3", category: "World" }),
    ];
    expect(getSourcesSummary(feeds)).toBe("3 sources · 2 categories");
  });

  it("ignores feeds with empty category", () => {
    const feeds = [
      makeFeed({ id: "1", category: "Tech" }),
      makeFeed({ id: "2", category: "" }),
    ];
    expect(getSourcesSummary(feeds)).toBe("2 sources · 1 category");
  });

  it("uses override counts when provided", () => {
    const feeds = [makeFeed({ category: "Tech" })];
    expect(getSourcesSummary(feeds, { count: 5, categoryCount: 3 })).toBe(
      "5 sources · 3 categories"
    );
  });

  it("returns 'No sources yet' when override count is 0", () => {
    const feeds = [makeFeed({ category: "Tech" })];
    expect(getSourcesSummary(feeds, { count: 0, categoryCount: 0 })).toBe(
      "No sources yet"
    );
  });
});

describe("getDeliverySummary", () => {
  it("shows Kindle + Send-to-Kindle for kindle/email", () => {
    expect(getDeliverySummary("kindle", "email")).toBe(
      "Kindle · Send-to-Kindle"
    );
  });

  it("shows Kobo + Google Drive", () => {
    expect(getDeliverySummary("kobo", "google_drive")).toBe(
      "Kobo · Google Drive"
    );
  });

  it("shows Phone, Tablet & Web + Download for other/local", () => {
    expect(getDeliverySummary("other", "local")).toBe(
      "Phone, Tablet & Web · Download"
    );
  });

  it("shows Web Reader for web delivery method on every device", () => {
    expect(getDeliverySummary("other", "web")).toBe(
      "Phone, Tablet & Web · Web Reader"
    );
    expect(getDeliverySummary("kobo", "web")).toBe("Kobo · Web Reader");
    expect(getDeliverySummary("remarkable", "web")).toBe(
      "reMarkable · Web Reader"
    );
    expect(getDeliverySummary("kindle", "web")).toBe("Kindle · Web Reader");
  });

  it("shows reMarkable + Email", () => {
    expect(getDeliverySummary("remarkable", "email")).toBe(
      "reMarkable · Email"
    );
  });

  it("shows Kobo + Wireless sync for koreader", () => {
    expect(getDeliverySummary("kobo", "koreader")).toBe(
      "Kobo · Wireless sync"
    );
  });

  it("shows reMarkable + Wireless sync for koreader", () => {
    expect(getDeliverySummary("remarkable", "koreader")).toBe(
      "reMarkable · Wireless sync"
    );
  });
});

describe("getScheduleSummary", () => {
  it("formats time and timezone labels", () => {
    expect(getScheduleSummary("07:00", "America/New_York")).toBe(
      "7:00 AM · US Eastern (EST)"
    );
  });

  it("normalizes legacy timezone values", () => {
    expect(getScheduleSummary("07:00", "US/Eastern")).toBe(
      "7:00 AM · US Eastern (EST)"
    );
  });

  it("falls back to raw values for unknown entries", () => {
    expect(getScheduleSummary("03:00", "Mars/Olympus")).toBe(
      "03:00 · Mars/Olympus"
    );
  });
});

describe("getPaperSummary", () => {
  it("formats title and reading time", () => {
    expect(
      getPaperSummary({ title: "The Morning Paper", readingTime: 15 })
    ).toBe('"The Morning Paper" · ~15 min');
  });

  it("shows Untitled for empty title", () => {
    expect(
      getPaperSummary({ title: "", readingTime: 10 })
    ).toBe('"Untitled" · ~10 min');
  });
});

describe("reading time parsing and formatting", () => {
  it("parses '20 min' strings without NaN fallback", () => {
    expect(parseReadingTimeMinutes("20 min")).toBe(20);
    expect(parseReadingTimeMinutes("30 min")).toBe(30);
    expect(parseReadingTimeMinutes("15")).toBe(15);
  });

  it("falls back to 20 for invalid or empty values", () => {
    expect(parseReadingTimeMinutes("")).toBe(20);
    expect(parseReadingTimeMinutes("abc")).toBe(20);
    expect(parseReadingTimeMinutes("0 min")).toBe(20);
  });

  it("formats reading time to match userConfigUpdateSchema ('N min')", () => {
    expect(formatReadingTimeMinutes(20)).toBe("20 min");
    expect(formatReadingTimeMinutes(45)).toBe("45 min");
    expect(/^\d+\s+min$/.test(formatReadingTimeMinutes(15))).toBe(true);
  });
});

describe("getAccountSummary", () => {
  it("shows email and Google provider", () => {
    expect(getAccountSummary("user@gmail.com", "google")).toBe(
      "user@gmail.com · Google"
    );
  });

  it("shows email and Email provider", () => {
    expect(getAccountSummary("user@example.com", "email")).toBe(
      "user@example.com · Email"
    );
  });
});
