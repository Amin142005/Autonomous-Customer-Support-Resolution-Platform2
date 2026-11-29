import { afterEach, beforeEach, vi } from "vitest";
import { ApiError } from "@/lib/api";
import {
  PORTAL_TOKEN_KEY,
  clearPortalToken,
  getPortalToken,
  portalApi,
  setPortalToken,
} from "@/lib/portal-api";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

let assign: ReturnType<typeof vi.fn>;

beforeEach(() => {
  window.localStorage.clear();
  assign = vi.fn();
  Object.defineProperty(window, "location", { value: { assign }, writable: true });
});
afterEach(() => vi.unstubAllGlobals());

describe("portal token helpers", () => {
  it("round-trips the portal token under its own key", () => {
    setPortalToken("tok");
    expect(getPortalToken()).toBe("tok");
    expect(window.localStorage.getItem(PORTAL_TOKEN_KEY)).toBe("tok");
    clearPortalToken();
    expect(getPortalToken()).toBeNull();
  });

  it("does not touch the console token", () => {
    window.localStorage.setItem("clouddesk_token", "console");
    setPortalToken("portal");
    expect(window.localStorage.getItem("clouddesk_token")).toBe("console");
  });
});

describe("portalApi", () => {
  it("register posts without auth and never redirects on 409", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json(409, { detail: "Email already registered" }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(portalApi.register({ email: "a@b.c", password: "supersecret1", name: "A" })).rejects.toMatchObject(
      { status: 409 },
    );
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBeUndefined();
    expect(assign).not.toHaveBeenCalled();
  });

  it("sends the portal bearer token on authed calls", async () => {
    setPortalToken("portal-token");
    const fetchMock = vi.fn().mockResolvedValue(json(200, { items: [], total: 0, page: 1, page_size: 20 }));
    vi.stubGlobal("fetch", fetchMock);
    await portalApi.myTickets();
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer portal-token");
  });

  it("a 401 clears the portal token and redirects to the portal login", async () => {
    setPortalToken("old");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(401, { detail: "Invalid token" })));
    await expect(portalApi.myTickets()).rejects.toBeInstanceOf(ApiError);
    expect(getPortalToken()).toBeNull();
    expect(assign).toHaveBeenCalledWith("/portal/login?reason=expired");
  });
});
