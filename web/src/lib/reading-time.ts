/** Maps reading time (minutes) to total article budget. */
const READING_TIME_MAP: Record<number, number> = {
  5: 2,
  10: 3,
  15: 5,
  20: 7,
  30: 10,
  45: 15,
  60: 20,
};

export const READING_TIME_OPTIONS = [5, 10, 15, 20, 30, 45, 60];

export function readingTimeToArticleBudget(minutes: number): number {
  return READING_TIME_MAP[minutes] ?? 7;
}

/** Returns recommended source count range [min, max] for a given budget. */
export function recommendedSourceRange(
  budget: number
): [number, number] {
  return [Math.max(1, Math.ceil(budget * 0.5)), Math.min(20, Math.max(2, budget * 2))];
}

import type { FeedStat, FeedHealthStatus } from "@/types";

export interface SourceHealthInfo {
  status: FeedHealthStatus;
  isIssue: boolean;
  label: string | null;
  tooltip: string | null;
}

/**
 * Effective daily article rate for a source, preferring extractable volume
 * over raw RSS volume and treating broken sources with 0 extractable articles as 0.
 */
export function effectiveArticlesPerDay(stat: FeedStat): number {
  if (stat.extractablePerDay != null) {
    if (stat.extractablePerDay > 0) return stat.extractablePerDay;
    if (stat.healthStatus === "broken") return 0;
  }
  return stat.articlesPerDay;
}

/**
 * Effective daily reading minutes for a source, scaled by extractable rate
 * when available and 0 when broken with 0 extractable articles.
 */
export function effectiveDailyReadMin(stat: FeedStat): number {
  if (stat.extractablePerDay != null) {
    if (stat.extractablePerDay > 0) {
      return stat.estimatedReadMin > 0
        ? stat.extractablePerDay * stat.estimatedReadMin
        : stat.dailyReadMin;
    }
    if (stat.healthStatus === "broken") {
      return 0;
    }
  }
  return stat.dailyReadMin;
}

/** Health badge metadata for feed chips and source notices. */
export function getSourceHealthInfo(
  stat: FeedStat | undefined
): SourceHealthInfo {
  const status: FeedHealthStatus = stat?.healthStatus ?? "unknown";
  if (status === "broken") {
    return {
      status,
      isIssue: true,
      label: "Temporarily unavailable",
      tooltip:
        "Temporarily unavailable — we couldn't extract articles from this source recently",
    };
  }
  if (status === "degraded") {
    return {
      status,
      isIssue: true,
      label: "Having trouble fetching lately",
      tooltip:
        "Having trouble fetching lately — fewer articles than usual may appear",
    };
  }
  return {
    status,
    isIssue: false,
    label: null,
    tooltip: null,
  };
}

/** Human-readable publishing frequency label. */
export function getFrequencyLabel(articlesPerDay: number): string | null {
  if (articlesPerDay >= 3) return "Several/day";
  if (articlesPerDay >= 1) return "Daily";
  if (articlesPerDay >= 0.15) return "A few/week";
  if (articlesPerDay > 0) return "Weekly";
  return null;
}

/** Format daily reading time as a short label. */
export function formatDailyReadTime(dailyReadMin: number): string | null {
  if (dailyReadMin <= 0) return null;
  if (Math.round(dailyReadMin) === 0) return "<1 min/day";
  return `~${Math.round(dailyReadMin)} min/day`;
}

/** Effective sum of daily reading minutes for all selected URLs that have stats. */
export function totalSourceDailyOutput(
  selectedUrls: Set<string>,
  statsMap: Record<string, FeedStat>
): number {
  let total = 0;
  for (const url of selectedUrls) {
    const stat = statsMap[url];
    if (stat) total += effectiveDailyReadMin(stat);
  }
  return total;
}

/** Whether the stats map contains any entries. */
export function hasAnyStats(statsMap: Record<string, FeedStat>): boolean {
  return Object.keys(statsMap).length > 0;
}

/** Frequency bucket for grouping feeds in the chip grid. */
export function getFrequencyBucket(articlesPerDay: number): string {
  if (articlesPerDay >= 3) return "Several per day";
  if (articlesPerDay >= 1) return "Daily";
  if (articlesPerDay >= 0.15) return "A few/week";
  return "Weekly or less";
}

export const FREQUENCY_BUCKETS = [
  "Several per day",
  "Daily",
  "A few/week",
  "Weekly or less",
  "No data",
] as const;

/**
 * Average per-article reading time across selected sources, weighted by
 * effectiveArticlesPerDay so weekly longform sources don't skew daily wire averages.
 */
export function avgEstimatedReadMin(
  selectedUrls: Set<string>,
  statsMap: Record<string, FeedStat>
): number {
  let weightedTotal = 0;
  let totalWeight = 0;
  let unweightedTotal = 0;
  let count = 0;

  for (const url of selectedUrls) {
    const stat = statsMap[url];
    if (stat && stat.estimatedReadMin > 0) {
      const weight = effectiveArticlesPerDay(stat);
      if (weight > 0) {
        weightedTotal += stat.estimatedReadMin * weight;
        totalWeight += weight;
      }
      unweightedTotal += stat.estimatedReadMin;
      count++;
    }
  }

  if (totalWeight > 0) return weightedTotal / totalWeight;
  return count > 0 ? unweightedTotal / count : 3; // default ~3m/article
}

/** Total estimated extractable daily articles across selected sources. */
export function totalDailyArticles(
  selectedUrls: Set<string>,
  statsMap: Record<string, FeedStat>
): number {
  let total = 0;
  for (const url of selectedUrls) {
    const stat = statsMap[url];
    if (stat) total += effectiveArticlesPerDay(stat);
  }
  return Math.round(total);
}

/** Compact per-article reading time for chip display (e.g., "3m"). */
export function formatChipReadTime(estimatedReadMin: number): string | null {
  if (estimatedReadMin <= 0) return null;
  const rounded = Math.round(estimatedReadMin);
  if (rounded === 0) return "<1m";
  return `${rounded}m`;
}


