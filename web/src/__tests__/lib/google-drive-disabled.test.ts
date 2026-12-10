import { describe, it, expect } from "vitest";
import {
  GOOGLE_DRIVE_DISABLED,
  getDeliveryMethodsForDevice,
  getDefaultDeliveryMethodForDevice,
  isDeliveryMethodDisabled,
} from "@/lib/constants";
import { computeSetupStatus } from "@/lib/setup-status";
import type { UserConfig } from "@/types";

const BASE_CONFIG: UserConfig = {
  id: "1",
  authId: "auth-1",
  title: "Test Paper",
  language: "en",
  totalArticleBudget: 7,
  readingTime: "15",
  includeImages: true,
  device: "kobo",
  deliveryMethod: "google_drive",
  googleDriveFolder: "Rakuten Kobo",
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

describe("GOOGLE_DRIVE_DISABLED flag", () => {
  it("is set to true", () => {
    expect(GOOGLE_DRIVE_DISABLED).toBe(true);
  });
});

describe("computeSetupStatus with Google Drive", () => {
  it("reports needsDriveAuth when google_drive selected without tokens", () => {
    // computeSetupStatus is unaware of GOOGLE_DRIVE_DISABLED —
    // the flag is a UI-only concern. The function still correctly
    // reports that Drive auth is needed.
    const status = computeSetupStatus(BASE_CONFIG, 0, false);
    expect(status.needsDriveAuth).toBe(true);
    expect(status.isFullyConfigured).toBe(false);
  });

  it("reports fully configured when google_drive has tokens", () => {
    const status = computeSetupStatus(BASE_CONFIG, 0, true);
    expect(status.needsDriveAuth).toBe(false);
    expect(status.isFullyConfigured).toBe(true);
  });

  it("does not flag needsDriveAuth for non-Drive methods", () => {
    const emailConfig = { ...BASE_CONFIG, deliveryMethod: "email" as const, recipientEmail: "test@example.com" };
    const status = computeSetupStatus(emailConfig, 0, false);
    expect(status.needsDriveAuth).toBe(false);
    expect(status.isFullyConfigured).toBe(true);
  });

  it("treats 'web' delivery method as fully configured even without recipientEmail", () => {
    const webConfig = {
      ...BASE_CONFIG,
      device: "other" as const,
      deliveryMethod: "web" as const,
      recipientEmail: "",
    };
    const status = computeSetupStatus(webConfig, 0, false);
    expect(status.needsRecipientEmail).toBe(false);
    expect(status.needsDriveAuth).toBe(false);
    expect(status.isFullyConfigured).toBe(true);
  });
});

describe("device default delivery methods", () => {
  it("never auto-selects google_drive for Kobo while GOOGLE_DRIVE_DISABLED is true", () => {
    const defaultKobo = getDefaultDeliveryMethodForDevice("kobo");
    expect(defaultKobo).not.toBe("google_drive");
    expect(isDeliveryMethodDisabled(defaultKobo)).toBe(false);
  });

  it("defaults 'other' (Phone, Tablet & Web) to 'web' as first delivery method", () => {
    const otherMethods = getDeliveryMethodsForDevice("other");
    expect(otherMethods[0].value).toBe("web");
    expect(getDefaultDeliveryMethodForDevice("other")).toBe("web");
  });

  it("offers 'web' delivery option on kobo and remarkable as well", () => {
    expect(
      getDeliveryMethodsForDevice("kobo").some((m) => m.value === "web")
    ).toBe(true);
    expect(
      getDeliveryMethodsForDevice("remarkable").some((m) => m.value === "web")
    ).toBe(true);
  });
});
