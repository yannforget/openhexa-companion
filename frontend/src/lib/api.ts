/** Typed client for the companion server's `/api/*` JSON endpoints. */

export type PresetId = "read_only" | "write";

export interface PresetInfo {
  id: PresetId;
  label: string;
  /** One line, shown where the level is chosen. */
  summary: string;
  description: string;
}

export interface ConnectRequestData {
  request_id: string;
  client_name: string;
  redirect_host: string;
  openhexa_host: string;
  openhexa_url: string;
  default_preset: PresetId;
  presets: PresetInfo[];
  session: { user_email: string } | null;
  saved_workspaces: StoredWorkspace[];
}

export type ConnectWorkspaceInput =
  | { slug: string; token: string; preset: PresetId }
  | { slug: string; reuse: true; preset: PresetId };

export interface StoredWorkspace {
  slug: string;
  name: string;
  token_rejected: boolean;
}

export interface ClientGrant {
  id: string;
  name: string;
  hosts: string;
  created_at: string;
  last_used_at: string;
  workspaces: Record<string, PresetId | null>;
}

export interface ActiveCliSession {
  id: string;
  grant_id: string;
  client_name: string;
  workspace: string;
  level: PresetId;
  created_at: string;
  expires_at: string;
}

export interface AccountData {
  config: {
    openhexa_host: string;
    openhexa_url: string;
    mcp_url: string;
    skill_url: string;
    version: string;
  };
  default_preset: PresetId;
  presets: PresetInfo[];
  session: { user_email: string } | null;
  workspaces: StoredWorkspace[];
  grants: ClientGrant[];
  cli_sessions: ActiveCliSession[];
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export function fetchConnectRequest(requestId: string): Promise<ConnectRequestData> {
  return requestJson<ConnectRequestData>(`/api/connect?request=${encodeURIComponent(requestId)}`);
}

export function submitConnect(body: {
  request: string;
  action: "connect" | "cancel";
  workspaces?: ConnectWorkspaceInput[];
}): Promise<{ redirect_url: string }> {
  return requestJson<{ redirect_url: string }>("/api/connect", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function fetchAccount(): Promise<AccountData> {
  return requestJson<AccountData>("/api/account");
}

export function addWorkspace(slug: string, token: string): Promise<AccountData> {
  return requestJson<AccountData>("/api/account/workspaces", {
    method: "POST",
    body: JSON.stringify({ slug, token }),
  });
}

export function forgetWorkspace(slug: string): Promise<AccountData> {
  return requestJson<AccountData>(`/api/account/workspaces/${encodeURIComponent(slug)}`, {
    method: "DELETE",
  });
}

/** Change the level of the given workspaces for a client. Other workspaces are unaffected. */
export function updateGrantWorkspaces(
  grantId: string,
  workspaces: Record<string, PresetId | null>,
): Promise<AccountData> {
  return requestJson<AccountData>(
    `/api/account/grants/${encodeURIComponent(grantId)}/workspaces`,
    {
      method: "PUT",
      body: JSON.stringify({ workspaces }),
    },
  );
}

export function disconnectGrant(grantId: string): Promise<AccountData> {
  return requestJson<AccountData>(`/api/account/grants/${encodeURIComponent(grantId)}`, {
    method: "DELETE",
  });
}

export function revokeCliSession(sessionId: string): Promise<AccountData> {
  return requestJson<AccountData>(`/api/account/cli-sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
}

export function revokeAllCliSessions(): Promise<AccountData> {
  return requestJson<AccountData>("/api/account/cli-sessions", { method: "DELETE" });
}

export interface SecretApproveData {
  authenticated: boolean;
  openhexa_url?: string;
  user_email?: string;
  client_name?: string;
  workspace?: string;
  connection?: string;
  status?: "pending" | "approved" | "denied";
  /** Seconds left to decide. */
  expires_in?: number;
}

export function fetchApproveRequest(requestId: string): Promise<SecretApproveData> {
  return requestJson<SecretApproveData>(`/api/approve/${encodeURIComponent(requestId)}`);
}

export function submitApprove(
  requestId: string,
  action: "approve" | "deny",
): Promise<{ status: "approved" | "denied" }> {
  return requestJson<{ status: "approved" | "denied" }>(
    `/api/approve/${encodeURIComponent(requestId)}`,
    { method: "POST", body: JSON.stringify({ action }) },
  );
}

export function logout(): Promise<AccountData> {
  return requestJson<AccountData>("/api/account/logout", { method: "POST" });
}

async function requestJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(url, { ...init, headers, credentials: "same-origin" });
  const data = (await response.json().catch(() => null)) as { error?: string } | T | null;
  if (!response.ok) {
    const message =
      data && typeof data === "object" && "error" in data && typeof data.error === "string"
        ? data.error
        : `Request failed with HTTP ${response.status}`;
    throw new ApiError(message, response.status);
  }
  return data as T;
}
