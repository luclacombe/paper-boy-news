"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { createClient } from "@/lib/supabase/client";
import { EditionDate } from "@/components/edition-date";

interface AppMastheadProps {
  newspaperTitle: string;
  userEmail?: string;
  serverDate?: string;
}

export function AppMasthead({
  newspaperTitle,
  userEmail,
  serverDate = "",
}: AppMastheadProps) {
  const router = useRouter();

  async function handleSignOut() {
    const supabase = createClient();
    await supabase.auth.signOut();
    router.push("/");
  }

  return (
    <header className="mx-auto max-w-3xl px-6 pt-6">
      {/* Top double rule */}
      <div className="border-t-[3px] border-ink" />
      <div className="mt-[3px] border-t border-ink" />

      {/* Nameplate row */}
      <div className="flex items-start justify-between py-3">
        <div>
          <Link
            href="/dashboard"
            className="ink-bleed font-display text-xl font-black uppercase leading-none tracking-[0.15em] text-ink sm:text-2xl"
          >
            Paper Boy News
          </Link>
          <p className="mt-0.5 font-mono text-[10px] text-caption">
            &ldquo;{newspaperTitle}&rdquo; &middot;{" "}
            <EditionDate serverDate={serverDate} />
          </p>
          {userEmail && (
            <p className="mt-1 font-body text-[11px] italic text-caption">
              Edition for {userEmail}
            </p>
          )}
        </div>
        <button
          onClick={handleSignOut}
          className="mt-1 font-mono text-xs text-caption transition-colors hover:text-ink"
        >
          Sign out
        </button>
      </div>

      {/* Bottom double rule */}
      <div className="border-t border-ink" />
      <div className="mt-[3px] border-t-[3px] border-ink" />
    </header>
  );
}
