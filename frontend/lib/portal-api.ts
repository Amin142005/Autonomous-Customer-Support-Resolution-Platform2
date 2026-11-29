// The customer portal's API surface. Mirrors lib/api.ts but with its own token key and
// login redirect, so a browser can hold a console session and a portal session at once.
import { API_URL, ApiError, NetworkError } from "./api";

export const PORTAL_TOKEN_KEY = "clouddesk_portal_token";

export function getPortalToken(): string | null {
  try {
    return window.localStorage.getItem(PORTAL_TOKEN_KEY);
  } catch {
    return null;
  }
}
export function setPortalToken(token: string): void {
  window.localStorage.setItem(PORTAL_TOKEN_KEY, token);
}
export function clearPortalToken(): void {
  try {
    window.localStorage.removeItem(PORTAL_TOKEN_KEY);
  } catch {
    /* storage unavailable: nothing to clear */
  }
}

export function redirectToPortalLogin(reason = "expired"): void {
  window.location.assign(`/portal/login?reason=${reason}`);
}

export interface PortalTicketSummary {
  id: string;
  ticket_number: string;
  subject: string;
  status: string;
  created_at: string;
}

export interface PortalTicketPage {
  items: PortalTicketSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface PortalMessage {
  id: string;
  sender: "customer" | "agent" | "system";
  sender_name: string;
  body: string;
  created_at: string;
}

export interface PortalTicketDetail {
  id: string;
  ticket_number: string;
  subject: string;
  status: string;
  created_at: string;
  messages: PortalMessage[];
}

interface PortalRequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
  /** false for register/login: a 401 there is a wrong credential, not an expired session. */
  auth?: boolean;
}

async function portalRequest<T>(path: string, opts: PortalRequestOptions = {}): Promise<T> {
  const { method = "GET", body, auth = true } = opts;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = auth ? getPortalToken() : null;
  if (token) headers.Authorization = `Bearer ${token}`;

  let res: Response;
  try {
    res = await fetch(new URL(path, API_URL).toString(), {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new NetworkError();
  }

  if (res.status === 401 && auth) {
    clearPortalToken();
    redirectToPortalLogin("expired");
    throw new ApiError(401, "Session expired");
  }
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") detail = data.detail;
      else if (Array.isArray(data?.detail))
        detail = data.detail.map((d: { msg?: string }) => d.msg).join("; ");
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

interface TokenResponse {
  access_token: string;
}

export const portalApi = {
  register: (payload: { email: string; password: string; name: string; company?: string }) =>
    portalRequest<TokenResponse>("/api/v1/auth/register", { method: "POST", body: payload, auth: false }),
  login: (payload: { email: string; password: string }) =>
    portalRequest<TokenResponse>("/api/v1/auth/login", { method: "POST", body: payload, auth: false }),

  myTickets: () => portalRequest<PortalTicketPage>("/api/v1/portal/tickets"),
  createTicket: (payload: { subject: string; body: string }) =>
    portalRequest<PortalTicketSummary>("/api/v1/portal/tickets", { method: "POST", body: payload }),
  ticket: (id: string) =>
    portalRequest<PortalTicketDetail>(`/api/v1/portal/tickets/${encodeURIComponent(id)}`),
  sendMessage: (id: string, body: string) =>
    portalRequest<PortalMessage>(`/api/v1/portal/tickets/${encodeURIComponent(id)}/messages`, {
      method: "POST",
      body: { body },
    }),
};
