import { useCallback, useEffect, useState } from "react";
import { Download, FileCheck2, Printer } from "lucide-react";
import { data } from "../data";
import { toBoq, useBoq, type Boq } from "../lib/boq";
import { exportFileName, exportWorkbook } from "../lib/exportXlsx";
import { printBill } from "../lib/printReport";
import { fmtMoney } from "../lib/format";
import { useApp } from "../lib/store";
import { PageHead } from "../components/Shell";
import { useT } from "../lib/i18n";
import { fetchVersion, fetchVersions, isDemoWithoutServer, issueVersion, reportUsage, type VersionSummary } from "../lib/api";
import type { Adjustment } from "../lib/estimate";

export function ExportPage() {
  const t = useT();
  const boq = useBoq();
  const adjustments = useApp((s) => s.estimate.adjustments);
  const pid = useApp((s) => s.activeProjectId);
  const rates = useApp((s) => s.rates);
  const lang = useApp((s) => s.lang);
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">("idle");
  const sources = data.items.reduce((a, i) => a + i.src.length, 0);
  const fixes = Object.fromEntries(adjustments.filter((a) => a.kind === "fix_accepted").map((a) => [a.target, true])) as Record<string, boolean>;
  const n = (kind: Adjustment["kind"]) => adjustments.filter((a) => a.kind === kind).length;

  const sheets = [
    { name: t("Summary"), what: t("Collection by structure and the mark-up chain to {t} AZN.", { t: fmtMoney(boq.total) }) },
    { name: t("Bill"), what: t("{n} lines in Azerbaijani and English with unit, quantity, rate, amount as a live formula, evidence type and sheet numbers.", { n: boq.lines.length + boq.manual.lines.length }) },
    { name: t("Takeoff and sources"), what: t("{q} quantities and {s} sources: file, page and the printed text each number was read from.", { q: data.items.length, s: sources }) },
    { name: t("Checks"), what: t("{n} findings and agreements, with what the bill uses for each.", { n: data.checks.length }) },
    { name: t("Rates"), what: t("The rate library of the project and the rates used.") },
    { name: t("Not in the package"), what: t("{n} items the drawings do not quantify.", { n: data.gaps.length }) },
    ...(adjustments.some((a) => a.kind !== "manual_line") ? [{ name: t("Changes"), what: t("Every quantity change and correction, with its reason.") }] : []),
  ];

  const changes = [
    Object.keys(rates).length ? t("{n} rates not yet saved", { n: Object.keys(rates).length }) : null,
    n("qty_override") ? t("{n} quantity overrides", { n: n("qty_override") }) : null,
    n("count") ? t("{n} counts", { n: n("count") }) : null,
    n("fix_accepted") ? t("{n} corrections from checks", { n: n("fix_accepted") }) : null,
    n("manual_line") ? t("{n} manual lines", { n: n("manual_line") }) : null,
  ].filter(Boolean);

  return (
    <div className="page">
      <PageHead title={t("Export")} lead={t("One Excel workbook for the quantity surveyor. Every number keeps its sheet reference, so it can be checked without this app.")} />
      <section className="panel export">
        <ol className="export-sheets">
          {sheets.map((s, i) => (
            <li key={s.name}>
              <span className="export-n num">{i + 1}</span>
              <div>
                <strong>{s.name}</strong>
                <p className="muted">{s.what}</p>
              </div>
            </li>
          ))}
        </ol>
        <footer className="export-foot">
          <p className="muted small">{changes.length ? t("Includes {c}.", { c: changes.join(", ") }) : t("Uses the printed quantities and the project rates.")}</p>
          {boq.unpriced ? <p className="bad-text small">{t("{n} line(s) have no rate and add nothing to the total.", { n: boq.unpriced })}</p> : null}
          <button
            type="button"
            className="btn btn-primary btn-lg"
            disabled={state === "busy"}
            onClick={async () => {
              setState("busy");
              try {
                await exportWorkbook(boq, fixes, { adjustments });
                reportUsage("export", pid, { format: "xlsx" });
                setState("done");
              } catch (e) {
                console.error(e);
                setState("error");
              }
            }}
          >
            {state === "busy" ? <span className="spinner light" /> : <Download size={18} />}
            {state === "busy" ? t("Building the workbook") : t("Download {f}", { f: exportFileName() })}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-lg"
            onClick={() => {
              if (printBill(boq, lang)) reportUsage("print", pid, { format: "pdf" });
            }}
          >
            <Printer size={18} /> {t("Print or save the bill as PDF")}
          </button>
          {state === "done" ? <p className="ok-text small">{t("Downloaded.")}</p> : null}
          {state === "error" ? <p className="bad-text small">{t("The workbook could not be built. Reload the page and try again.")}</p> : null}
        </footer>
      </section>
      {isDemoWithoutServer() ? null : <Versions currentTotal={boq.total} />}
    </div>
  );
}

