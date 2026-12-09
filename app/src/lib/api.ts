/** Client for the Nobel BOQ backend. Every project call carries the signed session token.
 *
 * Production builds set VITE_API_URL (the Render service). Then the server is required: if it
 * cannot be reached the user is told so, and nothing falls back to the demo.
 *
 * A build without VITE_API_URL on a static host (local preview, the old Vercel demo) has no
 * server. There the demo accounts open a read-only demo of the bundled sample project in the
 * browser; anything that needs the server says so instead of failing silently.
 */
import raw from "../data/qobu.json";
import { DEFAULT_MARKUPS, type Adjustment, type MarkupRow } from "./estimate";
import { useApp, type ServerEstimate, type Session } from "./store";

const API_URL = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/+$/, "") || "";
const API_BASE = API_URL ? `${API_URL}/api` : "/api";

/** True when this build talks to a real server and must never fall back to the demo.
 * VITE_REQUIRE_SERVER=1 does the same for the copy served by the API itself (same origin, no URL). */
export const SERVER_REQUIRED = !!API_URL || import.meta.env.VITE_REQUIRE_SERVER === "1";

export const DEMO_EMAIL = "demo@nobel.az";
export const DEMO_PASSWORD = "demo";
export const DEMO_TOKEN = "demo-without-server";
const DEMO_PROJECT_ID = "proj_qobu";

type StaticAccount = { id: string; email: string; password: string; name: string; role: string };

/** Thrown when no API answers. */
export class NoServerError extends Error {
  constructor() {
    super(
      SERVER_REQUIRED
        ? "The Nobel BOQ server cannot be reached. Check your connection and try again in a minute."
        : "This site is running without its server, so sign-in and uploads are not available here.",
    );
    this.name = "NoServerError";
  }
}

export function isDemoWithoutServer() {
  return !SERVER_REQUIRED && useApp.getState().token === DEMO_TOKEN;
}

function needsServer(): never {
  throw new Error("This is the demo without a server. Uploading files, saving rates and comparing bills need the Nobel BOQ server.");
}

function getHeaders(isFormData = false): Record<string, string> {
  const headers: Record<string, string> = {};
  const token = useApp.getState().token;
  if (token && token !== DEMO_TOKEN) headers["Authorization"] = `Bearer ${token}`;
  if (!isFormData) headers["Content-Type"] = "application/json";
  return headers;
}

async function request(path: string, init: RequestInit = {}, fallbackError = "Request failed") {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
  } catch {
    throw new NoServerError();
  }
  const type = res.headers.get("content-type") || "";
  // A static host answers /api with 404/405, or with the app's own index.html
  const isHtml = type.includes("text/html");
  if (res.status === 404 && isHtml) throw new NoServerError();
  if (res.status === 405 || (res.ok && isHtml)) throw new NoServerError();
  if (!SERVER_REQUIRED && res.status === 404 && path.startsWith("/auth/")) throw new NoServerError();
  // A proxy with no server behind it, or a server that is starting, answers 5xx with no JSON body.
  if (res.status >= 500 && !type.includes("application/json")) throw new NoServerError();

  if (res.status === 401 && !path.startsWith("/auth/")) {
    // expired, invalid or disabled session: drop it and send the user to the sign-in page
    useApp.getState().signOut();
    if (!location.hash.includes("/login") && !location.pathname.endsWith("/login")) {
      location.assign(location.hash ? "#/login" : "/login");
    }
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: fallbackError }));
    throw new Error(typeof err.detail === "string" ? err.detail : fallbackError);
  }
  return res.json();
}

function demoSession(acc: StaticAccount): Session {
  return {
    token: DEMO_TOKEN,
    expires_at: Math.floor(Date.now() / 1000) + 7 * 24 * 3600,
    user: { id: acc.id, email: acc.email, name: acc.name, role: acc.role },
  };
}

export async function login(email: string, password: string): Promise<Session> {
  try {
    return await request("/auth/login", { method: "POST", headers: getHeaders(), body: JSON.stringify({ email, password }) }, "Sign-in failed");
  } catch (err) {
    if (err instanceof NoServerError && !SERVER_REQUIRED) {
      // Accounts of the browser-only demo. Not real security: the server holds the real accounts.
      const accounts: StaticAccount[] = [
        { id: "demo", email: DEMO_EMAIL, password: DEMO_PASSWORD, name: "Demo User", role: "Quantity Surveyor" },
        { id: "boya", email: "boya@nobel.az", password: "Boya-A6hAtMPAF9", name: "Boya", role: "Project Manager" },
      ];
      const acc = accounts.find((a) => a.email === email.trim().toLowerCase() && a.password === password);
      if (acc) return demoSession(acc);
      throw new Error("The email or password is not correct.");
    }
    throw err;
  }
}

