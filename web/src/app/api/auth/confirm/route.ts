import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";
import { db } from "@/db";
import { userProfiles } from "@/db/schema";
import { eq } from "drizzle-orm";

/**
 * Email confirmation callback.
 *
 * Supabase email confirmation links redirect here with a token_hash.
 * We verify the token, exchange it for a session, and redirect either to the
 * requested safe `next` path, `/reset-password` for recovery, or
 * `/onboarding/complete` for users who haven't completed onboarding yet so
 * localStorage onboarding settings are preserved.
 */
export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const tokenHash = searchParams.get("token_hash");
  const type = searchParams.get("type") ?? "signup";
  const rawNext = searchParams.get("next");
  const explicitNext =
    rawNext && rawNext.startsWith("/") && !rawNext.startsWith("//")
      ? rawNext
      : null;

  if (!tokenHash) {
    return NextResponse.redirect(
      new URL("/login?message=Invalid+confirmation+link.", request.url)
    );
  }

  const cookiesToApply: {
    name: string;
    value: string;
    options: Record<string, unknown>;
  }[] = [];

  const supabase = createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      cookies: {
        getAll() {
          return request.cookies.getAll();
        },
        setAll(cookiesToSet) {
          cookiesToSet.forEach((cookie) => cookiesToApply.push(cookie));
        },
      },
    }
  );

  const { data, error } = await supabase.auth.verifyOtp({
    token_hash: tokenHash,
    type: type as "signup" | "email" | "recovery",
  });

  let redirectUrl: URL;
  if (error) {
    redirectUrl = new URL(
      "/login?message=Email+link+is+invalid+or+has+expired.+Please+try+again.",
      request.url
    );
  } else if (type === "recovery") {
    redirectUrl = new URL("/reset-password", request.url);
  } else if (explicitNext) {
    redirectUrl = new URL(explicitNext, request.url);
  } else {
    let targetPath = "/onboarding/complete";
    if (data.user) {
      try {
        const [profile] = await db
          .select({ onboardingComplete: userProfiles.onboardingComplete })
          .from(userProfiles)
          .where(eq(userProfiles.authId, data.user.id))
          .limit(1);

        if (profile?.onboardingComplete) {
          targetPath = "/dashboard";
        }
      } catch {
        // DB check failed — /onboarding/complete safely redirects onboarded users to /dashboard
      }
    }
    redirectUrl = new URL(targetPath, request.url);
  }

  const response = NextResponse.redirect(redirectUrl);

  for (const { name, value, options } of cookiesToApply) {
    response.cookies.set(name, value, options);
  }

  return response;
}
