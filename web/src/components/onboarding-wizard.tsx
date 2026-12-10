"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { X } from "lucide-react";
import { createClient } from "@/lib/supabase/client";
import { useOnboardingState } from "@/hooks/use-onboarding-state";
import {
  readingTimeToArticleBudget,
  READING_TIME_OPTIONS,
  totalSourceDailyOutput,
  avgEstimatedReadMin,
  totalDailyArticles,
  hasAnyStats,
  getSourceHealthInfo,
} from "@/lib/reading-time";
import { BundleReadTime } from "@/components/feed-badges";
import { FeedChipGrid } from "@/components/feed-chip-grid";
import { BudgetBar } from "@/components/budget-bar";
import { NewspaperMasthead } from "@/components/newspaper-masthead";
import { StepIndicator } from "@/components/step-indicator";
import { DeviceCard } from "@/components/device-card";
import { BundleCard } from "@/components/bundle-card";
import { MarginDecoration } from "@/components/margin-decoration";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { LoadingDots } from "@/components/ui/loading-dots";
import { cn } from "@/lib/utils";
import {
  DEVICES,
  DELIVERY_TIMES,
  TIMEZONES,
  GOOGLE_DRIVE_DISABLED,
  defaultDriveFolderForDevice,
  getDeliveryMethodsForDevice,
  getDefaultDeliveryMethodForDevice,
  isDeliveryMethodDisabled,
  normalizeTimezone,
} from "@/lib/constants";
import type {
  CatalogBundle,
  CatalogCategory,
  CatalogFeed,
  FeedStat,
  DeliveryMethod,
} from "@/types";

const TOTAL_STEPS = 4;

interface OnboardingWizardProps {
  feedStats: Record<string, FeedStat>;
  bundles: CatalogBundle[];
  categories: CatalogCategory[];
  bundleFeedMap: Record<string, CatalogFeed[]>;
}