export async function register(email: string, password: string, name: string): Promise<Session> {
  try {
    return await request("/auth/register", { method: "POST", headers: getHeaders(), body: JSON.stringify({ email, password, name }) }, "Could not create the account");
  } catch (err) {
    if (err instanceof NoServerError && !SERVER_REQUIRED) throw new Error("Accounts need the Nobel BOQ server, which this site is running without.");
    throw err;
  }
}

export type ServerConfig = { allow_signup: boolean; max_pdf_mb: number; max_pages: number; max_files: number; disciplines: string[] };

export async function fetchConfig(): Promise<ServerConfig> {
  try {
    return await request("/config", { headers: getHeaders() });
  } catch {
    return { allow_signup: false, max_pdf_mb: 200, max_pages: 500, max_files: 40, disciplines: [] };
  }
}

export function fetchMe(): Promise<Session["user"]> {
  return request("/auth/me", { headers: getHeaders() }, "Could not load the account");
}

const demoData = raw as any;

export async function fetchProjects() {
  if (isDemoWithoutServer()) {
    const p = demoData.project || {};
    return {
      projects: [{
        id: DEMO_PROJECT_ID,
        code: "qobu",
        title: p.name || "Qobu",
        client: p.client || "",
        designer: p.designer || "",
        place: p.place || "",
        status: "ready",
        created_at: "",
        cover_images: (demoData.sheets || []).slice(0, 4).map((s: any) => s.id),
        sheets_count: (demoData.sheets || []).length,
        documents_count: (demoData.documents || []).length,
        documents: demoData.documents || [],
      }],
    };
  }
  return request("/projects", { headers: getHeaders() }, "Failed to load projects");
}

export async function fetchProject(projectId: string) {
  if (isDemoWithoutServer()) {
    if (projectId !== DEMO_PROJECT_ID) throw new Error("Project not found.");
    return { id: DEMO_PROJECT_ID, status: "ready", data: demoData };
  }
  return request(`/projects/${encodeURIComponent(projectId)}`, { headers: getHeaders() }, "Failed to load project details");
}

export async function fetchSheetToken(projectId: string): Promise<{ sheet_token: string | null; sheet_token_expires: number | null }> {
  if (isDemoWithoutServer()) return { sheet_token: null, sheet_token_expires: null };
  return request(`/projects/${encodeURIComponent(projectId)}/sheet-token`, { headers: getHeaders() });
}

export function deleteProject(projectId: string) {
  if (isDemoWithoutServer()) needsServer();
  return request(`/projects/${encodeURIComponent(projectId)}`, { method: "DELETE", headers: getHeaders() }, "The project could not be deleted");
}

function uploadHeaders(uploadId?: string) {
  const h = getHeaders(true);
  if (uploadId) h["X-Upload-Id"] = uploadId;
  return h;
}

/** Create a project from one or more drawing PDFs. Returns at once with the job that reads them. */
export function createProject(formData: FormData, uploadId?: string): Promise<{ project_id: string; job_id: string }> {
  if (isDemoWithoutServer()) needsServer();
  return request("/projects", { method: "POST", headers: uploadHeaders(uploadId), body: formData }, "Project creation failed");
}

export function addProjectFiles(projectId: string, formData: FormData, uploadId?: string): Promise<{ project_id: string; job_id: string }> {
  if (isDemoWithoutServer()) needsServer();
  return request(`/projects/${encodeURIComponent(projectId)}/files`, { method: "POST", headers: uploadHeaders(uploadId), body: formData }, "The files could not be added");
}

export type JobStatus = {
  id: string;
  project_id: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  total_pages: number;
  done_pages: number;
  current_file: string | null;
  queue_position: number;
  error: string | null;
  warnings: string[];
  documents: { code: string; file: string; building_label: string; pages: number; status: string; error: string | null }[];
  result: { items_count: number; sheets_count: number; checks_count: number; rates_report: any; comparison: any } | null;
  adding: boolean;
};

