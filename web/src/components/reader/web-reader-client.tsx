"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import Link from "next/link";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  Check,
  Clock,
  List,
  X,
} from "lucide-react";
import {
  flattenEditionArticles,
  formatEditionLongDate,
  formatExpiryCountdown,
  isSafeHttpUrl,
  type WebEditionContent,
} from "@/lib/web-reader";
import { ExpiredEdition } from "@/components/reader/expired-edition";

type ReaderTheme = "newsprint" | "paper" | "night";
type FontSize = "sm" | "md" | "lg";

const THEME_STORAGE_KEY = "pb-reader-theme";
const FONT_SIZE_STORAGE_KEY = "pb-reader-font-size";
const READER_STORAGE_EVENT = "pb-reader-storage";

function subscribeReaderStorage(onStoreChange: () => void): () => void {
  window.addEventListener("storage", onStoreChange);
  window.addEventListener(READER_STORAGE_EVENT, onStoreChange);
  return () => {
    window.removeEventListener("storage", onStoreChange);
    window.removeEventListener(READER_STORAGE_EVENT, onStoreChange);
  };
}

function emitReaderStorageChange() {
  window.dispatchEvent(new Event(READER_STORAGE_EVENT));
}

function readLocalStorageItem(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

const FONT_SIZE_ORDER: FontSize[] = ["sm", "md", "lg"];
const FONT_SIZE_PX: Record<FontSize, string> = {
  sm: "16.5px",
  md: "18.5px",
  lg: "21px",
};

const THEME_OPTIONS: { id: ReaderTheme; label: string; swatch: string }[] = [
  { id: "newsprint", label: "Newsprint", swatch: "#f0e8d0" },
  { id: "paper", label: "Paper", swatch: "#fafaf8" },
  { id: "night", label: "Night", swatch: "#161412" },
];

interface WebReaderClientProps {
  edition: WebEditionContent;
  token: string;
  initialExpiresAt: string;
  initialFirstOpenedAt: string | null;
}

export function WebReaderClient({
  edition,
  token,
  initialExpiresAt,
  initialFirstOpenedAt,
}: WebReaderClientProps) {
  const flatArticles = useMemo(
    () => flattenEditionArticles(edition),
    [edition]
  );

  // Build quick lookup from article id -> flat index
  const idToIndex = useMemo(() => {
    const map = new Map<string, number>();
    for (const art of flatArticles) {
      map.set(art.id, art.index);
    }
    return map;
  }, [flatArticles]);

  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [scrollProgress, setScrollProgress] = useState(0);

  const [expiresAt, setExpiresAt] = useState<string>(initialExpiresAt);
  const [hasOpened, setHasOpened] = useState<boolean>(
    initialFirstOpenedAt !== null
  );
  const [expiredNow, setExpiredNow] = useState(false);
  const [clockTick, setClockTick] = useState(() => Date.now());

  const beaconFiredRef = useRef(false);
  const readStorageKey = useMemo(
    () => `pb-reader-read-${edition.editionDate}-${token.slice(0, 8)}`,
    [edition.editionDate, token]
  );

  // Hydrate persisted preferences & read state via useSyncExternalStore (SSR-safe)
  const rawTheme = useSyncExternalStore(
    subscribeReaderStorage,
    () => readLocalStorageItem(THEME_STORAGE_KEY),
    () => null
  );
  const theme: ReaderTheme =
    rawTheme === "newsprint" || rawTheme === "paper" || rawTheme === "night"
      ? rawTheme
      : "newsprint";

  const rawFontSize = useSyncExternalStore(
    subscribeReaderStorage,
    () => readLocalStorageItem(FONT_SIZE_STORAGE_KEY),
    () => null
  );
  const fontSize: FontSize =
    rawFontSize === "sm" || rawFontSize === "md" || rawFontSize === "lg"
      ? rawFontSize
      : "md";

  const rawReadIds = useSyncExternalStore(
    subscribeReaderStorage,
    () => readLocalStorageItem(readStorageKey),
    () => null
  );
  const readIds = useMemo(() => {
    if (!rawReadIds) return new Set<string>();
    try {
      const parsed = JSON.parse(rawReadIds);
      if (Array.isArray(parsed)) {
        return new Set(
          parsed.filter((item): item is string => typeof item === "string")
        );
      }
    } catch {
      // Ignore malformed storage data
    }
    return new Set<string>();
  }, [rawReadIds]);

  // Sync body classes for paper grain suppression in Night / Paper themes
  useEffect(() => {
    document.body.classList.toggle("pb-reader-night", theme === "night");
    document.body.classList.toggle("pb-reader-paper", theme === "paper");
    return () => {
      document.body.classList.remove("pb-reader-night");
      document.body.classList.remove("pb-reader-paper");
    };
  }, [theme]);

  // Bot-safe open beacon: fires once after 1.5s of visible browsing
  useEffect(() => {
    if (initialFirstOpenedAt !== null || beaconFiredRef.current) {
      return;
    }

    let timerId: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;

    const triggerBeacon = () => {
      if (cancelled || beaconFiredRef.current) {
        return;
      }
      if (document.visibilityState !== "visible") {
        return;
      }
      timerId = setTimeout(async () => {
        if (
          cancelled ||
          beaconFiredRef.current ||
          document.visibilityState !== "visible"
        ) {
          return;
        }
        beaconFiredRef.current = true;
        try {
          const res = await fetch(`/api/read/${token}/open`, {
            method: "POST",
            keepalive: true,
          });
          if (cancelled) return;
          if (res.status === 410) {
            setExpiredNow(true);
            return;
          }
          if (res.ok) {
            const data = (await res.json()) as {
              expiresAt?: string;
              firstOpenedAt?: string | null;
            };
            if (data.expiresAt) {
              setExpiresAt(data.expiresAt);
            }
            setHasOpened(true);
            setClockTick(Date.now());
          }
        } catch {
          // Non-fatal: reading continues uninterrupted
        }
      }, 1500);
    };

    const handleVisibility = () => {
      if (document.visibilityState === "visible") {
        triggerBeacon();
      } else if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
    };

    if (document.visibilityState === "visible") {
      triggerBeacon();
    }
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      cancelled = true;
      if (timerId !== null) {
        clearTimeout(timerId);
      }
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [initialFirstOpenedAt, token]);

  // Refresh expiry label once per minute
  useEffect(() => {
    const id = setInterval(() => setClockTick(Date.now()), 60_000);
    return () => clearInterval(id);
  }, []);

  // Lock background scroll while TOC drawer is open
  useEffect(() => {
    if (!drawerOpen) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [drawerOpen]);

  // Scroll progress tracking while reading an article
  useEffect(() => {
    if (activeIndex === null) {
      return;
    }

    const updateProgress = () => {
      const scrollable =
        document.documentElement.scrollHeight - window.innerHeight;
      if (scrollable <= 0) {
        setScrollProgress(1);
      } else {
        setScrollProgress(
          Math.max(0, Math.min(1, window.scrollY / scrollable))
        );
      }
    };

    const rafId = window.requestAnimationFrame(updateProgress);
    window.addEventListener("scroll", updateProgress, { passive: true });
    window.addEventListener("resize", updateProgress, { passive: true });
    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener("scroll", updateProgress);
      window.removeEventListener("resize", updateProgress);
    };
  }, [activeIndex]);

  const markArticleRead = useCallback(
    (articleId: string) => {
      if (readIds.has(articleId)) return;
      const next = new Set(readIds);
      next.add(articleId);
      try {
        window.localStorage.setItem(
          readStorageKey,
          JSON.stringify(Array.from(next))
        );
        emitReaderStorageChange();
      } catch {
        // Ignore storage errors
      }
    },
    [readIds, readStorageKey]
  );

  const openArticle = useCallback(
    (index: number) => {
      if (index < 0 || index >= flatArticles.length) return;
      setScrollProgress(0);
      setActiveIndex(index);
      setDrawerOpen(false);
      markArticleRead(flatArticles[index].id);
      window.scrollTo({ top: 0, behavior: "instant" });
    },
    [flatArticles, markArticleRead]
  );

  const goToFrontPage = useCallback(() => {
    setScrollProgress(0);
    setActiveIndex(null);
    setDrawerOpen(false);
    window.scrollTo({ top: 0, behavior: "instant" });
  }, []);

  // Keyboard navigation: Left/Right for prev/next article, Escape to close drawer
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && drawerOpen) {
        setDrawerOpen(false);
        return;
      }
      if (
        drawerOpen ||
        activeIndex === null ||
        e.metaKey ||
        e.ctrlKey ||
        e.altKey ||
        e.shiftKey
      ) {
        return;
      }
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }

      if (e.key === "ArrowLeft" && activeIndex > 0) {
        e.preventDefault();
        openArticle(activeIndex - 1);
      } else if (
        e.key === "ArrowRight" &&
        activeIndex < flatArticles.length - 1
      ) {
        e.preventDefault();
        openArticle(activeIndex + 1);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [activeIndex, drawerOpen, flatArticles.length, openArticle]);

  const handleThemeChange = (nextTheme: ReaderTheme) => {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, nextTheme);
      emitReaderStorageChange();
    } catch {
      // Ignore
    }
  };

  const stepFontSize = (delta: -1 | 1) => {
    const idx = FONT_SIZE_ORDER.indexOf(fontSize);
    const nextIdx = Math.max(
      0,
      Math.min(FONT_SIZE_ORDER.length - 1, idx + delta)
    );
    const nextSize = FONT_SIZE_ORDER[nextIdx];
    try {
      window.localStorage.setItem(FONT_SIZE_STORAGE_KEY, nextSize);
      emitReaderStorageChange();
    } catch {
      // Ignore
    }
  };

  if (expiredNow) {
    return <ExpiredEdition editionDate={edition.editionDate} />;
  }

  const activeArticle =
    activeIndex !== null ? flatArticles[activeIndex] ?? null : null;
  const prevArticle =
    activeIndex !== null && activeIndex > 0
      ? flatArticles[activeIndex - 1]
      : null;
  const nextArticle =
    activeIndex !== null && activeIndex < flatArticles.length - 1
      ? flatArticles[activeIndex + 1]
      : null;

  const expiryLabel = formatExpiryCountdown(
    expiresAt,
    hasOpened,
    new Date(clockTick)
  );
  const formattedEditionDate = formatEditionLongDate(edition.editionDate);
  const readCount = readIds.size;
  const firstUnreadIndex = flatArticles.findIndex((a) => !readIds.has(a.id));
  const startIndex = firstUnreadIndex >= 0 ? firstUnreadIndex : 0;

  const topProgress =
    activeIndex !== null
      ? scrollProgress
      : flatArticles.length > 0
        ? readCount / flatArticles.length
        : 0;

  return (
    <div
      className="pb-reader-shell min-h-screen"
      data-theme={theme}
      style={{
        backgroundColor: "var(--reader-bg)",
        color: "var(--reader-ink)",
      }}
    >
      {/* Sticky slim top bar */}
      <header
        className="sticky top-0 z-40 border-b backdrop-blur-sm"
        style={{
          backgroundColor: "var(--reader-bar)",
          borderColor: "var(--reader-border)",
        }}
      >
        <div className="mx-auto flex h-12 max-w-4xl items-center justify-between gap-2 px-3 sm:px-6">
          {/* Left: Contents drawer + Front Page */}
          <div className="flex items-center gap-1.5 sm:gap-2">
            <button
              type="button"
              onClick={() => setDrawerOpen(true)}
              aria-label="Open edition contents"
              className="inline-flex items-center gap-1.5 border px-2.5 py-1 font-mono text-[11px] uppercase tracking-wider transition-opacity hover:opacity-75"
              style={{
                borderColor: "var(--reader-border)",
                color: "var(--reader-ink)",
              }}
            >
              <List className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Contents</span>
            </button>

            {activeIndex !== null && (
              <button
                type="button"
                onClick={goToFrontPage}
                aria-label="Back to Front Page"
                className="inline-flex items-center gap-1 px-2 py-1 font-mono text-[11px] uppercase tracking-wider transition-opacity hover:opacity-75"
                style={{ color: "var(--reader-muted)" }}
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden md:inline">Front Page</span>
              </button>
            )}
          </div>

          {/* Center: Paper title + article position */}
          <div className="min-w-0 flex-1 text-center">
            <button
              type="button"
              onClick={goToFrontPage}
              className="truncate font-display text-sm font-bold tracking-wide transition-opacity hover:opacity-75 sm:text-base"
              style={{ color: "var(--reader-ink)" }}
            >
              {edition.title}
            </button>
            {activeIndex !== null && (
              <span
                className="ml-2 hidden font-mono text-[10px] uppercase tracking-widest sm:inline"
                style={{ color: "var(--reader-muted)" }}
              >
                {activeIndex + 1} / {flatArticles.length}
              </span>
            )}
          </div>

          {/* Right: Expiry pill + Font size + Theme */}
          <div className="flex items-center gap-1.5 sm:gap-2">
            <span
              className="hidden items-center gap-1 border px-2 py-0.5 font-mono text-[10px] tracking-wide lg:inline-flex"
              style={{
                borderColor: "var(--reader-rule-soft)",
                backgroundColor: "var(--reader-surface)",
                color: "var(--reader-muted)",
              }}
              title="Private link expiration"
            >
              <Clock className="h-3 w-3" aria-hidden="true" />
              {expiryLabel}
            </span>

            {/* Font size A- / A+ */}
            <div
              className="inline-flex items-center border"
              style={{ borderColor: "var(--reader-border)" }}
              role="group"
              aria-label="Text size"
            >
              <button
                type="button"
                onClick={() => stepFontSize(-1)}
                disabled={fontSize === "sm"}
                aria-label="Decrease text size"
                className="px-2 py-1 font-headline text-[11px] font-bold transition-opacity hover:opacity-75 disabled:opacity-35"
                style={{ color: "var(--reader-ink)" }}
              >
                A&minus;
              </button>
              <span
                className="h-3.5 w-px"
                style={{ backgroundColor: "var(--reader-rule-soft)" }}
                aria-hidden="true"
              />
              <button
                type="button"
                onClick={() => stepFontSize(1)}
                disabled={fontSize === "lg"}
                aria-label="Increase text size"
                className="px-2 py-1 font-headline text-xs font-bold transition-opacity hover:opacity-75 disabled:opacity-35"
                style={{ color: "var(--reader-ink)" }}
              >
                A+
              </button>
            </div>

            {/* Theme toggle */}
            <div
              className="inline-flex items-center gap-1 border px-1.5 py-1"
              style={{ borderColor: "var(--reader-border)" }}
              role="radiogroup"
              aria-label="Reading theme"
            >
              {THEME_OPTIONS.map((opt) => {
                const selected = theme === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    aria-label={`${opt.label} theme`}
                    title={opt.label}
                    onClick={() => handleThemeChange(opt.id)}
                    className="h-4 w-4 rounded-full border transition-transform"
                    style={{
                      backgroundColor: opt.swatch,
                      borderColor: selected
                        ? "var(--reader-accent)"
                        : "var(--reader-border)",
                      boxShadow: selected
                        ? "0 0 0 1.5px var(--reader-accent)"
                        : "none",
                      transform: selected ? "scale(1.08)" : "scale(1)",
                    }}
                  />
                );
              })}
            </div>
          </div>
        </div>

        {/* Reading progress hairline */}
        <div
          className="h-[2px] w-full"
          style={{ backgroundColor: "var(--reader-rule-soft)" }}
        >
          <div
            className="h-full transition-[width] duration-150 ease-out"
            style={{
              width: `${Math.round(topProgress * 100)}%`,
              backgroundColor: "var(--reader-accent)",
            }}
          />
        </div>
      </header>

      {/* Main reading canvas */}
      <main className="mx-auto max-w-3xl px-4 pb-20 pt-8 sm:px-6 sm:pt-12">
        {activeArticle === null ? (
          /* ══════════════════════════════════════════════════════════
             FRONT PAGE VIEW
             ══════════════════════════════════════════════════════════ */
          <div>
            {/* Broadsheet Masthead */}
            <div className="text-center">
              <div
                className="border-t-[3px]"
                style={{ borderColor: "var(--reader-ink)" }}
              />
              <div
                className="mt-[3px] border-t"
                style={{ borderColor: "var(--reader-ink)" }}
              />

              <p
                className="pt-4 font-mono text-[10px] uppercase tracking-[0.3em]"
                style={{ color: "var(--reader-muted)" }}
              >
                Paper Boy News &middot; Private Edition
              </p>

              <h1
                className="py-3 font-display text-3xl font-black tracking-tight sm:py-4 sm:text-5xl"
                style={{ color: "var(--reader-ink)" }}
              >
                {edition.title}
              </h1>

              <div
                className="border-t"
                style={{ borderColor: "var(--reader-ink)" }}
              />
              <div
                className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 px-2 py-2 font-mono text-[11px] uppercase tracking-widest"
                style={{ color: "var(--reader-muted)" }}
              >
                <span>{formattedEditionDate}</span>
                <span aria-hidden="true">&middot;</span>
                <span>
                  {edition.articleCount}{" "}
                  {edition.articleCount === 1 ? "article" : "articles"}
                </span>
                <span aria-hidden="true">&middot;</span>
                <span>
                  {edition.sourceCount}{" "}
                  {edition.sourceCount === 1 ? "source" : "sources"}
                </span>
                {edition.totalReadMinutes > 0 && (
                  <>
                    <span aria-hidden="true">&middot;</span>
                    <span>~{edition.totalReadMinutes} min read</span>
                  </>
                )}
              </div>
              <div
                className="border-t"
                style={{ borderColor: "var(--reader-ink)" }}
              />
              <div
                className="mt-[3px] border-t-[3px]"
                style={{ borderColor: "var(--reader-ink)" }}
              />
            </div>

            {/* Mobile expiry pill + Start reading CTA */}
            <div className="mt-7 flex flex-col items-center gap-3 text-center">
              {flatArticles.length > 0 && (
                <button
                  type="button"
                  onClick={() => openArticle(startIndex)}
                  className="inline-flex items-center gap-2 border px-7 py-3 font-display text-base font-bold tracking-wide transition-opacity hover:opacity-90"
                  style={{
                    backgroundColor: "var(--reader-accent)",
                    color: "var(--reader-accent-fg)",
                    borderColor: "var(--reader-ink)",
                  }}
                >
                  <BookOpen className="h-4 w-4" aria-hidden="true" />
                  <span>
                    {readCount > 0 && readCount < flatArticles.length
                      ? `Continue reading (${readCount}/${flatArticles.length})`
                      : "Start reading"}
                  </span>
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </button>
              )}

              <p
                className="inline-flex items-center gap-1.5 font-mono text-[11px] tracking-wide"
                style={{ color: "var(--reader-muted)" }}
              >
                <Clock className="h-3 w-3" aria-hidden="true" />
                <span>{expiryLabel}</span>
              </p>
            </div>

            {/* Front Page Index: Category -> Source -> Articles */}
            <div className="mt-10 space-y-10">
              {edition.categories.map((category) => (
                <section key={category.name} aria-label={category.name}>
                  <div
                    className="border-b-2 pb-1.5"
                    style={{ borderColor: "var(--reader-ink)" }}
                  >
                    <h2
                      className="font-display text-lg font-black uppercase tracking-[0.16em] sm:text-xl"
                      style={{ color: "var(--reader-ink)" }}
                    >
                      {category.name}
                    </h2>
                  </div>

                  <div className="mt-5 space-y-6">
                    {category.sections.map((section) => (
                      <div key={`${category.name}-${section.name}`}>
                        <h3
                          className="font-headline text-sm font-bold italic tracking-wide"
                          style={{ color: "var(--reader-muted)" }}
                        >
                          {section.name}
                        </h3>

                        <ul
                          className="mt-2 divide-y"
                          style={{ borderColor: "var(--reader-rule-soft)" }}
                        >
                          {section.articles.map((article) => {
                            const flatIdx = idToIndex.get(article.id) ?? 0;
                            const isRead = readIds.has(article.id);
                            return (
                              <li
                                key={article.id}
                                style={{
                                  borderColor: "var(--reader-rule-soft)",
                                }}
                              >
                                <button
                                  type="button"
                                  onClick={() => openArticle(flatIdx)}
                                  className="group flex w-full items-start justify-between gap-4 py-3 text-left transition-opacity hover:opacity-80"
                                >
                                  <div className="flex min-w-0 items-start gap-2.5">
                                    <span
                                      className="mt-1 flex h-4 w-4 shrink-0 items-center justify-center border"
                                      style={{
                                        borderColor: isRead
                                          ? "var(--reader-accent)"
                                          : "var(--reader-border)",
                                        backgroundColor: isRead
                                          ? "var(--reader-accent)"
                                          : "transparent",
                                        color: isRead
                                          ? "var(--reader-accent-fg)"
                                          : "transparent",
                                      }}
                                      aria-label={isRead ? "Read" : "Unread"}
                                    >
                                      {isRead && (
                                        <Check
                                          className="h-3 w-3"
                                          strokeWidth={3}
                                          aria-hidden="true"
                                        />
                                      )}
                                    </span>

                                    <div className="min-w-0">
                                      <p
                                        className="font-display text-lg font-bold leading-snug group-hover:underline sm:text-xl"
                                        style={{
                                          color: "var(--reader-ink)",
                                          opacity: isRead ? 0.72 : 1,
                                        }}
                                      >
                                        {article.title}
                                      </p>
                                      {(article.author || article.published) && (
                                        <p
                                          className="mt-0.5 font-body text-xs italic"
                                          style={{
                                            color: "var(--reader-muted)",
                                          }}
                                        >
                                          {[article.author, article.published]
                                            .filter(Boolean)
                                            .join(" · ")}
                                        </p>
                                      )}
                                    </div>
                                  </div>

                                  <span
                                    className="mt-1 shrink-0 font-mono text-[11px] uppercase tracking-wider"
                                    style={{ color: "var(--reader-muted)" }}
                                  >
                                    {article.readMinutes} min
                                  </span>
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    ))}
                  </div>
                </section>
              ))}
            </div>

            {/* Front Page Footer */}
            <footer
              className="mt-14 border-t pt-6 text-center"
              style={{ borderColor: "var(--reader-border)" }}
            >
              <p
                className="font-body text-sm italic"
                style={{ color: "var(--reader-muted)" }}
              >
                {edition.signOff}
              </p>
              <p className="mt-3 font-mono text-[11px] uppercase tracking-wider">
                <Link
                  href="/dashboard"
                  className="underline underline-offset-4 transition-opacity hover:opacity-75"
                  style={{ color: "var(--reader-accent)" }}
                >
                  Manage your subscription &rarr;
                </Link>
              </p>
            </footer>
          </div>
        ) : (
          /* ══════════════════════════════════════════════════════════
             ARTICLE VIEW
             ══════════════════════════════════════════════════════════ */
          <article className="mx-auto max-w-[65ch]">
            {/* Category + Source Ornament */}
            <div className="text-center">
              <p
                className="font-mono text-[10px] uppercase tracking-[0.22em]"
                style={{ color: "var(--reader-muted)" }}
              >
                {activeArticle.categoryName}
              </p>
              <p
                className="mt-1 flex items-center justify-center gap-2 font-mono text-xs uppercase tracking-[0.18em]"
                style={{ color: "var(--reader-accent)" }}
              >
                <span aria-hidden="true">&mdash;</span>
                <span>{activeArticle.sectionName}</span>
                <span aria-hidden="true">&mdash;</span>
              </p>

              {/* Headline */}
              <h1
                className="text-balance mt-4 font-display text-3xl font-black leading-tight sm:text-4xl"
                style={{ color: "var(--reader-ink)" }}
              >
                {activeArticle.title}
              </h1>

              {/* Byline & Metadata */}
              <div
                className="mt-4 flex flex-wrap items-center justify-center gap-x-2.5 gap-y-1 font-body text-sm italic"
                style={{ color: "var(--reader-muted)" }}
              >
                {activeArticle.author && (
                  <span
                    className="not-italic font-semibold"
                    style={{ color: "var(--reader-ink)" }}
                  >
                    {activeArticle.author}
                  </span>
                )}
                {activeArticle.author && activeArticle.published && (
                  <span aria-hidden="true">&middot;</span>
                )}
                {activeArticle.published && (
                  <span>{activeArticle.published}</span>
                )}
                {(activeArticle.author || activeArticle.published) && (
                  <span aria-hidden="true">&middot;</span>
                )}
                <span className="font-mono text-xs not-italic">
                  {activeArticle.readMinutes} min read
                </span>
              </div>

              {/* Thin rule below header */}
              <div
                className="mx-auto mt-6 w-24 border-t"
                style={{ borderColor: "var(--reader-border)" }}
              />
            </div>

            {/* Article Prose */}
            <div
              className="pb-reader-prose mt-8"
              style={{ fontSize: FONT_SIZE_PX[fontSize] }}
              dangerouslySetInnerHTML={{ __html: activeArticle.html }}
            />

            {/* Original Source Link */}
            {isSafeHttpUrl(activeArticle.url) && (
              <div
                className="mt-10 border-t pt-5"
                style={{ borderColor: "var(--reader-rule-soft)" }}
              >
                <a
                  href={activeArticle.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 font-mono text-xs uppercase tracking-wider underline underline-offset-4 transition-opacity hover:opacity-75"
                  style={{ color: "var(--reader-accent)" }}
                >
                  <span>
                    Read original at {activeArticle.domain || "source"}
                  </span>
                  <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
                </a>
              </div>
            )}

            {/* Previous / Next Article Footer Nav */}
            <nav
              aria-label="Article navigation"
              className="mt-10 grid grid-cols-1 gap-3 border-t pt-6 sm:grid-cols-2"
              style={{ borderColor: "var(--reader-border)" }}
            >
              {prevArticle ? (
                <button
                  type="button"
                  onClick={() => openArticle(prevArticle.index)}
                  className="flex flex-col items-start border p-4 text-left transition-opacity hover:opacity-80"
                  style={{
                    borderColor: "var(--reader-rule-soft)",
                    backgroundColor: "var(--reader-surface)",
                  }}
                >
                  <span
                    className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-widest"
                    style={{ color: "var(--reader-muted)" }}
                  >
                    <ArrowLeft className="h-3 w-3" aria-hidden="true" />
                    Previous
                  </span>
                  <span
                    className="mt-1 line-clamp-2 font-display text-sm font-bold leading-snug"
                    style={{ color: "var(--reader-ink)" }}
                  >
                    {prevArticle.title}
                  </span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={goToFrontPage}
                  className="flex flex-col items-start border p-4 text-left transition-opacity hover:opacity-80"
                  style={{
                    borderColor: "var(--reader-rule-soft)",
                    backgroundColor: "var(--reader-surface)",
                  }}
                >
                  <span
                    className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-widest"
                    style={{ color: "var(--reader-muted)" }}
                  >
                    <ArrowLeft className="h-3 w-3" aria-hidden="true" />
                    Back to
                  </span>
                  <span
                    className="mt-1 font-display text-sm font-bold"
                    style={{ color: "var(--reader-ink)" }}
                  >
                    Front Page
                  </span>
                </button>
              )}

              {nextArticle ? (
                <button
                  type="button"
                  onClick={() => openArticle(nextArticle.index)}
                  className="flex flex-col items-end border p-4 text-right transition-opacity hover:opacity-80"
                  style={{
                    borderColor: "var(--reader-rule-soft)",
                    backgroundColor: "var(--reader-surface)",
                  }}
                >
                  <span
                    className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-widest"
                    style={{ color: "var(--reader-muted)" }}
                  >
                    Next
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </span>
                  <span
                    className="mt-1 line-clamp-2 font-display text-sm font-bold leading-snug"
                    style={{ color: "var(--reader-ink)" }}
                  >
                    {nextArticle.title}
                  </span>
                </button>
              ) : (
                <button
                  type="button"
                  onClick={goToFrontPage}
                  className="flex flex-col items-end border p-4 text-right transition-opacity hover:opacity-80"
                  style={{
                    borderColor: "var(--reader-rule-soft)",
                    backgroundColor: "var(--reader-surface)",
                  }}
                >
                  <span
                    className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-widest"
                    style={{ color: "var(--reader-muted)" }}
                  >
                    Finished
                    <Check className="h-3 w-3" aria-hidden="true" />
                  </span>
                  <span
                    className="mt-1 font-display text-sm font-bold"
                    style={{ color: "var(--reader-ink)" }}
                  >
                    Return to Front Page
                  </span>
                </button>
              )}
            </nav>

            {/* End of Edition Broadsheet Sign-off Card on the final article */}
            {nextArticle === null && (
              <div
                className="mt-10 border px-6 py-8 text-center"
                style={{
                  borderColor: "var(--reader-border)",
                  backgroundColor: "var(--reader-surface)",
                }}
              >
                <div
                  className="mx-auto w-20 border-t-2"
                  style={{ borderColor: "var(--reader-ink)" }}
                />
                <p
                  className="mt-4 font-mono text-[10px] uppercase tracking-[0.25em]"
                  style={{ color: "var(--reader-muted)" }}
                >
                  End of Edition
                </p>
                <p
                  className="mt-3 font-headline text-base italic leading-relaxed"
                  style={{ color: "var(--reader-ink)" }}
                >
                  {edition.signOff}
                </p>
                <div
                  className="mx-auto mt-4 w-20 border-t"
                  style={{ borderColor: "var(--reader-border)" }}
                />
                <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
                  <button
                    type="button"
                    onClick={goToFrontPage}
                    className="border px-4 py-2 font-mono text-xs uppercase tracking-wider transition-opacity hover:opacity-80"
                    style={{
                      borderColor: "var(--reader-ink)",
                      color: "var(--reader-ink)",
                    }}
                  >
                    Front Page
                  </button>
                  <Link
                    href="/dashboard"
                    className="border px-4 py-2 font-mono text-xs uppercase tracking-wider transition-opacity hover:opacity-85"
                    style={{
                      backgroundColor: "var(--reader-accent)",
                      borderColor: "var(--reader-ink)",
                      color: "var(--reader-accent-fg)",
                    }}
                  >
                    Dashboard &rarr;
                  </Link>
                </div>
              </div>
            )}
          </article>
        )}
      </main>

      {/* Slide-over Contents Drawer */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-50 flex"
          role="dialog"
          aria-modal="true"
          aria-label="Edition contents"
        >
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-black/45 backdrop-blur-[1px]"
            onClick={() => setDrawerOpen(false)}
          />

          {/* Drawer panel */}
          <aside
            className="relative z-10 flex h-full w-[88vw] max-w-sm flex-col border-r shadow-2xl"
            style={{
              backgroundColor: "var(--reader-bg)",
              borderColor: "var(--reader-border)",
              color: "var(--reader-ink)",
            }}
          >
            {/* Drawer Header */}
            <div
              className="flex items-center justify-between border-b px-4 py-3.5"
              style={{ borderColor: "var(--reader-border)" }}
            >
              <div>
                <p className="font-display text-base font-black">
                  {edition.title}
                </p>
                <p
                  className="font-mono text-[10px] uppercase tracking-wider"
                  style={{ color: "var(--reader-muted)" }}
                >
                  {readCount} of {flatArticles.length} read &middot;{" "}
                  {expiryLabel}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                aria-label="Close contents"
                className="p-1.5 transition-opacity hover:opacity-70"
                style={{ color: "var(--reader-ink)" }}
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>

            {/* Scrollable TOC list */}
            <div className="flex-1 overflow-y-auto px-4 py-4">
              <button
                type="button"
                onClick={goToFrontPage}
                className="mb-4 flex w-full items-center justify-between border px-3 py-2 font-mono text-xs uppercase tracking-wider transition-opacity hover:opacity-80"
                style={{
                  borderColor:
                    activeIndex === null
                      ? "var(--reader-accent)"
                      : "var(--reader-rule-soft)",
                  backgroundColor:
                    activeIndex === null
                      ? "var(--reader-surface)"
                      : "transparent",
                  color: "var(--reader-ink)",
                }}
              >
                <span>Front Page</span>
                <span style={{ color: "var(--reader-muted)" }}>Index</span>
              </button>

              <div className="space-y-5">
                {edition.categories.map((category) => (
                  <div key={category.name}>
                    <p
                      className="border-b pb-1 font-mono text-[10px] font-bold uppercase tracking-[0.18em]"
                      style={{
                        borderColor: "var(--reader-border)",
                        color: "var(--reader-muted)",
                      }}
                    >
                      {category.name}
                    </p>

                    <div className="mt-2.5 space-y-3">
                      {category.sections.map((section) => (
                        <div key={`${category.name}-${section.name}`}>
                          <p
                            className="font-headline text-xs font-bold italic"
                            style={{ color: "var(--reader-muted)" }}
                          >
                            {section.name}
                          </p>
                          <ul className="mt-1 space-y-1">
                            {section.articles.map((article) => {
                              const idx = idToIndex.get(article.id) ?? 0;
                              const isActive = activeIndex === idx;
                              const isRead = readIds.has(article.id);
                              return (
                                <li key={article.id}>
                                  <button
                                    type="button"
                                    onClick={() => openArticle(idx)}
                                    className="flex w-full items-start gap-2 px-2 py-1.5 text-left transition-colors"
                                    style={{
                                      backgroundColor: isActive
                                        ? "var(--reader-surface)"
                                        : "transparent",
                                      borderLeft: isActive
                                        ? "2px solid var(--reader-accent)"
                                        : "2px solid transparent",
                                    }}
                                  >
                                    <span
                                      className="mt-1 flex h-3.5 w-3.5 shrink-0 items-center justify-center"
                                      style={{
                                        color: isRead
                                          ? "var(--reader-accent)"
                                          : "var(--reader-border)",
                                      }}
                                    >
                                      {isRead ? (
                                        <Check
                                          className="h-3.5 w-3.5"
                                          strokeWidth={2.5}
                                          aria-hidden="true"
                                        />
                                      ) : (
                                        <span className="h-1.5 w-1.5 rounded-full bg-current" />
                                      )}
                                    </span>
                                    <span className="min-w-0 flex-1">
                                      <span
                                        className="block font-display text-sm font-bold leading-snug"
                                        style={{
                                          color: "var(--reader-ink)",
                                          opacity:
                                            isRead && !isActive ? 0.72 : 1,
                                        }}
                                      >
                                        {article.title}
                                      </span>
                                      <span
                                        className="font-mono text-[10px]"
                                        style={{ color: "var(--reader-muted)" }}
                                      >
                                        {article.readMinutes} min
                                      </span>
                                    </span>
                                  </button>
                                </li>
                              );
                            })}
                          </ul>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
