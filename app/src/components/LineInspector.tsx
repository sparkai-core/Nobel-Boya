import { useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, RotateCcw } from "lucide-react";
import { data, sheetById, P } from "../data";
import type { Item, Source } from "../data/types";
import { effectiveQty, type Line } from "../lib/boq";
import { fmtMoney, fmtNum, fmtQty, unitLabel } from "../lib/format";
import { useApp } from "../lib/store";
import { EvidenceCrop } from "./EvidenceCrop";
import { methodHint, MethodTag, SeverityTag } from "./ui";
import { buildingShort, checkTitle, formulaText, noteText, sheetTitle } from "../lib/loc";
import { useT } from "../lib/i18n";
import { removeAdjustment, saveAdjustment, updateManualRate } from "../lib/api";
import { ManualLineEditor } from "./ManualLines";

export function LineInspector({ line }: { line: Line }) {
  if (line.manual) return <ManualLineEditor line={line} />;
  return <MeasuredLineInspector line={line} />;
}

function MeasuredLineInspector({ line }: { line: Line }) {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const setRate = useApp((s) => s.setRate);
  const mergeServerRates = useApp((s) => s.mergeServerRates);
  const rateOverridden = line.rate !== line.sampleRate;
  const [rateDraft, setRateDraft] = useState<string | null>(null);
  const [rateError, setRateError] = useState("");
  const other = lang === "az" ? line.en : line.az;

  const saveRate = (v: number) => {
    const pid = useApp.getState().activeProjectId;
    setRate(line.rateKey, v);
    setRateError("");
    if (!pid) return;
    updateManualRate(pid, { key: line.rateKey, rate: v })
      .then((res: any) => {
        if (res?.rate) mergeServerRates({ [line.rateKey]: res.rate });
        if (res?.totals) useApp.getState().applyServerState(pid, { totals: res.totals });
      })
      .catch((err) => {
        setRate(line.rateKey, null);
        setRateError(err.message || t("The rate was not saved."));
      });
  };

  return (
    <div className="inspector">
      <section className="insp-desc">
        <p className="insp-primary">{lang === "az" ? line.az : line.en}</p>
        <p className="insp-secondary">{other}</p>
      </section>

      <section className="insp-figures">
        <div className="figure">
          <span className="figure-label">{t("Quantity")}</span>
          <span className="figure-value num">
            {fmtQty(line.qty, line.unit)} <small>{unitLabel(line.unit, lang)}</small>
          </span>
          {line.adjusted ? (
            <span className="figure-note">
              {t("Printed {q}, {how}", {
                q: fmtQty(line.printedQty, line.unit),
                how:
                  line.adjusted === "fix"
                    ? t("corrected from a check")
                    : line.adjusted === "count"
                      ? t("counted {n} times", { n: line.count ?? 1 })
                      : t("overridden by hand"),
              })}
            </span>
          ) : null}
        </div>
        <div className="figure">
          <label className="figure-label" htmlFor={`rate-${line.id}`}>
            {t("Rate, AZN per {u}", { u: unitLabel(line.unit, lang) })}
          </label>
          <span className="rate-edit">
            <input
              id={`rate-${line.id}`}
              className="input num"
              inputMode="decimal"
              value={rateDraft ?? fmtNum(line.rate, 2)}
              onFocus={(e) => {
                setRateDraft(String(line.rate));
                requestAnimationFrame(() => e.target.select());
              }}
              onChange={(e) => setRateDraft(e.target.value)}
              onBlur={() => {
                const v = Number(String(rateDraft).replace(",", "."));
                if (rateDraft != null && rateDraft.trim() !== "" && Number.isFinite(v) && v >= 0 && v <= 10_000_000 && v !== line.rate) {
                  saveRate(v);
                } else if (rateDraft != null && rateDraft.trim() !== "" && !(Number.isFinite(v) && v >= 0 && v <= 10_000_000)) {
                  setRateError(t("Enter a rate of zero or more."));
                }
                setRateDraft(null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") (e.target as HTMLInputElement).blur();
              }}
            />
            {rateOverridden ? (
              <button type="button" className="icon-btn" title={t("Back to the saved rate {r}", { r: fmtNum(line.sampleRate) })} onClick={() => setRate(line.rateKey, null)}>
                <RotateCcw size={14} />
              </button>
            ) : null}
          </span>
          {rateError ? (
            <span className="figure-note bad-text">{rateError}</span>
          ) : (
            <span className="figure-note">
              {line.rate === 0 ? t("No rate yet: this line adds nothing to the total") : t("Rate of this project. Changing it changes every line that uses it.")}
            </span>
          )}
        </div>
        <div className="figure">
          <span className="figure-label">{t("Amount, AZN")}</span>
          <span className="figure-value num">{fmtMoney(line.amount)}</span>
        </div>
      </section>

      {line.checks.length ? (
        <section className="insp-checks">
          {line.checks.map((c) => (
            <Link key={c.id} to={`${P}/checks/${c.id}`} className={`insp-check sev-row-${c.severity}`}>
              <SeverityTag severity={c.severity} kind={c.kind} />
              <span>{checkTitle(c, lang)}</span>
              <ArrowUpRight size={14} />
            </Link>
          ))}
        </section>
      ) : null}

      <section className="insp-sources">
        <h3>{t("Where the number comes from")}</h3>
        {line.items.map((it) => (
          <ItemEvidence key={it.id} item={it} showQty={line.items.length > 1} />
        ))}
      </section>
    </div>
  );
}

function sheetsOf(item: Item): string[] {
  const out: string[] = [];
  for (const s of item.src) if (s.sheet && !out.includes(s.sheet) && (s.role == null || s.role === "repeat")) out.push(s.sheet);
  return out;
}

function ItemEvidence({ item, showQty }: { item: Item; showQty: boolean }) {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const pid = useApp((s) => s.activeProjectId);
  const adjustments = useApp((s) => s.estimate.adjustments);
  const override = adjustments.find((a) => a.kind === "qty_override" && a.target === item.id);
  const count = adjustments.find((a) => a.kind === "count" && a.target === item.id);
  const eff = effectiveQty(item, adjustments);
  const [editing, setEditing] = useState<null | "qty" | "count">(null);
  const [draft, setDraft] = useState(String(eff.value));
  const [reason, setReason] = useState(override?.reason ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const sheets = sheetsOf(item);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setEditing(null);
    } catch (err: any) {
      setError(err?.message || t("The change was not saved."));
    } finally {
      setBusy(false);
    }
  };

  const submit = () => {
    const v = Number(draft.replace(",", "."));
    if (!reason.trim()) return setError(t("Give a reason for the change."));
    if (editing === "count") {
      if (!Number.isInteger(v) || v < 1 || v > 100000) return setError(t("The count must be a whole number of 1 or more."));
      return run(() => saveAdjustment(pid, { kind: "count", target: item.id, value: { count: v }, reason: reason.trim() }));
    }
    if (!Number.isFinite(v) || v < 0 || v > 1e9) return setError(t("Enter a quantity of zero or more."));
    return run(() => saveAdjustment(pid, { kind: "qty_override", target: item.id, value: { qty: v }, reason: reason.trim() }));
  };

  return (
    <article className="evidence">
      <header className="evidence-head">
        <MethodTag method={item.method} />
        {showQty ? (
          <span className="evidence-qty num">
            {fmtQty(eff.value, item.unit)} {unitLabel(item.unit, lang)}
          </span>
        ) : null}
      </header>
      {showQty ? <p className="evidence-title">{lang === "az" ? item.az : item.en}</p> : null}
      <p className="evidence-hint">{methodHint(item.method, lang)}</p>
      {item.formula ? (
        <p className="formula">
          <span className="muted">{t("Formula")}</span> <span className="num">{formulaText(item.formula, lang)}</span>
        </p>
      ) : null}
      {item.note ? <p className="evidence-note">{noteText(item.id, item.note, lang)}</p> : null}
      <div className="evidence-sources">
        {item.src.map((s, i) => (
          <SourceCard key={i} source={s} itemId={item.id} index={i} />
        ))}
      </div>
      {sheets.length > 1 ? (
        <p className="evidence-note">
          {t("The same line is printed on {n} sheets ({s}) and is counted once.", { n: sheets.length, s: sheets.join(", ") })}
        </p>
      ) : null}
      <div className="override">
        {editing ? (
          <form
            className="override-form"
            onSubmit={(e) => {
              e.preventDefault();
              submit();
            }}
          >
            <input
              className="input num"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label={editing === "count" ? t("Number of elements") : t("Quantity")}
              inputMode="decimal"
              autoFocus
            />
            <input className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder={t("Reason (required)")} aria-label={t("Reason for the change")} />
            <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
              {t("Save")}
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(null)} disabled={busy}>
              {t("Cancel")}
            </button>
          </form>
        ) : (
          <div className="override-row">
            {override ? (
              <>
                <span className="small">
                  {t("Overridden to {q}: {r}", { q: fmtQty(Number(override.value.qty), item.unit), r: override.reason || "" })}
                </span>
                <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => run(() => removeAdjustment(pid, "qty_override", item.id))}>
                  {t("Restore printed value")}
                </button>
              </>
            ) : count ? (
              <>
                <span className="small">{t("Counted {n} times: {r}", { n: count.value.count, r: count.reason || "" })}</span>
                <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => run(() => removeAdjustment(pid, "count", item.id))}>
                  {t("Count once")}
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => {
                    setDraft(String(eff.value));
                    setReason("");
                    setEditing("qty");
                  }}
                >
                  {t("Override quantity")}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => {
                    setDraft(String(Math.max(2, sheets.length)));
                    setReason(sheets.length > 1 ? t("Counted each of {n} sheets separately", { n: sheets.length }) : "");
                    setEditing("count");
                  }}
                >
                  {sheets.length > 1 ? t("Count each sheet separately") : t("Set number of elements")}
                </button>
              </>
            )}
          </div>
        )}
        {error ? <p className="bad-text small">{error}</p> : null}
      </div>
    </article>
  );
}