export function OnboardingWizard({
  feedStats,
  bundles,
  categories,
  bundleFeedMap: bundleFeedMapRecord,
}: OnboardingWizardProps) {
  const router = useRouter();
  const { state, update, goToStep, loaded } = useOnboardingState();

  // Convert Record to Map for efficient lookups
  const bundleFeedMap = useMemo(
    () => new Map(Object.entries(bundleFeedMapRecord)),
    [bundleFeedMapRecord]
  );

  // Step 2: custom RSS
  const [customUrl, setCustomUrl] = useState("");
  const [customUrlError, setCustomUrlError] = useState<string | null>(null);
  const [validatingCustom, setValidatingCustom] = useState(false);

  // Catalog URL set (for distinguishing custom RSS feeds)
  const catalogUrls = useMemo(() => {
    const urls = new Set<string>();
    for (const cat of categories) {
      for (const f of cat.feeds) {
        urls.add(f.url);
      }
    }
    return urls;
  }, [categories]);

  // Step 4: account creation
  const [authMode, setAuthMode] = useState<"google" | "email" | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [googleAuthLoading, setGoogleAuthLoading] = useState(false);
  const [emailAuthLoading, setEmailAuthLoading] = useState(false);
  const [isAuthenticated, setIsAuthenticated] = useState(false);

  // Check if user is already signed in
  useEffect(() => {
    const supabase = createClient();
    supabase.auth.getUser().then(({ data: { user } }) => {
      setIsAuthenticated(!!user);
    });
  }, []);

  // Derived state: which bundles are fully selected based on current feeds
  const selectedBundles = useMemo(() => {
    if (bundleFeedMap.size === 0) return new Set<string>();
    const feedUrls = new Set(state.feeds.map((f) => f.url));
    const result = new Set<string>();
    for (const [name, feeds] of bundleFeedMap) {
      if (feeds.length > 0 && feeds.every((f) => feedUrls.has(f.url))) {
        result.add(name);
      }
    }
    return result;
  }, [state.feeds, bundleFeedMap]);

  if (!loaded) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-newsprint page-vignette">
        <p className="font-body text-sm italic text-caption">
          Setting the type<LoadingDots />
        </p>
      </div>
    );
  }

  // --- Helpers ---

  function navigateToStep(step: number) {
    if (step === 4 && !email && state.recipientEmail) {
      setEmail(state.recipientEmail);
    }
    goToStep(step);
  }

  function toggleFeed(feed: { name: string; url: string; category: string }) {
    const exists = state.feeds.some((f) => f.url === feed.url);
    if (exists) {
      update({ feeds: state.feeds.filter((f) => f.url !== feed.url) });
    } else {
      update({ feeds: [...state.feeds, feed] });
    }
  }

  function toggleBundle(bundleName: string) {
    const feeds = bundleFeedMap.get(bundleName);
    if (!feeds) return;

    const isSelected = selectedBundles.has(bundleName);
    if (isSelected) {
      // Remove all bundle feeds
      const bundleUrls = new Set(feeds.map((f) => f.url));
      update({
        feeds: state.feeds.filter((f) => !bundleUrls.has(f.url)),
      });
    } else {
      // Add all bundle feeds that aren't already selected
      const existingUrls = new Set(state.feeds.map((f) => f.url));
      const newFeeds = feeds
        .filter((f) => !existingUrls.has(f.url))
        .map((f) => {
          // Find category for this feed
          const cat = categories.find((c) =>
            c.feeds.some((cf) => cf.url === f.url)
          );
          return { name: f.name, url: f.url, category: cat?.name ?? "" };
        });
      update({ feeds: [...state.feeds, ...newFeeds] });
    }
  }

  async function addCustomFeed() {
    setCustomUrlError(null);
    const trimmed = customUrl.trim();
    if (!trimmed) return;
    let parsedUrl: URL;
    try {
      parsedUrl = new URL(trimmed);
    } catch {
      setCustomUrlError("Please enter a valid URL");
      return;
    }
    if (parsedUrl.protocol !== "http:" && parsedUrl.protocol !== "https:") {
      setCustomUrlError("URL must start with http:// or https://");
      return;
    }
    if (!parsedUrl.hostname.includes(".")) {
      setCustomUrlError("Please enter a valid URL");
      return;
    }
    if (state.feeds.some((f) => f.url === trimmed)) {
      setCustomUrlError("This feed is already added");
      return;
    }

    const fallbackName = parsedUrl.hostname.replace(/^www\./, "") || trimmed;

    setValidatingCustom(true);
    try {
      const res = await fetch("/api/feeds/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: trimmed }),
      });

      if (res.status === 401) {
        // User has not created an account yet (step 4); accept validated HTTP(S) URL
        update({
          feeds: [
            ...state.feeds,
            { name: fallbackName, url: trimmed, category: "Custom" },
          ],
        });
        setCustomUrl("");
        return;
      }

      const data = await res.json();
      if (!data.valid) {
        setCustomUrlError(data.error ?? "Invalid feed URL");
        return;
      }

      update({
        feeds: [
          ...state.feeds,
          { name: data.name ?? fallbackName, url: trimmed, category: "Custom" },
        ],
      });
      setCustomUrl("");
    } catch {
      setCustomUrlError("Failed to validate feed");
    } finally {
      setValidatingCustom(false);
    }
  }

  async function handleGoogleSignIn() {
    setGoogleAuthLoading(true);
    setAuthError(null);
    const supabase = createClient();
    const { error } = await supabase.auth.signInWithOAuth({
      provider: "google",
      options: {
        redirectTo: `${window.location.origin}/api/auth/callback?next=/onboarding/complete`,
      },
    });
    if (error) {
      setAuthError(error.message);
      setGoogleAuthLoading(false);
    }
    // If successful, browser redirects — no need to handle further
  }

  async function handleEmailSignUp(e: React.FormEvent) {
    e.preventDefault();
    if (emailAuthLoading) return;
    setAuthError(null);

    if (password !== confirmPassword) {
      setAuthError("Passwords do not match");
      return;
    }
    if (password.length < 6) {
      setAuthError("Password must be at least 6 characters");
      return;
    }

    setEmailAuthLoading(true);
    const supabase = createClient();
    const { data, error } = await supabase.auth.signUp({
      email,
      password,
      options: {
        emailRedirectTo: `${window.location.origin}/api/auth/confirm?next=/onboarding/complete`,
      },
    });

    if (error) {
      if (error.message.includes("security purposes") || error.message.includes("rate limit")) {
        setAuthError("Please wait a moment before trying again.");
      } else if (error.message.includes("already registered")) {
        setAuthError("already_registered");
      } else {
        setAuthError(error.message);
      }
      setEmailAuthLoading(false);
    } else if (!data.session) {
      // No session means either:
      // 1. Repeated signup (email already exists) — identities array is empty
      // 2. New signup but email confirmation required — identities present
      if (data.user?.identities?.length === 0) {
        setAuthError("already_registered");
      } else {
        setAuthError("check_email");
      }
      setEmailAuthLoading(false);
    } else {
      router.push("/onboarding/complete");
    }
  }

  // --- Step renderers ---

  function renderStep1() {
    return (
      <div className="space-y-6">
        <div className="section-rule text-center">
          <h2 className="font-display text-2xl font-bold text-ink">
            Choose Your Device
          </h2>
          <p className="mt-1 font-body text-sm italic text-caption">
            Where will you read your paper?
          </p>
        </div>

        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {DEVICES.map((d) => (
            <DeviceCard
              key={d.value}
              device={d.value}
              label={d.label}
              selected={state.device === d.value}
              onClick={() => {
                // Set default enabled delivery method and Drive folder for device
                update({
                  device: d.value,
                  deliveryMethod: getDefaultDeliveryMethodForDevice(d.value),
                  googleDriveFolder: defaultDriveFolderForDevice(d.value),
                });
              }}
            />
          ))}
        </div>

        {state.device && (
          <p className="text-center font-body text-xs italic text-caption">
            {DEVICES.find((d) => d.value === state.device)?.description}
          </p>
        )}

        <div className="flex justify-between">
          <Button
            onClick={() => router.push("/")}
            variant="outline"
            className="letterpress font-body text-sm uppercase tracking-wider"
          >
            Back
          </Button>
          <Button
            onClick={() => navigateToStep(2)}
            disabled={!state.device}
            className="letterpress bg-ink font-body text-sm uppercase tracking-wider text-newsprint hover:bg-ink/90"
          >
            Continue
          </Button>
        </div>
      </div>
    );
  }

  function renderStep2() {
    const feedUrls = new Set(state.feeds.map((f) => f.url));
    const customFeeds = state.feeds.filter(
      (f) => !catalogUrls.has(f.url) || f.category === "Custom"
    );
    const readingMinutes = parseInt(state.readingTime, 10) || 15;
    const statsAvailable = hasAnyStats(feedStats);
    const sourceOutput = totalSourceDailyOutput(feedUrls, feedStats);
    const avgArticleMin = avgEstimatedReadMin(feedUrls, feedStats);
    const dailyArticleCount = totalDailyArticles(feedUrls, feedStats);

    return (
      <div className="space-y-6">
        <div className="section-rule text-center">
          <h2 className="font-display text-2xl font-bold text-ink">
            Pick Your Sources
          </h2>
          <p className="mt-1 font-body text-sm italic text-caption">
            These are the news sources your paper draws from. Start with a
            bundle or pick individual feeds. You can change them anytime.
          </p>
        </div>

        {/* Budget bar with reading time stepper */}
        <BudgetBar
          sourceOutputMinutes={sourceOutput}
          budgetMinutes={readingMinutes}
          sourceCount={feedUrls.size}
          avgArticleMin={avgArticleMin}
          dailyArticles={dailyArticleCount}
          hasStats={statsAvailable}
          onReadingTimeChange={(minutes) =>
            update({
              readingTime: String(minutes),
              totalArticleBudget: readingTimeToArticleBudget(minutes),
            })
          }
        />

        {/* Bundles */}
        <div className="space-y-3">
          <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
            Starter Bundles
          </h3>
          <div className="grid gap-3 sm:grid-cols-3">
            {bundles.map((b) => (
              <div key={b.name} className="flex flex-col">
                <BundleCard
                  name={b.name}
                  description={b.description}
                  selected={selectedBundles.has(b.name)}
                  onClick={() => toggleBundle(b.name)}
                />
                <div className="px-1 pt-1">
                  <BundleReadTime
                    bundleName={b.name}
                    bundleFeedMap={bundleFeedMap}
                    statsMap={feedStats}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* Individual feeds by category */}
        <div className="space-y-4">
          <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
            Individual Sources
          </h3>
          <FeedChipGrid
            categories={categories}
            feedStats={feedStats}
            selectedUrls={feedUrls}
            groupMode="category"
            onToggleFeed={(feed) => toggleFeed(feed)}
          />
        </div>

        {/* Custom RSS */}
        <div className="ornamental-divider" />
        <div className="space-y-3">
          {customFeeds.length > 0 && (
            <div className="space-y-1.5">
              <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
                Custom RSS Feeds
              </h3>
              <ul className="divide-y divide-rule-gray/40 border border-rule-gray bg-card">
                {customFeeds.map((feed) => {
                  const health = getSourceHealthInfo(feedStats[feed.url]);
                  let domain = feed.url;
                  try {
                    domain = new URL(feed.url).hostname.replace(/^www\./, "");
                  } catch {
                    // Keep raw URL
                  }
                  return (
                    <li
                      key={feed.url}
                      className="flex items-center justify-between gap-3 px-3 py-2"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          {health.isIssue && (
                            <span
                              title={health.tooltip ?? undefined}
                              aria-label={health.label ?? undefined}
                              className={cn(
                                "h-1.5 w-1.5 shrink-0 rounded-full",
                                health.status === "broken"
                                  ? "bg-edition-red"
                                  : "bg-building"
                              )}
                            />
                          )}
                          <span className="truncate font-headline text-xs font-bold text-ink">
                            {feed.name}
                          </span>
                        </div>
                        <p
                          className="truncate font-mono text-[10px] text-caption"
                          title={feed.url}
                        >
                          {domain !== feed.name ? `${domain} · ${feed.url}` : feed.url}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          update({
                            feeds: state.feeds.filter((f) => f.url !== feed.url),
                          })
                        }
                        aria-label={`Remove ${feed.name}`}
                        className="shrink-0 rounded p-1 text-caption transition-colors hover:bg-warm-gray hover:text-ink"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          <div className="space-y-2">
            <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
              Add a Custom RSS Feed
            </h3>
            <div className="flex gap-2">
              <Input
                type="url"
                value={customUrl}
                onChange={(e) => setCustomUrl(e.target.value)}
                placeholder="https://example.com/feed.xml"
                onKeyDown={(e) =>
                  e.key === "Enter" && (e.preventDefault(), addCustomFeed())
                }
              />
              <Button
                type="button"
                onClick={addCustomFeed}
                disabled={validatingCustom}
                variant="outline"
                className="letterpress shrink-0 font-body text-sm"
              >
                {validatingCustom ? <>Checking<LoadingDots /></> : "Add"}
              </Button>
            </div>
            {customUrlError && (
              <p className="font-body text-xs italic text-edition-red">
                {customUrlError}
              </p>
            )}
          </div>
        </div>

        {/* Summary */}
        <div className="newsprint-card overflow-hidden border border-rule-gray bg-card px-4 py-3">
          <p className="font-body text-sm text-ink">
            <span className="font-headline font-bold">{state.feeds.length}</span>{" "}
            source{state.feeds.length !== 1 ? "s" : ""} selected
            {statsAvailable && sourceOutput > 0 && (
              <span className="font-mono text-xs text-caption">
                {" "}· ~{Math.round(Math.min(sourceOutput, readingMinutes))} min/day
              </span>
            )}
          </p>
        </div>

        <div className="flex justify-between">
          <Button
            onClick={() => navigateToStep(2)}
            variant="outline"
            className="letterpress font-body text-sm uppercase tracking-wider"
          >
            Back
          </Button>
          <Button
            onClick={() => navigateToStep(4)}
            disabled={state.feeds.length === 0}
            className="letterpress bg-ink font-body text-sm uppercase tracking-wider text-newsprint hover:bg-ink/90"
          >
            Continue
          </Button>
        </div>
      </div>
    );
  }

  function renderStep3() {
    const methods = getDeliveryMethodsForDevice(state.device);
    const readingMinutes = parseInt(state.readingTime, 10) || 15;
    const normalizedTz = normalizeTimezone(state.timezone);
    const timezoneOptions =
      normalizedTz && !TIMEZONES.some((tz) => tz.value === normalizedTz)
        ? [...TIMEZONES, { value: normalizedTz, label: normalizedTz }]
        : TIMEZONES;
    const deviceLabel = state.device === "other"
      ? "device"
      : DEVICES.find((d) => d.value === state.device)?.label ?? "device";

    return (
      <div className="space-y-6">
        <div className="section-rule text-center">
          <h2 className="font-display text-2xl font-bold text-ink">
            Set Up Your Paper
          </h2>
          <p className="mt-1 font-body text-sm italic text-caption">
            Configure your daily newspaper and how it reaches you.
          </p>
        </div>

        {/* Your Paper */}
        <div className="space-y-4">
          <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
            Your Paper
          </h3>
          <div className="space-y-2">
            <Label className="font-headline text-sm text-ink">
              Newspaper Title
            </Label>
            <p className="font-body text-xs text-caption">
              This appears on the cover of your newspaper each morning.
            </p>
            <Input
              value={state.title}
              onChange={(e) => update({ title: e.target.value })}
              placeholder="The Morning Paper"
            />
          </div>
          <div className="space-y-2">
            <Label className="font-headline text-sm text-ink">
              Reading Time
              <span className="ml-1 font-mono text-xs text-caption">
                (~{readingTimeToArticleBudget(readingMinutes)} articles total)
              </span>
            </Label>
            <p className="font-body text-xs text-caption">
              How long you&apos;d like to spend reading. We&apos;ll pick the
              best articles to fill this time.
            </p>
            <div className="flex border border-rule-gray">
              {READING_TIME_OPTIONS.map((minutes) => {
                const isSelected = readingMinutes === minutes;
                return (
                  <button
                    key={minutes}
                    type="button"
                    onClick={() =>
                      update({
                        readingTime: String(minutes),
                        totalArticleBudget:
                          readingTimeToArticleBudget(minutes),
                      })
                    }
                    className={cn(
                      "flex-1 py-2.5 font-mono text-xs transition-colors",
                      "border-r border-rule-gray last:border-r-0",
                      isSelected
                        ? "letterpress bg-ink font-bold text-newsprint"
                        : "bg-card text-caption hover:bg-warm-gray hover:text-ink"
                    )}
                  >
                    {minutes}m
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        {/* Schedule */}
        <div className="ornamental-divider" />
        <div className="space-y-3">
          <h3 className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
            Schedule
          </h3>
          <p className="font-body text-xs text-caption">
            Your paper is built overnight and delivered at this time.
          </p>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
                Delivery Time
              </Label>
              <Select
                value={state.deliveryTime}
                onValueChange={(v) => update({ deliveryTime: v })}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DELIVERY_TIMES.map((t) => (
                    <SelectItem key={t.value} value={t.value}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
                Timezone
              </Label>
              <Select
                value={normalizedTz}
                onValueChange={(v) => update({ timezone: v })}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {timezoneOptions.map((tz) => (
                    <SelectItem key={tz.value} value={tz.value}>
                      {tz.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
        </div>

        {/* Delivery method */}
        <div className="ornamental-divider" />
        <div className="space-y-3">
          <Label className="small-caps font-headline text-xs font-bold uppercase tracking-widest text-caption">
            Delivery Method
          </Label>
          <p className="font-body text-xs text-caption">
            How the finished newspaper gets to your {deviceLabel}.
          </p>
          <RadioGroup
            value={state.deliveryMethod}
            onValueChange={(v) =>
              update({ deliveryMethod: v as DeliveryMethod })
            }
            className="space-y-2"
          >
            {methods.map((m) => {
              const disabled = isDeliveryMethodDisabled(m.value);
              return (
                <div key={m.value}>
                  <label
                    className={cn(
                      "newsprint-card flex items-start gap-3 overflow-hidden border border-rule-gray bg-card px-4 py-3",
                      disabled ? "cursor-not-allowed opacity-50" : "hover:border-caption"
                    )}
                  >
                    <RadioGroupItem value={m.value} className="mt-0.5" disabled={disabled} />
                    <div>
                      <span className="font-headline text-sm font-bold text-ink">
                        {m.label}
                        {disabled && (
                          <span className="ml-2 rounded bg-warm-gray px-1.5 py-0.5 font-mono text-[10px] font-normal text-caption">
                            Coming soon
                          </span>
                        )}
                      </span>
                      <p className="font-body text-xs italic text-caption">
                        {m.description}
                      </p>
                    </div>
                  </label>
                  {m.value === "web" && (
                    <div
                      className={cn(
                        "grid transition-[grid-template-rows] duration-300 ease-in-out",
                        state.deliveryMethod === "web"
                          ? "grid-rows-[1fr]"
                          : "grid-rows-[0fr]"
                      )}
                    >
                      <div className="overflow-hidden">
                        <div className="space-y-2 px-0.5 pt-3 pb-0.5">
                          <Label className="font-headline text-sm text-ink">
                            Email Address{" "}
                            <span className="font-body text-xs font-normal text-caption">
                              (optional)
                            </span>
                          </Label>
                          <Input
                            type="email"
                            value={state.recipientEmail}
                            onChange={(e) =>
                              update({ recipientEmail: e.target.value })
                            }
                            placeholder="you@example.com"
                          />
                          <p className="font-body text-xs text-caption">
                            Defaults to your account email if left blank. Sent
                            from <strong>delivery@paper-boy-news.com</strong>.
                          </p>
                        </div>
                      </div>
                    </div>
                  )}
                  {m.value === "email" && (
                    <div className={cn(
                      "grid transition-[grid-template-rows] duration-300 ease-in-out",
                      state.deliveryMethod === "email" ? "grid-rows-[1fr]" : "grid-rows-[0fr]"
                    )}>
                      <div className="overflow-hidden px-0.5 pb-0.5">
                        <div className="space-y-3 pt-3">
                          <div className="space-y-2">
                            <Label className="font-headline text-sm text-ink">
                              {state.device === "kindle"
                                ? "Kindle Email Address"
                                : "Email Address"}
                            </Label>
                            <Input
                              type="email"
                              value={state.recipientEmail}
                              onChange={(e) => update({ recipientEmail: e.target.value })}
                              placeholder={
                                state.device === "kindle"
                                  ? "your-kindle@kindle.com"
                                  : "you@example.com"
                              }
                            />
                            <p className="font-body text-xs text-caption">
                              Your newspaper will be sent from{" "}
                              <strong>delivery@paper-boy-news.com</strong>
                            </p>
                          </div>
                          {state.device === "kindle" && (
                            <div className="border-l-2 border-rule-gray/50 pl-3">
                              <p className="font-headline text-xs font-bold text-ink">
                                Kindle setup
                              </p>
                              <ol className="mt-1 list-decimal space-y-0.5 pl-4 font-body text-xs text-caption">
                                <li>
                                  Find your Kindle email: on your Kindle, go to{" "}
                                  <strong>Settings &rarr; Your Account</strong>.
                                  It ends in <strong>@kindle.com</strong>
                                </li>
                                <li>
                                  Add <strong>delivery@paper-boy-news.com</strong> to your{" "}
                                  <strong>Approved Personal Document E-mail List</strong> in{" "}
                                  <strong>
                                    amazon.com &rarr; Manage Your Content and Devices &rarr;
                                    Preferences &rarr; Personal Document Settings
                                  </strong>
                                </li>
                              </ol>
                              <p className="mt-1.5 font-body text-xs text-caption">
                                Works with all Kindle devices and the Kindle app.
                              </p>
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </RadioGroup>
        </div>

        {/* Kobo setup hint */}
        {state.device === "kobo" && state.deliveryMethod === "google_drive" && (
          <div className="border-l-2 border-rule-gray/50 pl-3">
            <p className="font-headline text-xs font-bold text-ink">
              Kobo setup
            </p>
            <p className="mt-1 font-body text-xs text-caption">
              Google Drive sync is supported on{" "}
              <strong>Kobo Forma, Sage, Elipsa, Elipsa 2E, and Libra Colour</strong>{" "}
              (firmware 4.37+). Clara models and older devices don&apos;t
              support it. Choose Download instead.
            </p>
            <ol className="mt-1.5 list-decimal space-y-0.5 pl-4 font-body text-xs text-caption">
              <li>
                On your Kobo, tap{" "}
                <strong>More &rarr; My Google Drive &rarr; Get Started</strong>
              </li>
              <li>Note the code shown on screen</li>
              <li>
                On a computer or phone, visit{" "}
                <strong>kobo.com/googledrive</strong> and enter the code
              </li>
              <li>
                Authorize Kobo to access the same Google account you&apos;ll
                connect after creating your account
              </li>
              <li>
                Paper Boy News will place your newspaper in the folder. Sync
                your Kobo over Wi-Fi to download it
              </li>
            </ol>
          </div>
        )}

        <div className="flex justify-between">
          <Button
            onClick={() => navigateToStep(1)}
            variant="outline"
            className="letterpress font-body text-sm uppercase tracking-wider"
          >
            Back
          </Button>
          <Button
            onClick={() => navigateToStep(3)}
            className="letterpress bg-ink font-body text-sm uppercase tracking-wider text-newsprint hover:bg-ink/90"
          >
            Continue
          </Button>
        </div>
      </div>
    );
  }

  function renderStep4() {
    // User is already signed in — just need to save settings
    if (isAuthenticated) {
      return (
        <div className="space-y-6">
          <div className="section-rule text-center">
            <h2 className="font-display text-2xl font-bold text-ink">
              You&rsquo;re All Set
            </h2>
            <p className="mt-1 font-body text-sm italic text-caption">
              You&rsquo;re signed in. Save your settings to start receiving your
              newspaper.
            </p>
          </div>

          <Button
            onClick={() => router.push("/onboarding/complete")}
            disabled={googleAuthLoading || emailAuthLoading}
            className="letterpress w-full bg-ink font-body text-sm uppercase tracking-wider text-newsprint hover:bg-ink/90"
          >
            Complete Setup
          </Button>

          <div className="flex justify-start">
            <Button
              onClick={() => navigateToStep(3)}
              variant="outline"
              className="letterpress font-body text-sm uppercase tracking-wider"
            >
              Back
            </Button>
          </div>
        </div>
      );
    }

    return (
      <div className="space-y-6">
        <div className="section-rule text-center">
          <h2 className="font-display text-2xl font-bold text-ink">
            Create Your Account
          </h2>
          <p className="mt-1 font-body text-sm italic text-caption">
            A free account lets us save your settings and deliver your newspaper
            automatically each morning.
          </p>
        </div>

        {/* Why create an account? */}
        <div className="newsprint-card overflow-hidden border border-rule-gray bg-card px-5 py-4 space-y-2.5">
          {((state.deliveryMethod === "google_drive" && !GOOGLE_DRIVE_DISABLED) ||
            state.deliveryMethod === "email" ||
            state.deliveryMethod === "web") && (
              <div className="flex items-start gap-2">
                <span className="mt-0.5 font-display text-sm text-edition-red">
                  *
                </span>
                <p className="font-body text-xs text-ink">
                  <span className="font-headline font-bold">
                    Recommended: Sign in with Google.
                  </span>{" "}
                  {state.deliveryMethod === "google_drive"
                    ? "This lets Paper Boy News sync your newspaper to Google Drive automatically."
                    : "One-click setup with no extra password to remember. Your newspaper is sent directly from delivery@paper-boy-news.com."}
                </p>
              </div>
            )}
          <div className="flex items-start gap-2">
            <span className="mt-0.5 font-display text-sm text-caption">
              &bull;
            </span>
            <p className="font-body text-xs text-caption">
              Accounts keep bots out and let us save your preferences and deliver
              your newspaper each morning. No spam, ever.
            </p>
          </div>
          <div className="flex items-start gap-2">
            <span className="mt-0.5 font-display text-sm text-caption">
              &bull;
            </span>
            <p className="font-body text-xs text-caption">
              We only store what&rsquo;s needed to build and deliver your paper.
              No tracking, no ads, no data sharing.
            </p>
          </div>
        </div>

        {/* Google sign-in (primary) */}
        <Button
          onClick={handleGoogleSignIn}
          disabled={googleAuthLoading || emailAuthLoading}
          className="letterpress flex w-full items-center justify-center gap-2 bg-ink font-body text-sm text-newsprint hover:bg-ink/90 disabled:opacity-80"
        >
          <svg className="h-4 w-4" viewBox="0 0 24 24">
            <path
              fill="currentColor"
              d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"
            />
            <path
              fill="currentColor"
              d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
            />
            <path
              fill="currentColor"
              d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"
            />
            <path
              fill="currentColor"
              d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"
            />
          </svg>
          {googleAuthLoading ? <>Redirecting<LoadingDots /></> : "Continue with Google"}
        </Button>

        {/* Divider */}
        <div className="flex items-center gap-3">
          <div className="h-px flex-1 bg-rule-gray" />
          <span className="small-caps font-body text-xs text-caption">or</span>
          <div className="h-px flex-1 bg-rule-gray" />
        </div>

        {/* Email/password form */}
        {authMode !== "email" ? (
          <button
            onClick={() => setAuthMode("email")}
            className="w-full font-body text-sm italic text-caption underline hover:text-ink"
          >
            Sign up with email and password
          </button>
        ) : (
          <form onSubmit={handleEmailSignUp} className="space-y-3">
            <div className="space-y-2">
              <Label htmlFor="ob-email" className="font-headline text-sm text-ink">
                Email
              </Label>
              <Input
                id="ob-email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                required
                autoComplete="email"
              />
            </div>
            <div className="space-y-2">
              <Label
                htmlFor="ob-password"
                className="font-headline text-sm text-ink"
              >
                Password
              </Label>
              <Input
                id="ob-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 6 characters"
                required
                autoComplete="new-password"
              />
            </div>
            <div className="space-y-2">
              <Label
                htmlFor="ob-confirm"
                className="font-headline text-sm text-ink"
              >
                Confirm Password
              </Label>
              <Input
                id="ob-confirm"
                type="password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="Confirm your password"
                required
                autoComplete="new-password"
              />
            </div>
            <Button
              type="submit"
              disabled={emailAuthLoading || googleAuthLoading}
              className="letterpress w-full bg-ink font-body text-sm uppercase tracking-wider text-newsprint hover:bg-ink/90 disabled:opacity-80"
            >
              {emailAuthLoading ? <>Creating account<LoadingDots /></> : "Create Account"}
            </Button>
          </form>
        )}

        {authError && (
          authError === "check_email" ? (
            <div className="newsprint-card overflow-hidden border border-rule-gray border-l-4 border-l-edition-red bg-card px-5 py-4">
              <p className="font-headline text-base font-bold text-ink">
                Check your inbox
              </p>
              <p className="mt-1 font-body text-sm text-caption">
                We sent a confirmation link to <strong className="text-ink">{email}</strong>.
                Click the link in the email to activate your account and finish setting up your paper.
              </p>
              <p className="mt-3 font-body text-xs text-caption">
                Didn&rsquo;t get it? Check your spam folder or{" "}
                <button
                  type="button"
                  onClick={() => { setAuthError(null); setEmailAuthLoading(false); }}
                  className="font-semibold text-ink underline hover:no-underline"
                >
                  try again
                </button>
                .
              </p>
            </div>
          ) : (
            <p className="text-center font-body text-sm italic text-edition-red">
              {authError === "already_registered" ? (
                <>
                  This email is already registered.{" "}
                  <Link
                    href="/login"
                    className="font-semibold text-ink underline hover:no-underline"
                  >
                    Sign in instead
                  </Link>
                </>
              ) : (
                authError
              )}
            </p>
          )
        )}

        <p className="text-center font-body text-sm text-caption">
          Already have an account?{" "}
          <Link
            href="/login"
            className="underline hover:no-underline"
          >
            Sign in
          </Link>
        </p>

        <div className="flex justify-start">
          <Button
            onClick={() => navigateToStep(3)}
            variant="outline"
            className="letterpress font-body text-sm uppercase tracking-wider"
          >
            Back
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-newsprint page-vignette">
      <div className="mx-auto flex max-w-4xl px-6 py-12">
        {/* Left margin decoration */}
        <aside className="hidden w-24 shrink-0 lg:block" aria-hidden="true">
          <MarginDecoration side="left" />
        </aside>

        <main className="mx-auto flex w-full max-w-2xl flex-col min-h-[calc(100vh-6rem)] px-0 sm:px-6">
          {/* Masthead */}
          <NewspaperMasthead
            subtitle="Your morning edition, set in type."
            showDateline
          />

          {/* Step content with animated transitions */}
          <div className="mt-8 flex-1">
              <div
                key={state.step}
                className="animate-step-in"
              >
                {state.step === 1 && renderStep1()}
                {state.step === 2 && renderStep3()}
                {state.step === 3 && renderStep2()}
                {state.step === 4 && renderStep4()}
              </div>
          </div>

          {/* Step indicator (bottom) */}
          <div className="section-rule mt-8 mb-1 text-center">
            <StepIndicator
              currentStep={state.step}
              totalSteps={TOTAL_STEPS}
              maxStepVisited={state.maxStepVisited}
              onStepClick={navigateToStep}
            />
            <p className="mt-2 font-mono text-xs text-caption">
              Step {state.step} of {TOTAL_STEPS}
            </p>
          </div>
        </main>

        {/* Right margin decoration */}
        <aside className="hidden w-24 shrink-0 lg:block" aria-hidden="true">
          <MarginDecoration side="right" />
        </aside>
      </div>
    </div>
  );
}
