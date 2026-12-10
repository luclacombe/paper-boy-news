"use client";

import { cn } from "@/lib/utils";
import { formatChipReadTime, type SourceHealthInfo } from "@/lib/reading-time";

interface FeedChipProps {
  name: string;
  description: string;
  estimatedReadMin: number | null;
  selected: boolean;
  healthInfo?: SourceHealthInfo;
  onChange: () => void;
}

export function FeedChip({
  name,
  description,
  estimatedReadMin,
  selected,
  healthInfo,
  onChange,
}: FeedChipProps) {
  const timeLabel =
    estimatedReadMin != null ? formatChipReadTime(estimatedReadMin) : null;

  const tooltip =
    healthInfo?.isIssue && healthInfo.tooltip
      ? description
        ? `${description} — ${healthInfo.tooltip}`
        : healthInfo.tooltip
      : description;

  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={selected}
      title={tooltip}
      onClick={onChange}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-sm border px-3 py-1.5 transition-colors",
        "min-h-[36px] cursor-pointer select-none",
        selected
          ? "border-ink bg-ink text-newsprint"
          : "border-rule-gray bg-card text-ink hover:border-caption"
      )}
    >
      {healthInfo?.isIssue && (
        <span
          aria-label={healthInfo.label ?? undefined}
          className={cn(
            "h-1.5 w-1.5 shrink-0 rounded-full",
            healthInfo.status === "broken"
              ? selected
                ? "bg-red-400"
                : "bg-edition-red"
              : "bg-building"
          )}
        />
      )}
      <span className="font-headline text-xs font-bold leading-tight">
        {name}
      </span>
      {timeLabel && (
        <span
          className={cn(
            "font-mono text-[10px] leading-none",
            selected ? "text-newsprint/70" : "text-caption"
          )}
        >
          {timeLabel}
        </span>
      )}
    </button>
  );
}
