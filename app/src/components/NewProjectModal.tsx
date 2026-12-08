import { useEffect, useRef, useState, type FormEvent } from "react";
import { Upload, X, FileText, CheckCircle2, AlertCircle, ReceiptText, Table2, Trash2 } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useT } from "../lib/i18n";
import { addProjectFiles, createProject, fetchConfig, fetchJob, type JobStatus, type ServerConfig } from "../lib/api";
import { openProject } from "../lib/project";

type Props = {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
  /** When set, the files are added to this existing project instead of creating a new one. */
  addTo?: { id: string; title: string; buildings: string[] } | null;
};

type PickedFile = { file: File; building: string; discipline: string };

const DISCIPLINES = ["Structure", "Architecture", "Services", "Electrical", "Mechanical", "Plumbing", "Master plan", "Landscape", "Other"];

function guessDiscipline(name: string): string {
  const n = name.toLowerCase();
  if (/konstr|struct|\bks\b|kj|km/.test(n)) return "Structure";
  if (/memar|arch|\bar\b|inzibati|plan/.test(n) && !/bas plan|master|baş plan/.test(n)) return "Architecture";
  if (/bas plan|baş plan|master|genplan|\bbp\b/.test(n)) return "Master plan";
  if (/elektr|elec|\beom\b/.test(n)) return "Electrical";
  if (/kommun|mep|servis|service|\bov\b|hvac|vent/.test(n)) return "Services";
  if (/su|plumb|kanal|\bvk\b/.test(n)) return "Plumbing";
  return "Other";
}

