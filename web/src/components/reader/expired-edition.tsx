import Link from "next/link";
import { formatEditionLongDate } from "@/lib/web-reader";

interface ExpiredEditionProps {
  editionDate?: string | null;
}

export function ExpiredEdition({ editionDate }: ExpiredEditionProps) {
  const formattedDate = editionDate
    ? formatEditionLongDate(editionDate)
    : null;

  return (
    <div className="min-h-screen bg-newsprint px-4 py-12 text-ink sm:py-20">
      <div className="mx-auto max-w-lg text-center">
        {/* Top double rule */}
        <div className="border-t-[3px] border-ink" />
        <div className="mt-[3px] border-t border-ink" />

        <div className="py-5">
          <p className="font-mono text-[10px] uppercase tracking-[0.25em] text-caption">
            Paper Boy News
          </p>
          <h1 className="mt-2 font-display text-3xl font-black tracking-tight text-ink sm:text-4xl">
            This private edition has expired
          </h1>
          {formattedDate && (
            <p className="mt-2 font-body text-sm italic text-caption">
              Edition of {formattedDate}
            </p>
          )}
        </div>

        <div className="border-t border-ink" />
        <div className="mt-[3px] border-t-[3px] border-ink" />

        <div className="mt-8 space-y-4 font-headline text-base leading-relaxed text-ink">
          <p>
            For your privacy, every web edition link expires automatically
            24 hours after it is first opened — or after 7 days if left
            unopened — and its archived text and images are cleared.
          </p>
          <p className="text-sm text-caption">
            Visit your dashboard to read or generate today&rsquo;s fresh paper.
          </p>
        </div>

        <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
          <Link
            href="/dashboard"
            className="inline-flex items-center justify-center border border-ink bg-edition-red px-6 py-2.5 font-display text-sm font-bold tracking-wide text-newsprint transition-opacity hover:opacity-90"
          >
            Go to Dashboard &rarr;
          </Link>
          <Link
            href="/"
            className="inline-flex items-center justify-center border border-rule-gray px-5 py-2.5 font-mono text-xs uppercase tracking-wider text-caption transition-colors hover:border-ink hover:text-ink"
          >
            Home
          </Link>
        </div>
      </div>
    </div>
  );
}
