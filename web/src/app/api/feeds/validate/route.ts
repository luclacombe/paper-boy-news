import { NextRequest, NextResponse } from "next/server";
import { createClient } from "@/lib/supabase/server";
import { checkSsrf, parseFeedBody } from "@/lib/feed-validator";

const MAX_REDIRECTS = 5;

/**
 * POST /api/feeds/validate
 * Validate an RSS/Atom/JSON feed URL server-side with hop-by-hop SSRF protection.
 */
export async function POST(request: NextRequest) {
  // Auth check
  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    return NextResponse.json(
      { valid: false, name: null, error: "Not authenticated" },
      { status: 401 }
    );
  }

  const body = await request.json();
  const url: string = body.url;

  if (!url) {
    return NextResponse.json({
      valid: false,
      name: null,
      error: "URL is required",
    });
  }

  // Fetch with manual redirect loop, validating SSRF on EVERY hop
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10_000);

  try {
    let currentUrl = url;
    let res: Response | null = null;

    for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
      const ssrfError = await checkSsrf(currentUrl);
      if (ssrfError) {
        return NextResponse.json({ valid: false, name: null, error: ssrfError });
      }

      res = await fetch(currentUrl, {
        signal: controller.signal,
        headers: { "User-Agent": "PaperBoy/1.0 (RSS validator)" },
        redirect: "manual",
      });

      if (res.status >= 300 && res.status < 400) {
        const location = res.headers.get("location");
        if (!location) {
          return NextResponse.json({
            valid: false,
            name: null,
            error: `Feed returned HTTP ${res.status}`,
          });
        }
        if (hop === MAX_REDIRECTS) {
          return NextResponse.json({
            valid: false,
            name: null,
            error: "Too many redirects",
          });
        }
        try {
          currentUrl = new URL(location, currentUrl).toString();
        } catch {
          return NextResponse.json({
            valid: false,
            name: null,
            error: "Invalid redirect URL",
          });
        }
        continue;
      }

      break;
    }

    if (!res || !res.ok) {
      return NextResponse.json({
        valid: false,
        name: null,
        error: `Feed returned HTTP ${res?.status ?? 0}`,
      });
    }

    const text = await res.text();
    const result = parseFeedBody(text, res.headers.get("content-type"), currentUrl);
    return NextResponse.json(result);
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      return NextResponse.json({
        valid: false,
        name: null,
        error: "Feed URL timed out",
      });
    }
    return NextResponse.json({
      valid: false,
      name: null,
      error:
        "Could not validate this feed URL. Please check the URL and try again.",
    });
  } finally {
    clearTimeout(timeout);
  }
}