export function fetchJob(jobId: string): Promise<JobStatus> {
  return request(`/jobs/${encodeURIComponent(jobId)}`, { headers: getHeaders() }, "Could not read the upload status");
}

export function retryJob(jobId: string): Promise<JobStatus> {
  return request(`/jobs/${encodeURIComponent(jobId)}/retry`, { method: "POST", headers: getHeaders() }, "Could not retry");
}

export function uploadRates(projectId: string, file: File) {
  if (isDemoWithoutServer()) needsServer();
  const fd = new FormData();
  fd.append("rates_file", file);
  return request(`/projects/${encodeURIComponent(projectId)}/rates`, { method: "POST", headers: getHeaders(true), body: fd }, "Failed to upload rates");
}

export async function updateManualRate(
  projectId: string,
  rateData: { key?: string; rate: number; unit?: string; en?: string; az?: string; group?: string },
) {
  if (isDemoWithoutServer()) {
    // demo: the change applies in this browser only
    const key = rateData.key || (rateData.en || "rate").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "") || "rate";
    const existing = (demoData.rates || {})[key] || {};
    const rate = { ...existing, ...rateData, unit: rateData.unit || existing.unit || "m³", group: rateData.group || existing.group || "Custom rates" };
    return { success: true, key, rate, all_rates: {} };
  }
  return request(`/projects/${encodeURIComponent(projectId)}/rates/manual`, { method: "POST", headers: getHeaders(), body: JSON.stringify(rateData) }, "Failed to update rate");
}

export function compareBoq(projectId: string, file: File) {
  if (isDemoWithoutServer()) needsServer();
  const fd = new FormData();
  fd.append("boq_file", file);
  return request(`/projects/${encodeURIComponent(projectId)}/compare`, { method: "POST", headers: getHeaders(true), body: fd }, "Failed to compare BOQ");
}

export async function fetchComparison(projectId: string) {
  if (isDemoWithoutServer()) return { has_comparison: false, summary: null, lines: [] };
  try {
    return await request(`/projects/${encodeURIComponent(projectId)}/comparison`, { headers: getHeaders() });
  } catch {
    return { has_comparison: false, summary: null, lines: [] };
  }
}

// ------------------------------------------------------------------ the bill

export type EstimateResponse = ServerEstimate & { target?: string };

/** Save one adjustment. In the browser-only demo it is applied locally. */
export async function saveAdjustment(projectId: string, a: Omit<Adjustment, "user" | "updated_at">): Promise<EstimateResponse | null> {
  if (isDemoWithoutServer()) {
    const target = a.target || `M-${Math.random().toString(36).slice(2, 10)}`;
    useApp.getState().setLocalEstimate(projectId, (e) => ({
      ...e,
      adjustments: [...e.adjustments.filter((x) => !(x.kind === a.kind && x.target === target)), { ...a, target }],
    }));
    return null;
  }
  const res: EstimateResponse = await request(`/projects/${encodeURIComponent(projectId)}/adjustments`, {
    method: "PUT", headers: getHeaders(), body: JSON.stringify(a),
  }, "The change was not saved");
  useApp.getState().applyServerState(projectId, res);
  return res;
}

export async function removeAdjustment(projectId: string, kind: Adjustment["kind"], target: string) {
  if (isDemoWithoutServer()) {
    useApp.getState().setLocalEstimate(projectId, (e) => ({ ...e, adjustments: e.adjustments.filter((x) => !(x.kind === kind && x.target === target)) }));
    return null;
  }
  const q = `kind=${encodeURIComponent(kind)}&target=${encodeURIComponent(target)}`;
  const res: EstimateResponse = await request(`/projects/${encodeURIComponent(projectId)}/adjustments?${q}`, {
    method: "DELETE", headers: getHeaders(),
  }, "The change was not removed");
  useApp.getState().applyServerState(projectId, res);
  return res;
}

export async function saveMarkups(projectId: string, markups: MarkupRow[] | "default") {
  if (isDemoWithoutServer()) {
    useApp.getState().setLocalEstimate(projectId, (e) => ({
      ...e,
      markups: markups === "default" ? DEFAULT_MARKUPS.map((m) => ({ ...m })) : markups,
      markupsCustom: markups !== "default",
    }));
    return null;
  }
  const res: EstimateResponse = await request(`/projects/${encodeURIComponent(projectId)}/markups`, {
    method: "PUT", headers: getHeaders(), body: JSON.stringify({ markups }),
  }, "The mark-ups were not saved");
  useApp.getState().applyServerState(projectId, res);
  return res;
}

