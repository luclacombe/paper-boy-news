import { describe, it, expect, vi, beforeEach } from "vitest";
import { NextRequest } from "next/server";

const mockVerifyOtp = vi.fn();
vi.mock("@supabase/ssr", () => ({
  createServerClient: () => ({
    auth: {
      verifyOtp: (...args: unknown[]) => mockVerifyOtp(...args),
    },
  }),
}));

const mockProfileRows: { onboardingComplete: boolean }[] = [];
vi.mock("@/db", () => ({
  db: {
    select: vi.fn().mockReturnValue({
      from: vi.fn().mockReturnValue({
        where: vi.fn().mockReturnValue({
          limit: vi.fn().mockImplementation(() => Promise.resolve(mockProfileRows)),
        }),
      }),
    }),
  },
}));

describe("GET /api/auth/confirm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockProfileRows.length = 0;
  });

  it("redirects unonboarded user to /onboarding/complete to preserve onboarding settings", async () => {
    mockVerifyOtp.mockResolvedValue({
      data: { user: { id: "auth-1" } },
      error: null,
    });
    mockProfileRows.push({ onboardingComplete: false });

    const { GET } = await import("@/app/api/auth/confirm/route");
    const req = new NextRequest(
      "http://localhost:3000/api/auth/confirm?token_hash=abc123&type=signup"
    );

    const res = await GET(req);
    expect(res.status).toBe(307);
    expect(new URL(res.headers.get("location")!).pathname).toBe(
      "/onboarding/complete"
    );
  });

  it("redirects already-onboarded user to /dashboard", async () => {
    mockVerifyOtp.mockResolvedValue({
      data: { user: { id: "auth-1" } },
      error: null,
    });
    mockProfileRows.push({ onboardingComplete: true });

    const { GET } = await import("@/app/api/auth/confirm/route");
    const req = new NextRequest(
      "http://localhost:3000/api/auth/confirm?token_hash=abc123&type=signup"
    );

    const res = await GET(req);
    expect(res.status).toBe(307);
    expect(new URL(res.headers.get("location")!).pathname).toBe("/dashboard");
  });

  it("redirects recovery links to /reset-password", async () => {
    mockVerifyOtp.mockResolvedValue({
      data: { user: { id: "auth-1" } },
      error: null,
    });

    const { GET } = await import("@/app/api/auth/confirm/route");
    const req = new NextRequest(
      "http://localhost:3000/api/auth/confirm?token_hash=abc123&type=recovery"
    );

    const res = await GET(req);
    expect(res.status).toBe(307);
    expect(new URL(res.headers.get("location")!).pathname).toBe(
      "/reset-password"
    );
  });

  it("rejects open-redirect next param and falls back to onboarding check", async () => {
    mockVerifyOtp.mockResolvedValue({
      data: { user: { id: "auth-1" } },
      error: null,
    });
    mockProfileRows.push({ onboardingComplete: false });

    const { GET } = await import("@/app/api/auth/confirm/route");
    const req = new NextRequest(
      "http://localhost:3000/api/auth/confirm?token_hash=abc123&type=signup&next=//evil.com"
    );

    const res = await GET(req);
    expect(new URL(res.headers.get("location")!).pathname).toBe(
      "/onboarding/complete"
    );
  });
});
