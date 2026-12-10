import { describe, it, expect } from "vitest";
import {
  getDashboardState,
  formatEditionDate,
  isWebEditionReadable,
} from "@/components/dashboard-client";
import {
  getDeliveryPastTense,
  getNextDeliverySentence,
  getPreBuildSentence,
  getReadySentence,
  getEarlyDeliveryDescription,
} from "@/lib/next-delivery";
import type { SetupStatus, DeliveryRecord, UserConfig } from "@/types";

const CONFIGURED: SetupStatus = {
  isFirstVisit: false,
  needsDriveAuth: false,
  needsRecipientEmail: false,
  isFullyConfigured: true,
};

const INCOMPLETE: SetupStatus = {
  ...CONFIGURED,
  needsDriveAuth: true,
  isFullyConfigured: false,
};

const DELIVERED_EDITION: DeliveryRecord = {
  id: "1",
  userId: "u1",
  status: "delivered",
  editionNumber: 1,
  editionDate: "2026-03-08",
  articleCount: 10,
  sourceCount: 5,
  fileSize: "1 MB",
  fileSizeBytes: 1000000,
  deliveryMethod: "local",
  deliveryMessage: "",
  errorMessage: null,
  epubStoragePath: "path/to/epub",
  resendMessageId: null,
  sections: null,
  createdAt: "2026-03-08T06:00:00Z",
};

const FAILED_EDITION: DeliveryRecord = {
  ...DELIVERED_EDITION,
  status: "failed",
  errorMessage: "Build failed",
};

describe("getDashboardState", () => {
  it("returns setup-incomplete when not fully configured", () => {
    expect(getDashboardState(INCOMPLETE, "idle", false, false, null, 0))
      .toBe("setup-incomplete");
  });

  it("returns build-in-progress when fetching", () => {
    expect(getDashboardState(CONFIGURED, "fetching", false, false, null, 1))
      .toBe("build-in-progress");
  });

  it("returns build-error when error", () => {
    expect(getDashboardState(CONFIGURED, "error", false, false, null, 1))
      .toBe("build-error");
  });

  it("returns fetched-early when done", () => {
    expect(getDashboardState(CONFIGURED, "done", false, false, null, 1))
      .toBe("fetched-early");
  });

  it("returns pre-build-first before cutoff with no history", () => {
    expect(getDashboardState(CONFIGURED, "idle", true, true, null, 0))
      .toBe("pre-build-first");
  });

  it("returns pre-build before cutoff with history", () => {
    expect(getDashboardState(CONFIGURED, "idle", true, true, null, 3))
      .toBe("pre-build");
  });

  it("returns delivered when today's edition is delivered", () => {
    expect(getDashboardState(CONFIGURED, "idle", false, false, DELIVERED_EDITION, 3))
      .toBe("delivered");
  });

  it("returns failed when today's edition failed", () => {
    expect(getDashboardState(CONFIGURED, "idle", false, false, FAILED_EDITION, 3))
      .toBe("failed");
  });

  it("returns ready-first after cutoff with no history and no edition", () => {
    expect(getDashboardState(CONFIGURED, "idle", false, true, null, 0))
      .toBe("ready-first");
  });

  it("returns ready after cutoff with history but no today's edition", () => {
    expect(getDashboardState(CONFIGURED, "idle", false, true, null, 3))
      .toBe("ready");
  });

  it("returns delivered even before cutoff (edition exists)", () => {
    expect(getDashboardState(CONFIGURED, "idle", true, true, DELIVERED_EDITION, 3))
      .toBe("delivered");
  });

  it("returns failed even before cutoff (failed edition exists)", () => {
    expect(getDashboardState(CONFIGURED, "idle", true, true, FAILED_EDITION, 3))
      .toBe("failed");
  });

  it("prioritizes setup-incomplete over pre-build", () => {
    expect(getDashboardState(INCOMPLETE, "idle", true, true, null, 0))
      .toBe("setup-incomplete");
  });

  it("prioritizes fetching over delivered edition", () => {
    expect(getDashboardState(CONFIGURED, "fetching", false, false, DELIVERED_EDITION, 3))
      .toBe("build-in-progress");
  });

  it("returns build-in-progress when today's edition is building (from DB)", () => {
    const BUILDING_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "building",
      articleCount: 0,
    };
    expect(getDashboardState(CONFIGURED, "idle", false, false, BUILDING_EDITION, 3))
      .toBe("build-in-progress");
  });

  it("returns build-in-progress for building even before cutoff", () => {
    const BUILDING_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "building",
      articleCount: 0,
    };
    expect(getDashboardState(CONFIGURED, "idle", true, true, BUILDING_EDITION, 3))
      .toBe("build-in-progress");
  });

  it("returns awaiting-delivery when today's edition is built", () => {
    const BUILT_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "built",
    };
    expect(getDashboardState(CONFIGURED, "idle", false, false, BUILT_EDITION, 3))
      .toBe("awaiting-delivery");
  });

  it("returns awaiting-delivery for built even before cutoff", () => {
    const BUILT_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "built",
    };
    expect(getDashboardState(CONFIGURED, "idle", true, true, BUILT_EDITION, 3))
      .toBe("awaiting-delivery");
  });

  it("prioritizes fetching over built edition", () => {
    const BUILT_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "built",
    };
    expect(getDashboardState(CONFIGURED, "fetching", false, false, BUILT_EDITION, 3))
      .toBe("build-in-progress");
  });

  it("returns empty when today's edition is empty", () => {
    // "Empty" means feeds were quiet today — distinct from "failed"
    // (system bug). Dashboard should show explanatory copy + "add more
    // sources" CTA, not the failure recovery affordance.
    const EMPTY_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "empty",
      articleCount: 0,
      epubStoragePath: null,
    };
    expect(getDashboardState(CONFIGURED, "idle", false, false, EMPTY_EDITION, 3))
      .toBe("empty");
  });

  it("active build still beats empty", () => {
    const EMPTY_EDITION: DeliveryRecord = {
      ...DELIVERED_EDITION,
      status: "empty",
      articleCount: 0,
      epubStoragePath: null,
    };
    expect(getDashboardState(CONFIGURED, "fetching", false, false, EMPTY_EDITION, 3))
      .toBe("build-in-progress");
  });
});

