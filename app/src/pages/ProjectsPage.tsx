import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { FileText, Plus, FolderKanban, ArrowRight, RotateCcw, Trash2, FilePlus2, AlertCircle } from "lucide-react";
import { COVER_SHEETS, data, sheetImage } from "../data";
import { useBoq } from "../lib/boq";
import { fmtMoney } from "../lib/format";
import { useApp } from "../lib/store";
import { projectName, projectPlace } from "../lib/loc";
import { useT } from "../lib/i18n";
import { deleteProject, fetchProjects, isDemoWithoutServer, retryJob } from "../lib/api";
import { openProject } from "../lib/project";
import { NewProjectModal } from "../components/NewProjectModal";

const TEXT_LABEL = { true: "Text layer", false: "Image only", partial: "Partly text" } as const;

type ProjectSummary = {
  id: string;
  code: string;
  title: string;
  client: string;
  designer: string;
  place: string;
  status?: "ready" | "processing" | "failed";
  error?: string | null;
  created_at: string;
  cover_sheets?: string[];
  cover_images?: string[];
  sheet_token?: string | null;
  sheets_count?: number;
  documents_count?: number;
  total_amount?: number;
  unpriced?: number;
  documents?: any[];
  job?: { id: string; status: string; total_pages: number; done_pages: number } | null;
};

