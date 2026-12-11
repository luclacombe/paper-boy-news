import { describe, it, expect } from "vitest";
import { computeBudgetBarMetrics } from "@/components/budget-bar";

describe("BudgetBar metrics", () => {
  it("returns green when sources fill >= 80% of budget", () => {
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 25,
        budgetMinutes: 30,
        sourceCount: 3,
        avgArticleMin: 3,
        dailyArticles: 10,
        hasStats: true,
      }).barColor
    ).toBe("bg-delivered");

    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 30,
        budgetMinutes: 30,
        sourceCount: 3,
        avgArticleMin: 3,
        dailyArticles: 10,
        hasStats: true,
      }).barColor
    ).toBe("bg-delivered");
  });

  it("returns amber for ratio >= 0.5 and < 0.8", () => {
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 15,
        budgetMinutes: 30,
        sourceCount: 3,
        avgArticleMin: 3,
        dailyArticles: 5,
        hasStats: true,
      }).barColor
    ).toBe("bg-building");
  });

  it("returns red for ratio < 0.5", () => {
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 5,
        budgetMinutes: 30,
        sourceCount: 2,
        avgArticleMin: 3,
        dailyArticles: 2,
        hasStats: true,
      }).barColor
    ).toBe("bg-edition-red");
  });

  it("caps paper minutes at budget when sources produce enough", () => {
    const metrics = computeBudgetBarMetrics({
      sourceOutputMinutes: 150,
      budgetMinutes: 20,
      sourceCount: 5,
      avgArticleMin: 3,
      dailyArticles: 50,
      hasStats: true,
    });
    expect(metrics.paperMinutes).toBe(20);
  });

  it("shows raw output when sources produce less than budget", () => {
    const metrics = computeBudgetBarMetrics({
      sourceOutputMinutes: 12.4,
      budgetMinutes: 20,
      sourceCount: 2,
      avgArticleMin: 3,
      dailyArticles: 4,
      hasStats: true,
    });
    expect(metrics.paperMinutes).toBe(12);
  });

  it("computes maxArticles directly from budgetMinutes (no +5m overshoot)", () => {
    // 10m budget, 5m articles -> 2 (NOT 3)
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 30,
        budgetMinutes: 10,
        sourceCount: 2,
        avgArticleMin: 5,
        dailyArticles: 6,
        hasStats: true,
      }).maxArticles
    ).toBe(2);

    // 20m budget, 3m articles -> 6 (NOT 8)
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 60,
        budgetMinutes: 20,
        sourceCount: 3,
        avgArticleMin: 3,
        dailyArticles: 20,
        hasStats: true,
      }).maxArticles
    ).toBe(6);

    // 5m budget, 4m articles -> 1 (NOT 2)
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 20,
        budgetMinutes: 5,
        sourceCount: 2,
        avgArticleMin: 4,
        dailyArticles: 5,
        hasStats: true,
      }).maxArticles
    ).toBe(1);
  });

  it("shows '~N selected' when more articles than budget fits", () => {
    const { pipeline } = computeBudgetBarMetrics({
      sourceOutputMinutes: 75,
      budgetMinutes: 20,
      sourceCount: 4,
      avgArticleMin: 3,
      dailyArticles: 25,
      hasStats: true,
    });
    expect(pipeline).toEqual({
      articles: "~25 articles",
      picked: "~6 selected",
      paper: "20m paper",
    });
  });

  it("shows 'all selected' when articles fit within budget", () => {
    const { pipeline } = computeBudgetBarMetrics({
      sourceOutputMinutes: 20,
      budgetMinutes: 20,
      sourceCount: 2,
      avgArticleMin: 4,
      dailyArticles: 5,
      hasStats: true,
    });
    expect(pipeline!.picked).toBe("all selected");
  });

  it("shows shortfall and under-filled nudge when daily output < 50% of budget", () => {
    const metrics = computeBudgetBarMetrics({
      sourceOutputMinutes: 8,
      budgetMinutes: 20,
      sourceCount: 2,
      avgArticleMin: 3,
      dailyArticles: 3,
      hasStats: true,
    });
    expect(metrics.pipeline).toEqual({
      articles: "~3 articles",
      picked: "all selected",
      paper: "8m of 20m",
    });
    expect(metrics.underfilledNudge).toBe(
      "Your sources average ~8m/day — add a daily source or lower your target."
    );
  });

  it("does not show under-filled nudge when output is >= 50% of budget or 0", () => {
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 10,
        budgetMinutes: 20,
        sourceCount: 2,
        avgArticleMin: 3,
        dailyArticles: 4,
        hasStats: true,
      }).underfilledNudge
    ).toBeNull();

    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 0,
        budgetMinutes: 20,
        sourceCount: 2,
        avgArticleMin: 3,
        dailyArticles: 0,
        hasStats: true,
      }).underfilledNudge
    ).toBeNull();
  });

  it("returns null pipeline when no daily articles", () => {
    const metrics = computeBudgetBarMetrics({
      sourceOutputMinutes: 0,
      budgetMinutes: 20,
      sourceCount: 2,
      avgArticleMin: 3,
      dailyArticles: 0,
      hasStats: true,
    });
    expect(metrics.pipeline).toBeNull();
  });

  it("handles singular article", () => {
    const { pipeline } = computeBudgetBarMetrics({
      sourceOutputMinutes: 3,
      budgetMinutes: 20,
      sourceCount: 1,
      avgArticleMin: 3,
      dailyArticles: 1,
      hasStats: true,
    });
    expect(pipeline!.articles).toBe("~1 article");
  });

  it("warns when sources exceed max articles", () => {
    // 6 sources, 15m budget / 5m avg = 3 max articles -> 3 sources without room
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 60,
        budgetMinutes: 15,
        sourceCount: 6,
        avgArticleMin: 5,
        dailyArticles: 12,
        hasStats: true,
      }).sourcesWithoutRoom
    ).toBe(3);

    // 3 sources, room for 3 articles -> 0
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 60,
        budgetMinutes: 15,
        sourceCount: 3,
        avgArticleMin: 5,
        dailyArticles: 12,
        hasStats: true,
      }).sourcesWithoutRoom
    ).toBe(0);

    // Can't fill budget -> no warning
    expect(
      computeBudgetBarMetrics({
        sourceOutputMinutes: 10,
        budgetMinutes: 15,
        sourceCount: 6,
        avgArticleMin: 5,
        dailyArticles: 2,
        hasStats: true,
      }).sourcesWithoutRoom
    ).toBe(0);
  });
});
