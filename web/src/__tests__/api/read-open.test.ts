import { describe, it, expect, vi, beforeEach } from "vitest";

const mockReturning = vi.fn();
const mockUpdateWhere = vi.fn(() => ({ returning: mockReturning }));
const mockUpdateSet = vi.fn(() => ({ where: mockUpdateWhere }));
const mockUpdate = vi.fn(() => ({ set: mockUpdateSet }));

const mockLimit = vi.fn();
const mockSelectWhere = vi.fn(() => ({ limit: mockLimit }));
const mockSelectFrom = vi.fn(() => ({ where: mockSelectWhere }));
const mockSelect = vi.fn(() => ({ from: mockSelectFrom }));

vi.mock("@/db", () => ({
  db: {
    update: () => mockUpdate(),
    select: () => mockSelect(),
  },
}));

vi.mock("@/db/schema", () => ({
  webEditions: {
    token: "token",
    firstOpenedAt: "first_opened_at",
    expiresAt: "expires_at",
    purgedAt: "purged_at",
  },
}));

const VALID_TOKEN = "a1b2c3d4".repeat(8);

describe("POST /api/read/[token]/open", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns 400 for malformed token without hitting the database", async () => {
    const { POST } = await import("@/app/api/read/[token]/open/route");
    const res = await POST(new Request("https://example.com/api/read/bad/open", { method: "POST" }), {
      params: Promise.resolve({ token: "not-a-valid-hex-token" }),
    });

    expect(res.status).toBe(400);
    expect(res.headers.get("Cache-Control")).toBe("private, no-store");
    expect(res.headers.get("Referrer-Policy")).toBe("no-referrer");
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it("marks first open atomically and returns updated expiresAt", async () => {
    const openedAt = new Date("2026-12-10T08:00:00Z");
    const newExpiresAt = new Date("2026-12-11T08:00:00Z");
    mockReturning.mockResolvedValue([
      { firstOpenedAt: openedAt, expiresAt: newExpiresAt },
    ]);

    const { POST } = await import("@/app/api/read/[token]/open/route");
    const res = await POST(
      new Request(`https://example.com/api/read/${VALID_TOKEN}/open`, {
        method: "POST",
      }),
      { params: Promise.resolve({ token: VALID_TOKEN }) }
    );

    expect(res.status).toBe(200);
    expect(res.headers.get("Cache-Control")).toBe("private, no-store");
    expect(res.headers.get("Referrer-Policy")).toBe("no-referrer");
    const body = await res.json();
    expect(body).toEqual({
      alreadyOpened: false,
      firstOpenedAt: openedAt.toISOString(),
      expiresAt: newExpiresAt.toISOString(),
    });
    expect(mockSelect).not.toHaveBeenCalled();
  });

  it("returns 200 with alreadyOpened: true when edition was previously opened and still active", async () => {
    const openedAt = new Date(Date.now() - 3_600_000);
    const expiresAt = new Date(Date.now() + 23 * 3_600_000);
    mockReturning.mockResolvedValue([]);
    mockLimit.mockResolvedValue([
      { firstOpenedAt: openedAt, expiresAt, purgedAt: null },
    ]);

    const { POST } = await import("@/app/api/read/[token]/open/route");
    const res = await POST(
      new Request(`https://example.com/api/read/${VALID_TOKEN}/open`, {
        method: "POST",
      }),
      { params: Promise.resolve({ token: VALID_TOKEN }) }
    );

    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body).toEqual({
      alreadyOpened: true,
      firstOpenedAt: openedAt.toISOString(),
      expiresAt: expiresAt.toISOString(),
    });
  });

  it("returns 410 when edition is expired or purged", async () => {
    const expiredAt = new Date(Date.now() - 60_000);
    mockReturning.mockResolvedValue([]);
    mockLimit.mockResolvedValue([
      {
        firstOpenedAt: new Date(Date.now() - 25 * 3_600_000),
        expiresAt: expiredAt,
        purgedAt: null,
      },
    ]);

    const { POST } = await import("@/app/api/read/[token]/open/route");
    const res = await POST(
      new Request(`https://example.com/api/read/${VALID_TOKEN}/open`, {
        method: "POST",
      }),
      { params: Promise.resolve({ token: VALID_TOKEN }) }
    );

    expect(res.status).toBe(410);
    const body = await res.json();
    expect(body.error).toBe("Edition expired");
  });

  it("returns 404 when edition token does not exist", async () => {
    mockReturning.mockResolvedValue([]);
    mockLimit.mockResolvedValue([]);

    const { POST } = await import("@/app/api/read/[token]/open/route");
    const res = await POST(
      new Request(`https://example.com/api/read/${VALID_TOKEN}/open`, {
        method: "POST",
      }),
      { params: Promise.resolve({ token: VALID_TOKEN }) }
    );

    expect(res.status).toBe(404);
    const body = await res.json();
    expect(body.error).toBe("Edition not found");
  });
});
