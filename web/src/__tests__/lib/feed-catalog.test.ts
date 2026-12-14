import { describe, it, expect } from "vitest";
import {
  getAllCatalogFeedUrls,
  getAllFeeds,
  getBundles,
  getCategories,
  getFeedsForBundle,
} from "@/lib/feed-catalog";

describe("feed catalog integrity", () => {
  it("every bundle feed id resolves to a catalog feed", () => {
    // getFeedsForBundle() silently drops unknown ids, so a renamed or removed
    // feed would quietly shrink a starter bundle without this check.
    const allFeeds = getAllFeeds();
    for (const bundle of getBundles()) {
      for (const id of bundle.feeds) {
        expect(allFeeds.has(id), `bundle "${bundle.name}" references unknown feed "${id}"`).toBe(true);
      }
      expect(getFeedsForBundle(bundle.name)).toHaveLength(bundle.feeds.length);
    }
  });

  it("feed ids and urls are unique", () => {
    const feeds = getCategories().flatMap((c) => c.feeds);
    const ids = feeds.map((f) => f.id);
    const urls = feeds.map((f) => f.url);
    expect(new Set(ids).size).toBe(ids.length);
    expect(new Set(urls).size).toBe(urls.length);
    expect(getAllCatalogFeedUrls().size).toBe(urls.length);
  });

  it("every category has at least 2 feeds", () => {
    for (const category of getCategories()) {
      expect(
        category.feeds.length,
        `category "${category.name}" has only ${category.feeds.length} feed(s)`
      ).toBeGreaterThanOrEqual(2);
    }
  });

  it("every starter bundle has at least 4 feeds", () => {
    for (const bundle of getBundles()) {
      expect(
        bundle.feeds.length,
        `bundle "${bundle.name}" has only ${bundle.feeds.length} feed(s)`
      ).toBeGreaterThanOrEqual(4);
    }
  });

  it("every feed has valid http(s) url, name, and description", () => {
    for (const feed of getAllFeeds().values()) {
      expect(feed.name.trim().length, `feed "${feed.id}" missing name`).toBeGreaterThan(0);
      expect(feed.description.trim().length, `feed "${feed.id}" missing description`).toBeGreaterThan(0);
      expect(feed.url, `feed "${feed.id}" has invalid url`).toMatch(/^https?:\/\//);
    }
  });

  it("includes restored and upgraded sources", () => {
    const allFeeds = getAllFeeds();
    expect(allFeeds.get("espn")?.url).toBe(
      "https://content.core.api.espn.com/v1/sports/news?limit=20"
    );
    expect(allFeeds.get("inside-climate-news")?.url).toBe(
      "https://insideclimatenews.org/wp-json/wp/v2/posts?per_page=15&_embed"
    );
    expect(allFeeds.get("the-hill")?.url).toBe(
      "https://thehill.com/wp-json/wp/v2/posts?per_page=15&_embed"
    );
    for (const id of [
      "pbs-newshour-world",
      "france-24",
      "rest-of-world",
      "semafor",
      "guardian-business",
      "the-19th",
      "pew-research",
      "guardian-sport",
      "yale-e360",
      "canary-media",
      "dpreview",
      "guardian-fashion",
      "guardian-food",
      "punch",
      "aeon",
      "colossal",
      "guardian-opinion",
    ]) {
      expect(allFeeds.has(id), `expected catalog feed "${id}"`).toBe(true);
    }
    for (const removedId of ["nature-news", "project-syndicate"]) {
      expect(allFeeds.has(removedId), `removed feed "${removedId}" should not be in catalog`).toBe(false);
    }
  });
});
