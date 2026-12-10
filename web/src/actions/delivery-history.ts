"use server";

import { getUserProfile } from "@/lib/auth";
import { db } from "@/db";
import { deliveryHistory, webEditions } from "@/db/schema";
import { eq, and, ne, desc, count } from "drizzle-orm";
import type { DeliveryRecord, SectionSummary } from "@/types";

const deliverySelectFields = {
  id: deliveryHistory.id,
  userId: deliveryHistory.userId,
  status: deliveryHistory.status,
  editionNumber: deliveryHistory.editionNumber,
  editionDate: deliveryHistory.editionDate,
  articleCount: deliveryHistory.articleCount,
  sourceCount: deliveryHistory.sourceCount,
  fileSize: deliveryHistory.fileSize,
  fileSizeBytes: deliveryHistory.fileSizeBytes,
  deliveryMethod: deliveryHistory.deliveryMethod,
  deliveryMessage: deliveryHistory.deliveryMessage,
  errorMessage: deliveryHistory.errorMessage,
  epubStoragePath: deliveryHistory.epubStoragePath,
  resendMessageId: deliveryHistory.resendMessageId,
  sections: deliveryHistory.sections,
  createdAt: deliveryHistory.createdAt,
  webToken: webEditions.token,
  webExpiresAt: webEditions.expiresAt,
  webPurgedAt: webEditions.purgedAt,
};

interface RawDeliveryRow {
  id: string;
  userId: string;
  status: string;
  editionNumber: number | null;
  editionDate: string;
  articleCount: number | null;
  sourceCount: number | null;
  fileSize: string | null;
  fileSizeBytes: number | null;
  deliveryMethod: string | null;
  deliveryMessage: string | null;
  errorMessage: string | null;
  epubStoragePath: string | null;
  resendMessageId?: string | null;
  sections: unknown;
  createdAt: Date | string;
  webToken?: string | null;
  webExpiresAt?: Date | string | null;
  webPurgedAt?: Date | string | null;
}

function toIsoOrNull(val: Date | string | null | undefined): string | null {
  if (val == null) return null;
  return val instanceof Date ? val.toISOString() : String(val);
}

function mapDeliveryRow(row: RawDeliveryRow): DeliveryRecord {
  return {
    id: row.id,
    userId: row.userId,
    status: row.status as DeliveryRecord["status"],
    editionNumber: row.editionNumber ?? 0,
    editionDate: row.editionDate,
    articleCount: row.articleCount ?? 0,
    sourceCount: row.sourceCount ?? 0,
    fileSize: row.fileSize ?? "0 KB",
    fileSizeBytes: row.fileSizeBytes ?? 0,
    deliveryMethod: row.deliveryMethod ?? "",
    deliveryMessage: row.deliveryMessage ?? "",
    errorMessage: row.errorMessage,
    epubStoragePath: row.epubStoragePath,
    resendMessageId: row.resendMessageId ?? null,
    sections: (row.sections as SectionSummary[]) ?? null,
    createdAt:
      row.createdAt instanceof Date
        ? row.createdAt.toISOString()
        : String(row.createdAt),
    webToken: row.webToken ?? null,
    webExpiresAt: toIsoOrNull(row.webExpiresAt),
    webPurgedAt: toIsoOrNull(row.webPurgedAt),
  };
}

export async function getDeliveryHistory(
  limit = 30
): Promise<DeliveryRecord[]> {
  const profile = await getUserProfile();
  if (!profile) return [];

  const baseQuery = db.select(deliverySelectFields).from(deliveryHistory);
  const joinedQuery =
    typeof baseQuery.leftJoin === "function"
      ? baseQuery.leftJoin(
          webEditions,
          eq(webEditions.deliveryId, deliveryHistory.id)
        )
      : baseQuery;

  const rows = (await joinedQuery
    .where(eq(deliveryHistory.userId, profile.id))
    .orderBy(desc(deliveryHistory.createdAt))
    .limit(limit)) as RawDeliveryRow[];

  return rows.map(mapDeliveryRow);
}

/** Get the latest non-failed edition for a specific date. */
export async function getEditionForDate(
  editionDate: string
): Promise<DeliveryRecord | null> {
  const profile = await getUserProfile();
  if (!profile) return null;

  const baseQuery = db.select(deliverySelectFields).from(deliveryHistory);
  const joinedQuery =
    typeof baseQuery.leftJoin === "function"
      ? baseQuery.leftJoin(
          webEditions,
          eq(webEditions.deliveryId, deliveryHistory.id)
        )
      : baseQuery;

  const [row] = (await joinedQuery
    .where(
      and(
        eq(deliveryHistory.userId, profile.id),
        eq(deliveryHistory.editionDate, editionDate),
        ne(deliveryHistory.status, "failed")
      )
    )
    .orderBy(desc(deliveryHistory.createdAt))
    .limit(1)) as RawDeliveryRow[];

  if (!row) return null;

  return mapDeliveryRow(row);
}

/** Check if there's an active build (status = "building") for today's edition. */
export async function hasActiveBuild(editionDate: string): Promise<boolean> {
  const profile = await getUserProfile();
  if (!profile) return false;

  const [row] = await db
    .select({ id: deliveryHistory.id })
    .from(deliveryHistory)
    .where(
      and(
        eq(deliveryHistory.userId, profile.id),
        eq(deliveryHistory.editionDate, editionDate),
        eq(deliveryHistory.status, "building")
      )
    )
    .limit(1);

  return !!row;
}

export async function getEditionCount(): Promise<number> {
  const profile = await getUserProfile();
  if (!profile) return 0;

  const [result] = await db
    .select({ value: count() })
    .from(deliveryHistory)
    .where(eq(deliveryHistory.userId, profile.id));

  return result?.value ?? 0;
}
