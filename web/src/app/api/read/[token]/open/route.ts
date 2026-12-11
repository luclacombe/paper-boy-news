import { NextResponse } from "next/server";
import { and, eq, gt, isNull, sql } from "drizzle-orm";
import { db } from "@/db";
import { webEditions } from "@/db/schema";
import { isValidReadToken, isWebEditionExpired } from "@/lib/web-reader";

const PRIVATE_HEADERS = {
  "Cache-Control": "private, no-store",
  "Referrer-Policy": "no-referrer",
  "X-Robots-Tag": "noindex, nofollow, noarchive",
  "X-Content-Type-Options": "nosniff",
};

export async function POST(
  _request: Request,
  { params }: { params: Promise<{ token: string }> }
) {
  const { token } = await params;

  if (!isValidReadToken(token)) {
    return NextResponse.json(
      { error: "Invalid token" },
      { status: 400, headers: PRIVATE_HEADERS }
    );
  }

  // Atomic first-open update: start the 24h countdown without ever extending
  // an already-shorter expires_at window.
  const [updated] = await db
    .update(webEditions)
    .set({
      firstOpenedAt: sql`now()`,
      expiresAt: sql`LEAST(${webEditions.expiresAt}, now() + interval '24 hours')`,
    })
    .where(
      and(
        eq(webEditions.token, token),
        isNull(webEditions.firstOpenedAt),
        isNull(webEditions.purgedAt),
        gt(webEditions.expiresAt, sql`now()`)
      )
    )
    .returning({
      expiresAt: webEditions.expiresAt,
      firstOpenedAt: webEditions.firstOpenedAt,
    });

  if (updated) {
    return NextResponse.json(
      {
        alreadyOpened: false,
        expiresAt: updated.expiresAt.toISOString(),
        firstOpenedAt: updated.firstOpenedAt
          ? updated.firstOpenedAt.toISOString()
          : null,
      },
      { status: 200, headers: PRIVATE_HEADERS }
    );
  }

  // 0 rows updated — inspect non-content status to distinguish already-opened,
  // expired/purged, or missing edition.
  const [existing] = await db
    .select({
      expiresAt: webEditions.expiresAt,
      firstOpenedAt: webEditions.firstOpenedAt,
      purgedAt: webEditions.purgedAt,
    })
    .from(webEditions)
    .where(eq(webEditions.token, token))
    .limit(1);

  if (!existing) {
    return NextResponse.json(
      { error: "Edition not found" },
      { status: 404, headers: PRIVATE_HEADERS }
    );
  }

  if (isWebEditionExpired(existing)) {
    return NextResponse.json(
      {
        error: "Edition expired",
        expiresAt: existing.expiresAt.toISOString(),
      },
      { status: 410, headers: PRIVATE_HEADERS }
    );
  }

  return NextResponse.json(
    {
      alreadyOpened: true,
      expiresAt: existing.expiresAt.toISOString(),
      firstOpenedAt: existing.firstOpenedAt
        ? existing.firstOpenedAt.toISOString()
        : null,
    },
    { status: 200, headers: PRIVATE_HEADERS }
  );
}