export function ProjectsPage() {
  const t = useT();
  const navigate = useNavigate();
  const lang = useApp((s) => s.lang);
  const user = useApp((s) => s.user);
  const userEmail = useApp((s) => s.userEmail);
  const activeProjectId = useApp((s) => s.activeProjectId);
  const boq = useBoq();

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [showNewModal, setShowNewModal] = useState(false);
  const [addTo, setAddTo] = useState<{ id: string; title: string; buildings: string[] } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);

  const loadProjects = useCallback(async (quiet = false) => {
    window.clearTimeout(timer.current);
    try {
      if (!quiet) setLoading(true);
      const res = await fetchProjects();
      const list: ProjectSummary[] = res.projects || [];
      setProjects(list);
      setLoadError(null);
      // keep the progress of drawings being read up to date
      if (list.some((p) => p.status === "processing")) timer.current = window.setTimeout(() => loadProjects(true), 2000);
    } catch (e: any) {
      setLoadError(e?.message || t("Projects could not be loaded."));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    loadProjects();
    return () => window.clearTimeout(timer.current);
  }, [userEmail, loadProjects]);

  const open = async (projId: string, dest: "/overview" | "/drawings") => {
    setBusy(projId);
    setActionError(null);
    try {
      const { status } = await openProject(projId);
      if (status === "ready") navigate(dest);
      else loadProjects(true);
    } catch (err: any) {
      setActionError(err?.message || t("The project could not be opened."));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (proj: ProjectSummary) => {
    if (!confirm(t("Delete {p}? Its drawings, bill and every change are removed for good.", { p: proj.title }))) return;
    setBusy(proj.id);
    setActionError(null);
    try {
      await deleteProject(proj.id);
      if (useApp.getState().activeProjectId === proj.id) useApp.getState().setActiveProject("");
      await loadProjects(true);
    } catch (err: any) {
      setActionError(err?.message || t("The project could not be deleted."));
    } finally {
      setBusy(null);
    }
  };

  const retry = async (proj: ProjectSummary) => {
    if (!proj.job) return;
    setBusy(proj.id);
    try {
      await retryJob(proj.job.id);
      await loadProjects(true);
    } catch (err: any) {
      setActionError(err?.message || t("Could not retry."));
    } finally {
      setBusy(null);
    }
  };

  const demo = isDemoWithoutServer();

  return (
    <div className="page">
      <header className="page-head">
        <div className="page-titles">
          <h1>{t("Projects")}</h1>
          <p className="lead">{t("Each project is one drawing package. Open a project to see its bill, drawings and checks.")}</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn btn-primary" onClick={() => setShowNewModal(true)}>
            <Plus size={16} />
            <span>{t("New Project")}</span>
          </button>
        </div>
      </header>

      {loadError ? (
        <p className="notice notice-bad">
          <AlertCircle size={15} /> {loadError}{" "}
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => loadProjects()}>
            {t("Try again")}
          </button>
        </p>
      ) : null}
      {actionError ? <p className="notice notice-bad">{actionError}</p> : null}

      <div className="home-grid">
        {projects.map((proj) => {
          const status = proj.status || "ready";
          const isCurrent = proj.id === activeProjectId && status === "ready";
          const p = isCurrent ? data.project : { client: proj.client, designer: proj.designer, issued: proj.created_at.slice(0, 10) };
          const pTitle = isCurrent ? projectName(lang) : proj.title;
          const pPlace = isCurrent ? projectPlace(lang) : proj.place;
          // cover_images are image paths from the server (project folder + sheet id)
          const covers = proj.cover_images && proj.cover_images.length > 0 ? proj.cover_images : isCurrent ? COVER_SHEETS : [];
          const job = proj.job;
          const pct = job && job.total_pages ? Math.round((job.done_pages / job.total_pages) * 100) : 0;
          const buildings = [...new Set((proj.documents || []).map((d: any) => d.building_label).filter(Boolean))] as string[];

          return (
            <article key={proj.id} className="project-card card">
              {covers.length ? (
                <button
                  type="button"
                  className={`project-cover${covers.length === 1 ? " single-sheet" : ""}`}
                  onClick={() => status === "ready" && open(proj.id, "/drawings")}
                  aria-label={t("Open the drawings of this project")}
                  disabled={status !== "ready"}
                >
                  {covers.map((id) => (
                    <img key={id} src={sheetImage(id, true, proj.sheet_token)} alt="" loading="lazy" />
                  ))}
                </button>
              ) : (
                <div className="project-cover empty" aria-hidden="true" />
              )}
              <div className="project-body">
                <div className="project-status">
                  <span className={`status-dot${status === "ready" ? " on" : status === "failed" ? " bad" : " busy"}`} aria-hidden="true" />
                  {status === "ready"
                    ? job && (job.status === "queued" || job.status === "running")
                      ? t("Reading added drawings: {n}%", { n: pct })
                      : t("Bill generated")
                    : status === "processing"
                      ? job?.status === "queued"
                        ? t("Waiting in the queue")
                        : t("Reading the drawings: {n}%", { n: pct })
                      : t("The drawings could not be read")}
                </div>
                {status === "processing" ? (
                  <div className="gen-bar" aria-hidden="true">
                    <span style={{ width: `${pct}%` }} />
                  </div>
                ) : null}
                <h2>{pTitle}</h2>
                <p className="muted">{pPlace}</p>
                {status === "failed" && proj.error ? <p className="bad-text small">{proj.error}</p> : null}
                <dl className="project-facts">
                  <div>
                    <dt>{t("Client")}</dt>
                    <dd>{p.client || "—"}</dd>
                  </div>
                  <div>
                    <dt>{t("Designer")}</dt>
                    <dd>{p.designer || "—"}</dd>
                  </div>
                  <div>
                    <dt>{t("Issue")}</dt>
                    <dd>{t("Working design, {d}", { d: p.issued })}</dd>
                  </div>
                  <div>
                    <dt>{t("Bill total incl. VAT")}</dt>
                    <dd className="num-inline">
                      {status === "ready" ? `${fmtMoney(isCurrent ? boq.total : proj.total_amount || 0)} AZN` : "—"}
                      {status === "ready" && (isCurrent ? boq.unpriced : proj.unpriced) ? (
                        <small className="bad-text"> {t("{n} unpriced", { n: (isCurrent ? boq.unpriced : proj.unpriced) ?? 0 })}</small>
                      ) : null}
                    </dd>
                  </div>
                </dl>

                <div className="project-files">
                  <div className="project-files-head">
                    <strong>{t("Drawing package")}</strong>
                    <span className="muted small num-inline">
                      {t("{f} files, {s} sheets", {
                        f: proj.documents_count ?? (isCurrent ? (data.documents || []).length : 0),
                        s: proj.sheets_count ?? (isCurrent ? (data.sheets || []).length : 0),
                      })}
                    </span>
                  </div>
                  <ul>
                    {(proj.documents && proj.documents.length > 0 ? proj.documents : isCurrent && data.documents ? data.documents : []).map((d: any) => (
                      <li key={d.code}>
                        <FileText size={15} aria-hidden="true" />
                        <span className="truncate">{d.file}</span>
                        <span className="muted num-inline">{d.pages ?? ""}</span>
                        <span className={`layer layer-${String(d.text ?? true)}`}>{t(TEXT_LABEL[String(d.text ?? true) as "true" | "false" | "partial"])}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="project-actions">
                  {status === "ready" ? (
                    <>
                      <button type="button" className="btn btn-primary" disabled={busy === proj.id} onClick={() => open(proj.id, "/overview")}>
                        {t("Open project")}
                      </button>
                      <button type="button" className="btn btn-ghost" disabled={busy === proj.id} onClick={() => open(proj.id, "/drawings")}>
                        {t("Drawings")}
                      </button>
                      {!demo && proj.cover_images?.some((c) => c.includes("/")) ? (
                        <button
                          type="button"
                          className="btn btn-ghost"
                          disabled={busy === proj.id || job?.status === "queued" || job?.status === "running"}
                          onClick={() => setAddTo({ id: proj.id, title: proj.title, buildings })}
                        >
                          <FilePlus2 size={15} /> {t("Add drawings")}
                        </button>
                      ) : null}
                    </>
                  ) : null}
                  {status === "failed" && job ? (
                    <button type="button" className="btn btn-primary" disabled={busy === proj.id} onClick={() => retry(proj)}>
                      <RotateCcw size={15} /> {t("Retry")}
                    </button>
                  ) : null}
                  {!demo ? (
                    <button type="button" className="btn btn-ghost" disabled={busy === proj.id} onClick={() => remove(proj)} aria-label={t("Delete {p}", { p: proj.title })}>
                      <Trash2 size={15} />
                    </button>
                  ) : null}
                </div>
              </div>
            </article>
          );
        })}

        {!loading && !loadError && projects.length === 0 ? (
          <div className="card" style={{ padding: 32, textAlign: "center", display: "grid", placeItems: "center", minHeight: 280 }}>
            <FolderKanban size={40} style={{ color: "var(--muted)", marginBottom: 8 }} />
            <h3 style={{ margin: "4px 0" }}>{t("No projects in this workspace")}</h3>
            <p className="muted small" style={{ maxWidth: 360, margin: "0 auto 16px" }}>
              {t("You are signed in as {u}. Only you can see the projects you upload. Upload your first drawing set to generate a bill.", { u: user || userEmail })}
            </p>
            <button type="button" className="btn btn-primary" onClick={() => setShowNewModal(true)}>
              <Plus size={16} />
              <span>{t("Create First Project")}</span>
            </button>
          </div>
        ) : null}

        <button
          type="button"
          className="new-project"
          onClick={() => setShowNewModal(true)}
          style={{ cursor: "pointer", border: "2px dashed var(--line)", background: "var(--sheet-2)", textAlign: "left", width: "100%", padding: 24, borderRadius: 12, display: "flex", flexDirection: "column", justifyContent: "center" }}
        >
          <span className="new-icon" style={{ display: "inline-flex", padding: 8, borderRadius: "50%", background: "var(--gold-soft)", color: "var(--brand-dark)", width: "fit-content", marginBottom: 12 }}>
            <Plus size={22} />
          </span>
          <h3 style={{ margin: "0 0 6px" }}>{t("New project")}</h3>
          <p className="muted small" style={{ margin: "0 0 14px", lineHeight: 1.5 }}>
            {t("Add a drawing package: PDF drawing sets with optional rate schedules and client BOQ.")}
          </p>
          <span className="btn btn-outline btn-sm" style={{ alignSelf: "flex-start", display: "inline-flex", gap: 6, alignItems: "center" }}>
            <span>{t("Upload Drawing Package")}</span>
            <ArrowRight size={14} />
          </span>
        </button>
      </div>

      <NewProjectModal
        open={showNewModal || addTo != null}
        addTo={addTo}
        onClose={() => {
          setShowNewModal(false);
          setAddTo(null);
        }}
        onCreated={() => loadProjects(true)}
      />
    </div>
  );
}