export type AdjustmentHistoryRow = { kind: string; target: string; action: string; value: any; reason: string; user: string | null; at: string };

export async function fetchAdjustmentHistory(projectId: string): Promise<AdjustmentHistoryRow[]> {
  if (isDemoWithoutServer()) return [];
  return (await request(`/projects/${encodeURIComponent(projectId)}/adjustments/history`, { headers: getHeaders() })).history;
}

export type VersionSummary = { id: string; number: number; label: string; note: string; total: number; created_at: string; by: string | null };

export async function fetchVersions(projectId: string): Promise<VersionSummary[]> {
  if (isDemoWithoutServer()) return [];
  return (await request(`/projects/${encodeURIComponent(projectId)}/versions`, { headers: getHeaders() })).versions;
}

export function issueVersion(projectId: string, label: string, note: string): Promise<VersionSummary> {
  if (isDemoWithoutServer()) needsServer();
  return request(`/projects/${encodeURIComponent(projectId)}/versions`, {
    method: "POST", headers: getHeaders(), body: JSON.stringify({ label, note }),
  }, "The version could not be issued");
}

export function fetchVersion(projectId: string, versionId: string) {
  return request(`/projects/${encodeURIComponent(projectId)}/versions/${encodeURIComponent(versionId)}`, { headers: getHeaders() }, "Could not load the version");
}

// ------------------------------------------------------------------ usage

/** Record a browser-only action (export, print) for the usage overview. Never throws. */
export function reportUsage(kind: "export" | "print", projectId?: string, meta?: Record<string, string>) {
  if (isDemoWithoutServer() || !useApp.getState().token) return;
  request("/usage", { method: "POST", headers: getHeaders(), body: JSON.stringify({ kind, project_id: projectId, meta }) }).catch(() => {});
}

export type UsageAccount = {
  id: string;
  email: string;
  name: string;
  role: string;
  created_at: string;
  last_login_at: string | null;
  last_activity: string | null;
  disabled: boolean;
  is_admin: boolean;
  logins_7d: number;
  logins_30d: number;
  active_days_7d: number;
  active_days_30d: number;
  requests_30d: number;
  projects: number;
  projects_ready: number;
  files_processed: number;
  pages_processed: number;
  exports_30d: number;
  uploads_30d: number;
  edits_30d: number;
};

export type UsageSummary = {
  days: number;
  generated_at: string;
  totals: { accounts: number; active_7d: number; active_30d: number; projects: number; pages_processed: number; exports_30d: number };
  accounts: UsageAccount[];
  daily: { day: string; active_users: number; requests: number; logins: number; uploads: number; exports: number }[];
  recent: { at: string; kind: string; email: string | null; project: string | null; meta: Record<string, any> }[];
};

export function fetchUsage(days = 30): Promise<UsageSummary> {
  return request(`/admin/usage?days=${days}`, { headers: getHeaders() }, "Could not load usage");
}

export type AdminUser = {
  id: string;
  email: string;
  name: string;
  role: string;
  created_at: string;
  last_login_at: string | null;
  disabled: boolean;
  is_admin: boolean;
};

/** limit 0 means no limit; used counts active accounts besides the admins. */
export type AccountPlaces = { limit: number; used: number };

export function fetchAccounts(): Promise<AccountPlaces & { users: AdminUser[] }> {
  return request("/admin/users", { headers: getHeaders() }, "Could not load accounts");
}

export function createAccount(body: { email: string; name: string; password?: string }): Promise<AccountPlaces & { user: AdminUser; password: string | null }> {
  return request("/admin/users", { method: "POST", headers: getHeaders(), body: JSON.stringify(body) }, "Could not create the account");
}

export function resetAccountPassword(id: string, password?: string): Promise<{ password: string | null }> {
  return request(`/admin/users/${encodeURIComponent(id)}/password`, { method: "POST", headers: getHeaders(), body: JSON.stringify({ password: password || "" }) }, "Could not set the password");
}

export function setAccountDisabled(id: string, disabled: boolean): Promise<AccountPlaces & { user: AdminUser }> {
  return request(`/admin/users/${encodeURIComponent(id)}/access`, { method: "POST", headers: getHeaders(), body: JSON.stringify({ disabled }) }, "Could not change the account");
}