export function SourceCard({ source, itemId, index, compact }: { source: Source; itemId?: string; index?: number; compact?: boolean }) {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const sheet = sheetById.get(source.sheet);
  const doc = data.documents.find((d) => d.code === sheet?.doc);
  const to = `/drawings/${source.sheet}${itemId != null ? `?item=${itemId}&src=${index ?? 0}` : ""}`;
  return (
    <figure className={`source${compact ? " compact" : ""}`}>
      <Link to={to} className="source-crop" aria-label={t("Open {s} at the marked value", { s: source.sheet })}>
        <EvidenceCrop source={source} />
      </Link>
      <figcaption>
        <div className="source-sheet">
          <Link to={to} className="source-link">
            {source.sheet}
            <ArrowUpRight size={13} />
          </Link>
          <span className="truncate">{sheet ? sheetTitle(sheet, lang) : ""}</span>
        </div>
        <blockquote lang="az" className="source-quote">
          {source.quote}
        </blockquote>
        {!compact ? (
          <div className="source-meta muted small">
            {t("{f}, page {p}", { f: doc?.file ?? "", p: sheet?.page ?? "" })}
            {sheet ? `, ${buildingShort(sheet.building, lang)}` : ""}
          </div>
        ) : null}
      </figcaption>
    </figure>
  );
}
