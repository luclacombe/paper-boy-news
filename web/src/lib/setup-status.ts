import type { UserConfig, SetupStatus } from "@/types";

export function computeSetupStatus(
  config: UserConfig,
  editionCount: number,
  hasDrive: boolean
): SetupStatus {
  const isFirstVisit = editionCount === 0;

  const needsDriveAuth =
    config.deliveryMethod === "google_drive" && !hasDrive;

  // Web Reader ("web") automatically falls back to the user's account email
  // in build_for_users.py, so recipientEmail is optional and never blocks setup.
  const needsRecipientEmail =
    config.deliveryMethod === "email" && !config.recipientEmail;

  const isFullyConfigured = !needsDriveAuth && !needsRecipientEmail;

  return {
    isFirstVisit,
    needsDriveAuth,
    needsRecipientEmail,
    isFullyConfigured,
  };
}