describe("formatEditionDate (Americas timezone off-by-one fix)", () => {
  it("formats ISO YYYY-MM-DD without shifting backward a day in Americas timezones", () => {
    // Parsing at local noon (T12:00:00) ensures March 8 stays March 8 even in
    // UTC-5 (New York), UTC-8 (Los Angeles), and UTC-10 (Honolulu).
    const formatted = formatEditionDate("2026-03-08", {
      weekday: "short",
      month: "short",
      day: "numeric",
    });
    expect(formatted).toContain("Mar 8");
    expect(formatted).toContain("Sun");
  });

  it("handles long weekday/month/day format", () => {
    const formatted = formatEditionDate("2026-11-09", {
      weekday: "long",
      month: "long",
      day: "numeric",
    });
    expect(formatted).toBe("Monday, November 9");
  });

  it("returns original string for invalid date strings", () => {
    expect(
      formatEditionDate("not-a-date", { month: "short", day: "numeric" })
    ).toBe("not-a-date");
  });
});

describe("isWebEditionReadable", () => {
  const now = new Date("2026-06-01T12:00:00Z");

  it("returns true for live non-expired web token", () => {
    expect(
      isWebEditionReadable(
        {
          webToken: "a".repeat(64),
          webExpiresAt: "2026-06-02T12:00:00Z",
          webPurgedAt: null,
        },
        now
      )
    ).toBe(true);
  });

  it("returns false when expired, purged, or missing token", () => {
    expect(
      isWebEditionReadable(
        {
          webToken: "a".repeat(64),
          webExpiresAt: "2026-06-01T11:00:00Z",
          webPurgedAt: null,
        },
        now
      )
    ).toBe(false);
    expect(
      isWebEditionReadable(
        {
          webToken: "a".repeat(64),
          webExpiresAt: "2026-06-02T12:00:00Z",
          webPurgedAt: "2026-06-01T10:00:00Z",
        },
        now
      )
    ).toBe(false);
    expect(isWebEditionReadable({ webToken: null }, now)).toBe(false);
  });
});

describe("next-delivery copy for web and koreader", () => {
  const BASE_CONFIG: UserConfig = {
    id: "1",
    authId: "auth-1",
    title: "The Morning Paper",
    language: "en",
    totalArticleBudget: 7,
    readingTime: "20 min",
    includeImages: true,
    device: "other",
    deliveryMethod: "web",
    googleDriveFolder: "Paper Boy News",
    recipientEmail: "",
    deliveryTime: "07:00",
    timezone: "America/New_York",
    opdsToken: null,
    opdsTokenExpiresAt: null,
    googleTokens: null,
    onboardingComplete: true,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
  };

  it("returns web reader copy across all 5 helpers", () => {
    expect(getDeliveryPastTense(BASE_CONFIG)).toBe(
      "emailed as a web reading link"
    );
    expect(getNextDeliverySentence(BASE_CONFIG)).toContain("web edition link");
    expect(getPreBuildSentence(BASE_CONFIG, true)).toContain("web edition link");
    expect(getPreBuildSentence(BASE_CONFIG, false)).toContain("web edition link");
    expect(getReadySentence(BASE_CONFIG)).toContain("web edition link");
    expect(getEarlyDeliveryDescription(BASE_CONFIG)).toContain("web edition link");
  });

  it("returns wireless sync copy (never 'download') for koreader", () => {
    const koConfig: UserConfig = {
      ...BASE_CONFIG,
      device: "kobo",
      deliveryMethod: "koreader",
    };
    expect(getDeliveryPastTense(koConfig)).toBe("available via wireless sync");
    expect(getNextDeliverySentence(koConfig)).toContain("wireless sync");
    expect(getPreBuildSentence(koConfig, true)).toContain("wireless sync");
    expect(getPreBuildSentence(koConfig, false)).toContain("wireless sync");
    expect(getReadySentence(koConfig)).toContain("wireless sync");
    expect(getEarlyDeliveryDescription(koConfig)).toContain("wireless sync");
  });
});
