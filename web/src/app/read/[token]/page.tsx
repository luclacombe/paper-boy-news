import { notFound } from "next/navigation";
import { eq } from "drizzle-orm";
import { db } from "@/db";
import { webEditions } from "@/db/schema";
import { createAdminClient } from "@/lib/supabase/admin";
import {
  isValidReadToken,
  isWebEditionExpired,
  replaceImagePlaceholders,
  type WebEditionContent,
} from "@/lib/web-reader";
import { ExpiredEdition } from "@/components/reader/expired-edition";
import { WebReaderClient } from "@/components/reader/web-reader-client";

export const dynamic = "force-dynamic";

interface ReadEditionPageProps {
  params: Promise<{ token: string }>;
}

async function signEditionImages(
  imagePaths: string[],
  expiresAt: Date
): Promise<Record<string, string>> {
  const signedUrlMap: Record<string, string> = {};
  if (imagePaths.length === 0) return signedUrlMap;

  const remainingSeconds = Math.floor(
    (expiresAt.getTime() - Date.now()) / 1000
  );
  const ttlSeconds = Math.max(60, Math.min(3600, remainingSeconds));

  try {
    const supabase = createAdminClient();
    const { data: signedUrls } = await supabase.storage
      .from("web-editions")
      .createSignedUrls(imagePaths, ttlSeconds);

    if (signedUrls) {
      for (const item of signedUrls) {
        if (item.path && item.signedUrl && !item.error) {
          const basename = item.path.split("/").pop();
          if (basename) {
            signedUrlMap[basename] = item.signedUrl;
          }
        }
      }
    }
  } catch {
    // Graceful degradation: edition remains readable even if storage signing fails
  }

  return signedUrlMap;
}

export default async function ReadEditionPage({
  params,
}: ReadEditionPageProps) {
  const { token } = await params;

  if (!isValidReadToken(token)) {
    notFound();
  }

  const [edition] = await db
    .select({
      id: webEditions.id,
      imagePaths: webEditions.imagePaths,
      contentJson: webEditions.contentJson,
      firstOpenedAt: webEditions.firstOpenedAt,
      expiresAt: webEditions.expiresAt,
      purgedAt: webEditions.purgedAt,
    })
    .from(webEditions)
    .where(eq(webEditions.token, token))
    .limit(1);

  if (!edition) {
    notFound();
  }

  const rawContent = edition.contentJson as WebEditionContent | null;
  if (
    isWebEditionExpired(edition) ||
    !rawContent ||
    !Array.isArray(rawContent.categories)
  ) {
    return <ExpiredEdition editionDate={rawContent?.editionDate ?? null} />;
  }

  // Batch-sign all edition image paths once on the server so images render
  // immediately on SSR with zero client image proxy.
  const imagePaths = Array.isArray(edition.imagePaths)
    ? edition.imagePaths.filter(
        (p): p is string => typeof p === "string" && p.length > 0
      )
    : [];

  const signedUrlMap = await signEditionImages(imagePaths, edition.expiresAt);

  const hydratedContent: WebEditionContent = {
    ...rawContent,
    categories: rawContent.categories.map((category) => ({
      ...category,
      sections: (category.sections ?? []).map((section) => ({
        ...section,
        articles: (section.articles ?? []).map((article) => ({
          ...article,
          html: replaceImagePlaceholders(article.html ?? "", signedUrlMap),
        })),
      })),
    })),
  };

  return (
    <WebReaderClient
      edition={hydratedContent}
      token={token}
      initialExpiresAt={edition.expiresAt.toISOString()}
      initialFirstOpenedAt={
        edition.firstOpenedAt ? edition.firstOpenedAt.toISOString() : null
      }
    />
  );
}
