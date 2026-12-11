import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { NextRequest } from "next/server";
import {
  checkSsrf,
  isPrivateIp,
  extractXmlFeedTitle,
  parseFeedBody,
} from "@/lib/feed-validator";

// Mock Supabase auth for POST /api/feeds/validate
const mockGetUser = vi.fn();
vi.mock("@/lib/supabase/server", () => ({
  createClient: () =>
    Promise.resolve({
      auth: {
        getUser: () => mockGetUser(),
      },
    }),
}));

// Mock DNS resolution so public hosts resolve cleanly and evil hosts can be tested
const mockResolve4 = vi.fn();
const mockResolve6 = vi.fn();
vi.mock("node:dns/promises", () => ({
  resolve4: (...args: unknown[]) => mockResolve4(...args),
  resolve6: (...args: unknown[]) => mockResolve6(...args),
}));

describe("isPrivateIp & checkSsrf", () => {
  it("blocks private IPv4, link-local, loopback, CGNAT, and IPv4-mapped IPv6", () => {
    expect(isPrivateIp("127.0.0.1")).toBe(true);
    expect(isPrivateIp("10.0.0.1")).toBe(true);
    expect(isPrivateIp("172.16.0.1")).toBe(true);
    expect(isPrivateIp("192.168.1.1")).toBe(true);
    expect(isPrivateIp("169.254.169.254")).toBe(true);
    expect(isPrivateIp("100.64.0.1")).toBe(true);
    expect(isPrivateIp("::1")).toBe(true);
    expect(isPrivateIp("::ffff:127.0.0.1")).toBe(true);
    expect(isPrivateIp("fe80::1")).toBe(true);
    expect(isPrivateIp("fc00::1")).toBe(true);
    expect(isPrivateIp("93.184.216.34")).toBe(false);
  });

  it("blocks literal private IP URLs without needing DNS", async () => {
    expect(await checkSsrf("http://169.254.169.254/latest/meta-data")).toContain(
      "URL not allowed"
    );
    expect(await checkSsrf("http://127.0.0.1:8080/feed.xml")).toContain(
      "URL not allowed"
    );
    expect(await checkSsrf("http://sub.localhost/feed.xml")).toContain(
      "URL not allowed"
    );
  });
});

describe("extractXmlFeedTitle & parseFeedBody", () => {
  it("strips CDATA wrappers and decodes XML entities in <title>", () => {
    const xml = `<?xml version="1.0"?>
      <rss version="2.0"><channel>
        <title><![CDATA[The Atlantic — News &amp; Ideas]]></title>
        <item><title>Story 1</title></item>
      </channel></rss>`;
    expect(extractXmlFeedTitle(xml)).toBe("The Atlantic — News & Ideas");
    const parsed = parseFeedBody(xml, "application/rss+xml", "https://theatlantic.com/feed");
    expect(parsed).toEqual({
      valid: true,
      name: "The Atlantic — News & Ideas",
      error: null,
    });
  });

  it("accepts WordPress REST JSON post arrays", () => {
    const body = JSON.stringify([
      { id: 1, title: { rendered: "Post 1" }, link: "https://thehill.com/p/1" },
    ]);
    const parsed = parseFeedBody(
      body,
      "application/json; charset=utf-8",
      "https://www.thehill.com/wp-json/wp/v2/posts"
    );
    expect(parsed).toEqual({
      valid: true,
      name: "thehill.com",
      error: null,
    });
  });

  it("accepts ESPN JSON feeds with headlines array", () => {
    const body = JSON.stringify({
      header: "ESPN Top Headlines",
      headlines: [{ id: 1, headline: "Game 7" }],
    });
    const parsed = parseFeedBody(
      body,
      "application/json",
      "https://content.core.api.espn.com/v1/sports/news"
    );
    expect(parsed).toEqual({
      valid: true,
      name: "ESPN Top Headlines",
      error: null,
    });
  });

  it("rejects empty JSON feed arrays", () => {
    const parsed = parseFeedBody(
      JSON.stringify({ headlines: [] }),
      "application/json",
      "https://content.core.api.espn.com/v1/sports/news"
    );
    expect(parsed.valid).toBe(false);
    expect(parsed.error).toBe("No articles found in feed");
  });
});

describe("POST /api/feeds/validate (SSRF redirect protection)", () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetUser.mockResolvedValue({ data: { user: { id: "auth-1" } } });
    mockResolve4.mockResolvedValue(["93.184.216.34"]);
    mockResolve6.mockResolvedValue([]);
  });

  afterEach(() => {
    global.fetch = originalFetch;
  });

  it("blocks an HTTP redirect from a public URL to a private/metadata IP", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(null, {
        status: 302,
        headers: { location: "http://169.254.169.254/latest/meta-data/" },
      })
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const { POST } = await import("@/app/api/feeds/validate/route");
    const req = new NextRequest("http://localhost:3000/api/feeds/validate", {
      method: "POST",
      body: JSON.stringify({ url: "https://public.example.com/feed.xml" }),
      headers: { "Content-Type": "application/json" },
    });

    const res = await POST(req);
    const json = await res.json();

    expect(json.valid).toBe(false);
    expect(json.error).toContain("URL not allowed");
    // Must NEVER issue a second fetch to the private redirect target
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ redirect: "manual" });
  });

  it("stops after 5 redirect hops", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) =>
      Promise.resolve(
        new Response(null, {
          status: 302,
          headers: { location: `${url}?hop=1` },
        })
      )
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const { POST } = await import("@/app/api/feeds/validate/route");
    const req = new NextRequest("http://localhost:3000/api/feeds/validate", {
      method: "POST",
      body: JSON.stringify({ url: "https://public.example.com/loop" }),
      headers: { "Content-Type": "application/json" },
    });

    const res = await POST(req);
    const json = await res.json();

    expect(json.valid).toBe(false);
    expect(json.error).toBe("Too many redirects");
    expect(fetchMock).toHaveBeenCalledTimes(6);
  });

  it("follows safe public redirects and returns CDATA title", async () => {
    const rssXml = `<rss version="2.0"><channel><title><![CDATA[Daily Dispatch]]></title><item><title>Hello</title></item></channel></rss>`;
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(null, {
          status: 301,
          headers: { location: "https://feeds.example.com/rss.xml" },
        })
      )
      .mockResolvedValueOnce(
        new Response(rssXml, {
          status: 200,
          headers: { "content-type": "application/rss+xml" },
        })
      );
    global.fetch = fetchMock as unknown as typeof fetch;

    const { POST } = await import("@/app/api/feeds/validate/route");
    const req = new NextRequest("http://localhost:3000/api/feeds/validate", {
      method: "POST",
      body: JSON.stringify({ url: "https://example.com/feed" }),
      headers: { "Content-Type": "application/json" },
    });

    const res = await POST(req);
    const json = await res.json();

    expect(json).toEqual({
      valid: true,
      name: "Daily Dispatch",
      error: null,
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