const newUploadId = () => `up-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export function NewProjectModal({ open, onClose, onCreated, addTo }: Props) {
  const t = useT();
  const navigate = useNavigate();
  const [title, setTitle] = useState("");
  const [client, setClient] = useState("");
  const [designer, setDesigner] = useState("");
  const [place, setPlace] = useState("");
  const [files, setFiles] = useState<PickedFile[]>([]);
  const [ratesFile, setRatesFile] = useState<File | null>(null);
  const [boqFile, setBoqFile] = useState<File | null>(null);
  const [config, setConfig] = useState<ServerConfig | null>(null);
  const [phase, setPhase] = useState<"form" | "uploading" | "reading" | "done">("form");
  const [job, setJob] = useState<JobStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const uploadId = useRef(newUploadId());
  const polling = useRef<number | undefined>(undefined);

  useEffect(() => {
    if (open) fetchConfig().then(setConfig);
    return () => window.clearTimeout(polling.current);
  }, [open]);

  if (!open) return null;

  const busy = phase !== "form";
  const defaultBuilding = addTo ? addTo.buildings[0] || addTo.title : title.trim() || t("Main building");
  const maxMb = config?.max_pdf_mb ?? 200;
  const maxFiles = config?.max_files ?? 40;

  const reset = () => {
    setTitle("");
    setClient("");
    setDesigner("");
    setPlace("");
    setFiles([]);
    setRatesFile(null);
    setBoqFile(null);
    setPhase("form");
    setJob(null);
    setError(null);
    uploadId.current = newUploadId();
  };

  const close = () => {
    if (phase === "uploading") return;
    window.clearTimeout(polling.current);
    // a job that is still being read keeps going on the server; the project list shows its progress
    if (phase === "reading" || phase === "done") onCreated();
    reset();
    onClose();
  };

  const pick = (list: FileList | null) => {
    if (!list) return;
    const next = [...files];
    for (const f of Array.from(list)) {
      if (!f.name.toLowerCase().endsWith(".pdf")) {
        setError(t("{f} is not a PDF. Drawing sets must be PDF files.", { f: f.name }));
        continue;
      }
      if (f.size > maxMb * 1024 * 1024) {
        setError(t("{f} is larger than {n} MB.", { f: f.name, n: maxMb }));
        continue;
      }
      if (next.some((x) => x.file.name === f.name && x.file.size === f.size)) continue;
      next.push({ file: f, building: "", discipline: guessDiscipline(f.name) });
    }
    if (next.length > maxFiles) {
      setError(t("Upload at most {n} files at a time.", { n: maxFiles }));
      return;
    }
    setFiles(next);
  };

  const poll = (jobId: string, projectId: string) => {
    fetchJob(jobId)
      .then(async (j) => {
        setJob(j);
        if (j.status === "done") {
          setPhase("done");
          await openProject(projectId);
          onCreated();
          reset();
          onClose();
          navigate(addTo ? "/overview" : "/generate");
          return;
        }
        if (j.status === "failed" || j.status === "cancelled") {
          setPhase("form");
          setError(j.error || t("The drawings could not be read."));
          onCreated();
          return;
        }
        polling.current = window.setTimeout(() => poll(jobId, projectId), 1000);
      })
      .catch((err) => {
        // a dropped connection should not lose the job: keep asking
        if (String(err?.message || "").includes("cannot be reached")) polling.current = window.setTimeout(() => poll(jobId, projectId), 3000);
        else {
          setPhase("form");
          setError(err?.message || t("Could not read the upload status."));
        }
      });
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    if (!addTo && !title.trim()) return setError(t("Please enter a project title."));
    if (!files.length) return setError(t("Add at least one drawing PDF."));
    setError(null);
    setPhase("uploading");
    const fd = new FormData();
    const meta = files.map((f) => ({ building: f.building.trim() || defaultBuilding, discipline: f.discipline }));
    fd.append("files_meta", JSON.stringify(meta));
    for (const f of files) fd.append("drawing_files", f.file);
    try {
      let res: { project_id: string; job_id: string };
      if (addTo) {
        res = await addProjectFiles(addTo.id, fd, uploadId.current);
      } else {
        fd.append("title", title.trim());
        fd.append("client", client.trim());
        fd.append("designer", designer.trim());
        fd.append("place", place.trim());
        if (ratesFile) fd.append("rates_file", ratesFile);
        if (boqFile) fd.append("boq_file", boqFile);
        res = await createProject(fd, uploadId.current);
      }
      setPhase("reading");
      poll(res.job_id, res.project_id);
    } catch (err: any) {
      setPhase("form");
      setError(err?.message || t("Failed to create project. Please ensure drawing is a valid PDF."));
    }
  };

  const totalPages = job?.total_pages || 0;
  const pct = totalPages ? Math.min(100, Math.round((job!.done_pages / totalPages) * 100)) : 0;
  const totalMb = files.reduce((a, f) => a + f.file.size, 0) / (1024 * 1024);
  const buildingOptions = [...new Set([...(addTo?.buildings || []), ...files.map((f) => f.building.trim()).filter(Boolean)])];

  return (
    <div className="modal-backdrop" onClick={close} role="dialog" aria-modal="true">
      <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 680 }}>
        <header className="modal-head">
          <div>
            <h2>{addTo ? t("Add drawings to {p}", { p: addTo.title }) : t("Create New Project")}</h2>
            <p className="muted small">
              {addTo
                ? t("New files are read and added to the bill. Rates and changes already saved are kept.")
                : t("Upload the drawing package: one PDF or several, for example structure, architecture and services.")}
            </p>
          </div>
          <button type="button" className="icon-btn-ghost" onClick={close} aria-label={t("Close")} disabled={phase === "uploading"}>
            <X size={18} />
          </button>
        </header>

        {phase === "uploading" || phase === "reading" || phase === "done" ? (
          <div className="modal-body upload-progress">
            <div className="gen-progress">
              <div className="gen-progress-row">
                <span className="gen-percent num-inline">{phase === "uploading" ? "" : `${pct}%`}</span>
                <span className="muted small">
                  {phase === "uploading"
                    ? t("Uploading {n} MB", { n: totalMb.toFixed(1) })
                    : job?.status === "queued"
                      ? t("Waiting: {n} upload(s) ahead in the queue", { n: Math.max(0, (job.queue_position || 1) - 1) })
                      : job?.current_file
                        ? t("Reading {f}: page {d} of {n}", { f: job.current_file, d: job.done_pages, n: totalPages })
                        : t("Building the bill")}
                </span>
              </div>
              <div className="gen-bar" aria-hidden="true">
                <span style={{ width: `${phase === "uploading" ? 4 : pct}%` }} />
              </div>
            </div>
            {job?.documents?.length ? (
              <ul className="upload-docs">
                {job.documents.map((d) => (
                  <li key={d.code}>
                    <FileText size={14} aria-hidden="true" />
                    <span className="truncate">{d.file}</span>
                    <span className="muted small">{d.building_label}</span>
                    <span className="muted small num-inline">{t("{n} pages", { n: d.pages })}</span>
                    <span className={`doc-state doc-${d.status}`}>{t(d.status === "done" ? "Read" : d.status === "running" ? "Reading" : d.status === "failed" ? "Failed" : "Waiting")}</span>
                  </li>
                ))}
              </ul>
            ) : null}
            <p className="muted small">
              {t("You can close this window: the drawings keep being read on the server, and the project list shows the progress.")}
            </p>
            <footer className="modal-foot" style={{ display: "flex", justifyContent: "flex-end" }}>
              <button type="button" className="btn btn-ghost" onClick={close} disabled={phase === "uploading"}>
                {t("Close")}
              </button>
            </footer>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="modal-body" style={{ display: "grid", gap: 16 }}>
            {error ? (
              <div className="alert alert-bad" style={{ display: "flex", alignItems: "center", gap: 8, padding: 10, borderRadius: 6, background: "rgba(220, 38, 38, 0.1)", color: "#dc2626", fontSize: 13 }}>
                <AlertCircle size={16} />
                <span>{error}</span>
              </div>
            ) : null}

            {!addTo ? (
              <>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                  <label className="field">
                    <span>{t("Project Name")} *</span>
                    <input className="input" placeholder={t("e.g. Dubai Marina Tower")} value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={120} />
                  </label>
                  <label className="field">
                    <span>{t("Location / City")}</span>
                    <input className="input" placeholder={t("e.g. Downtown Dubai")} value={place} onChange={(e) => setPlace(e.target.value)} maxLength={200} />
                  </label>
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                  <label className="field">
                    <span>{t("Client / Employer")}</span>
                    <input className="input" placeholder={t("e.g. Emaar Properties")} value={client} onChange={(e) => setClient(e.target.value)} maxLength={200} />
                  </label>
                  <label className="field">
                    <span>{t("Designer / Consultant")}</span>
                    <input className="input" placeholder={t("e.g. WSP Engineering")} value={designer} onChange={(e) => setDesigner(e.target.value)} maxLength={200} />
                  </label>
                </div>
              </>
            ) : null}

            <div className="modal-dropzone">
              <div className="dropzone-icon-circle">
                <Upload size={20} strokeWidth={2} />
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 4 }}>
                <span style={{ fontWeight: 600, fontSize: 14, color: "var(--ink)" }}>{t("Drawing PDFs")}</span>
                <span style={{ fontSize: 10, fontWeight: 600, color: "#dc2626", background: "rgba(220, 38, 38, 0.08)", padding: "2px 6px", borderRadius: 4 }}>{t("Required")}</span>
              </div>
              <p className="muted small" style={{ margin: "0 0 12px", maxWidth: 460 }}>
                {t("Vector PDFs exported from CAD are read. Scanned sheets are kept as images and flagged for measuring by hand. Up to {n} files, {m} MB each.", { n: maxFiles, m: maxMb })}
              </p>
              <input type="file" accept=".pdf,application/pdf" id="file-drawings" multiple style={{ display: "none" }} onChange={(e) => {
                pick(e.target.files);
                e.target.value = "";
              }} />
              <label htmlFor="file-drawings" className="btn btn-outline" style={{ cursor: "pointer", display: "inline-flex", gap: 8, alignItems: "center", padding: "8px 16px" }}>
                <FileText size={16} />
                <span>{files.length ? t("Add more PDFs") : t("Select PDF files")}</span>
              </label>
            </div>

            {files.length ? (
              <div className="file-labels">
                <div className="file-labels-head muted small">
                  <span>{t("File")}</span>
                  <span>{t("Building or structure")}</span>
                  <span>{t("Discipline")}</span>
                  <span />
                </div>
                {files.map((f, i) => (
                  <div key={`${f.file.name}-${i}`} className="file-label-row">
                    <span className="truncate" title={f.file.name}>
                      <CheckCircle2 size={13} style={{ color: "#16a34a" }} /> {f.file.name}
                      <small className="muted"> {(f.file.size / (1024 * 1024)).toFixed(1)} MB</small>
                    </span>
                    <input
                      className="input"
                      list="building-labels"
                      value={f.building}
                      placeholder={defaultBuilding}
                      onChange={(e) => setFiles(files.map((x, j) => (j === i ? { ...x, building: e.target.value } : x)))}
                      aria-label={t("Building of {f}", { f: f.file.name })}
                      maxLength={60}
                    />
                    <select className="input" value={f.discipline} onChange={(e) => setFiles(files.map((x, j) => (j === i ? { ...x, discipline: e.target.value } : x)))} aria-label={t("Discipline of {f}", { f: f.file.name })}>
                      {DISCIPLINES.map((d) => (
                        <option key={d} value={d}>
                          {t(d === "Structure" ? "Structural" : d)}
                        </option>
                      ))}
                    </select>
                    <button type="button" className="icon-btn" onClick={() => setFiles(files.filter((_, j) => j !== i))} aria-label={t("Remove {f}", { f: f.file.name })}>
                      <Trash2 size={14} />
                    </button>
                  </div>
                ))}
                <datalist id="building-labels">
                  {buildingOptions.map((b) => (
                    <option key={b} value={b} />
                  ))}
                </datalist>
                <p className="muted small">
                  {t("Files with the same building are one structure in the bill. A line printed on two sheets of the same building is counted once; lines of different buildings are never merged.")}
                </p>
              </div>
            ) : null}

            {!addTo ? (
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                <div className="modal-subcard">
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                      <ReceiptText size={16} style={{ color: "var(--accent)" }} />
                      <strong style={{ fontSize: 13 }}>{t("Custom Rates (Optional)")}</strong>
                    </div>
                    <p className="muted small" style={{ margin: 0 }}>{t("Upload .csv or .xlsx rate list")}</p>
                  </div>
                  <input type="file" accept=".csv,.xlsx,.xls" id="file-rates" style={{ display: "none" }} onChange={(e) => setRatesFile(e.target.files?.[0] || null)} />
                  <label htmlFor="file-rates" className="btn btn-outline btn-sm" style={{ cursor: "pointer", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 6, width: "100%", marginTop: 8 }}>
                    {ratesFile ? (
                      <>
                        <CheckCircle2 size={13} style={{ color: "#16a34a" }} />
                        <span className="truncate">{ratesFile.name}</span>
                      </>
                    ) : (
                      <>
                        <Upload size={13} />
                        <span>{t("Choose Rates File")}</span>
                      </>
                    )}
                  </label>
                </div>
                <div className="modal-subcard">
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                      <Table2 size={16} style={{ color: "var(--accent)" }} />
                      <strong style={{ fontSize: 13 }}>{t("Client BOQ (Optional)")}</strong>
                    </div>
                    <p className="muted small" style={{ margin: 0 }}>{t("Upload .xlsx to compare variances")}</p>
                  </div>
                  <input type="file" accept=".xlsx,.xls,.csv" id="file-boq" style={{ display: "none" }} onChange={(e) => setBoqFile(e.target.files?.[0] || null)} />
                  <label htmlFor="file-boq" className="btn btn-outline btn-sm" style={{ cursor: "pointer", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 6, width: "100%", marginTop: 8 }}>
                    {boqFile ? (
                      <>
                        <CheckCircle2 size={13} style={{ color: "#16a34a" }} />
                        <span className="truncate">{boqFile.name}</span>
                      </>
                    ) : (
                      <>
                        <Upload size={13} />
                        <span>{t("Choose BOQ to Compare")}</span>
                      </>
                    )}
                  </label>
                </div>
              </div>
            ) : null}

            <footer className="modal-foot" style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 8 }}>
              <button type="button" className="btn btn-ghost" onClick={close}>
                {t("Cancel")}
              </button>
              <button type="submit" className="btn btn-primary" disabled={!files.length}>
                {addTo ? t("Add and read the files") : t("Create & Generate BOQ")}
              </button>
            </footer>
          </form>
        )}
      </div>
    </div>
  );
}
