import { setSheetToken } from "../data";
import { fetchProject, fetchSheetToken } from "./api";
import { useApp } from "./store";

export type ProjectStatus = "ready" | "processing" | "failed";

/** Load a project from the server and make it the open project, with its saved edits. */
export async function openProject(projectId: string): Promise<{ status: ProjectStatus; job: any }> {
  let proj: any;
  try {
    proj = await fetchProject(projectId);
  } catch (err: any) {
    // deleted, or belongs to another account: forget it instead of showing stale data
    if (/not found/i.test(String(err?.message)) && useApp.getState().activeProjectId === projectId) useApp.getState().setActiveProject("");
    throw err;
  }
  const status: ProjectStatus = proj.status || "ready";
  if (status === "ready" && proj.data) {
    useApp.getState().setActiveProject(projectId, proj.data, proj);
    scheduleSheetTokenRefresh(projectId, proj.sheet_token_expires);
  }
  return { status, job: proj.job ?? null };
}

let refreshTimer: number | undefined;

/** Sheet image links expire after an hour: fetch a new token a few minutes before. */
export function scheduleSheetTokenRefresh(projectId: string, expires: number | null | undefined) {
  window.clearTimeout(refreshTimer);
  if (!expires) return;
  const ms = Math.max(30_000, expires * 1000 - Date.now() - 5 * 60_000);
  refreshTimer = window.setTimeout(async () => {
    if (useApp.getState().activeProjectId !== projectId || !useApp.getState().token) return;
    try {
      const t = await fetchSheetToken(projectId);
      setSheetToken(t.sheet_token);
      useApp.getState().bumpProjectRev();
      scheduleSheetTokenRefresh(projectId, t.sheet_token_expires);
    } catch {
      /* the next page load fetches a fresh token */
    }
  }, ms);
}