function Versions({ currentTotal }: { currentTotal: number }) {
  const t = useT();
  const pid = useApp((s) => s.activeProjectId);
  const lang = useApp((s) => s.lang);
  const [list, setList] = useState<VersionSummary[]>([]);
  const [label, setLabel] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    if (!pid) return;
    fetchVersions(pid).then(setList).catch(() => setList([]));
  }, [pid]);
  useEffect(load, [load]);

  const issue = async () => {
    setBusy("issue");
    setError("");
    try {
      await issueVersion(pid, label.trim(), note.trim());
      setLabel("");
      setNote("");
      load();
    } catch (err: any) {
      setError(err?.message || t("The version could not be issued."));
    } finally {
      setBusy(null);
    }
  };

  const open = async (v: VersionSummary, how: "xlsx" | "pdf") => {
    setBusy(v.id + how);
    setError("");
    try {
      const full = await fetchVersion(pid, v.id);
      const frozen: Boq = toBoq(full.snapshot.result);
      const fixes = Object.fromEntries(
        (full.snapshot.inputs?.adjustments || []).filter((a: Adjustment) => a.kind === "fix_accepted").map((a: Adjustment) => [a.target, true]),
      ) as Record<string, boolean>;
      const meta = { number: v.number, label: v.label, created_at: v.created_at, by: v.by };
      if (how === "xlsx") {
        await exportWorkbook(frozen, fixes, { adjustments: full.snapshot.inputs?.adjustments || [], version: meta });
        reportUsage("export", pid, { format: "xlsx", version: String(v.number) });
      } else if (printBill(frozen, lang, meta)) {
        reportUsage("print", pid, { format: "pdf", version: String(v.number) });
      }
    } catch (err: any) {
      setError(err?.message || t("The version could not be opened."));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="panel versions">
      <header className="panel-head">
        <h2>{t("Issued versions")}</h2>
        <span className="muted small">{t("Issuing freezes the bill as it is now. Later changes do not alter an issued version.")}</span>
      </header>
      <div className="version-issue">
        <input className="input" value={label} onChange={(e) => setLabel(e.target.value)} placeholder={t("Name, e.g. Tender issue")} aria-label={t("Version name")} />
        <input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("Note (optional)")} aria-label={t("Version note")} />
        <button type="button" className="btn btn-primary" onClick={issue} disabled={busy != null}>
          <FileCheck2 size={16} /> {t("Issue version at {t} AZN", { t: fmtMoney(currentTotal) })}
        </button>
      </div>
      {error ? <p className="bad-text small">{error}</p> : null}
      {list.length ? (
        <table className="boq versions-table">
          <thead>
            <tr>
              <th scope="col">{t("Version")}</th>
              <th scope="col">{t("Issued")}</th>
              <th scope="col">{t("By")}</th>
              <th scope="col" className="num">{t("Total, AZN")}</th>
              <th scope="col" />
            </tr>
          </thead>
          <tbody>
            {list.map((v) => (
              <tr key={v.id}>
                <td>
                  <strong>{v.number}. {v.label}</strong>
                  {v.note ? <div className="muted small">{v.note}</div> : null}
                </td>
                <td className="num-inline">{v.created_at.replace("T", " ").slice(0, 16)}</td>
                <td>{v.by ?? ""}</td>
                <td className="num">{fmtMoney(v.total)}</td>
                <td className="version-actions">
                  <button type="button" className="btn btn-ghost btn-sm" disabled={busy != null} onClick={() => open(v, "xlsx")}>
                    <Download size={14} /> {t("Excel")}
                  </button>
                  <button type="button" className="btn btn-ghost btn-sm" disabled={busy != null} onClick={() => open(v, "pdf")}>
                    <Printer size={14} /> {t("PDF")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted small">{t("No version has been issued yet.")}</p>
      )}
    </section>
  );
}
