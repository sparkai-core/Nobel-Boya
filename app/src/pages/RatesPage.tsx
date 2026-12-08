import { Fragment, useMemo, useState } from "react";
import { ArrowDown, ArrowUp, RotateCcw, Upload, CheckCircle2, Plus, X, Trash2 } from "lucide-react";
import { data } from "../data";
import { buildBoq, useBoq } from "../lib/boq";
import { fmtMoney, fmtNum, fmtQty, unitLabel } from "../lib/format";
import { useApp } from "../lib/store";
import { PageHead } from "../components/Shell";
import { chainLabel, rateDesc, rateGroup } from "../lib/loc";
import { useT } from "../lib/i18n";
import { saveMarkups, uploadRates, updateManualRate } from "../lib/api";
import type { MarkupRow } from "../lib/estimate";

export function RatesPage() {
  const t = useT();
  const boq = useBoq();
  const rates = useApp((s) => s.rates);
  const activeProjectId = useApp((s) => s.activeProjectId);
  const mergeServerRates = useApp((s) => s.mergeServerRates);
  const addRateItem = useApp((s) => s.addRateItem);
  const lang = useApp((s) => s.lang);
  const setRate = useApp((s) => s.setRate);

  const [uploadMsg, setUploadMsg] = useState<string | null>(null);
  const [rateError, setRateError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [showAddModal, setShowAddModal] = useState(false);
  const [showAllRates, setShowAllRates] = useState(false);

  const saveRate = (key: string, v: number) => {
    setRate(key, v);
    setRateError(null);
    if (!activeProjectId) return;
    updateManualRate(activeProjectId, { key, rate: v })
      .then((res: any) => {
        if (res?.rate) mergeServerRates({ [key]: res.rate });
        if (res?.totals) useApp.getState().applyServerState(activeProjectId, { totals: res.totals });
      })
      .catch((err) => {
        setRate(key, null);
        setRateError(err.message || t("The rate was not saved."));
      });
  };

  const handleRatesUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setUploadMsg(null);
    try {
      if (!activeProjectId) throw new Error(t("Open a project first."));
      const res = await uploadRates(activeProjectId, file);
      mergeServerRates(res.rates || {});
      const rep = res.report || {};
      const parts = [
        t("{n} updated", { n: (rep.updated || []).length }),
        t("{n} added", { n: (rep.added || []).length }),
      ];
      if (rep.unchanged) parts.push(t("{n} unchanged", { n: rep.unchanged }));
      if ((rep.skipped || []).length) parts.push(t("{n} rows skipped", { n: rep.skipped.length }));
      if ((rep.conflicts || []).length) parts.push(t("{n} unit conflicts not applied", { n: rep.conflicts.length }));
      const detail = [...(rep.skipped || []), ...(rep.conflicts || [])]
        .slice(0, 3)
        .map((x: any) => t("row {r}: {why}", { r: x.row, why: x.reason }))
        .join("; ");
      setUploadMsg(`${file.name}: ${parts.join(", ")}${detail ? ` (${detail})` : ""}`);
      if (res.totals) useApp.getState().applyServerState(activeProjectId, { totals: res.totals });
    } catch (err: any) {
      setRateError(err.message || t("Failed to upload rates"));
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  };

  const rows = useMemo(() => {
    const usage = new Map<string, { qty: number; amount: number; lines: number }>();
    for (const l of boq.lines) {
      const u = usage.get(l.rateKey) ?? { qty: 0, amount: 0, lines: 0 };
      u.qty += l.qty;
      u.amount += l.amount;
      u.lines += 1;
      usage.set(l.rateKey, u);
    }
    const groups = new Map<string, { key: string; en: string; unit: string; sample: number; usage: { qty: number; amount: number; lines: number } }[]>();
    for (const [key, r] of Object.entries(data.rates || {})) {
      const u = usage.get(key);
      if (!u && !showAllRates) continue;
      const list = groups.get(r.group || "Other") ?? [];
      list.push({
        key,
        en: r.en,
        unit: r.unit,
        sample: r.rate,
        usage: u || { qty: 0, amount: 0, lines: 0 }
      });
      groups.set(r.group || "Other", list);
    }
    return [...groups.entries()];
  }, [boq.lines, showAllRates, data.rates]);

  return (
    <div className="page">
      <PageHead
        title={t("Rates and mark-ups")}
        lead={t("Rates come from the project rate library: the sample AZN rates, plus any rate schedule you upload. Lines read from the drawings that match no rate show 0.00 until you price them. Edits are saved to the project.")}
        actions={
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => setShowAddModal(true)}
              style={{ display: "inline-flex", gap: 6, alignItems: "center" }}
            >
              <Plus size={15} />
              <span>{t("Add Rate")}</span>
            </button>

            <label className="btn btn-outline" style={{ cursor: "pointer", display: "inline-flex", gap: 6, alignItems: "center" }}>
              <Upload size={15} />
              <span>{uploading ? t("Importing...") : t("Upload Rates (CSV / Excel)")}</span>
              <input type="file" accept=".csv,.xlsx,.xls" onChange={handleRatesUpload} style={{ display: "none" }} />
            </label>

            {uploadMsg ? (
              <span className="ok-text small" style={{ display: "inline-flex", alignItems: "center", gap: 4, background: "rgba(16, 185, 129, 0.1)", padding: "4px 8px", borderRadius: 4, color: "#059669" }}>
                <CheckCircle2 size={14} /> {uploadMsg}
              </span>
            ) : null}
            {rateError ? <span className="bad-text small">{rateError}</span> : null}
          </div>
        }
      />

      <MarkupEditor />

      {boq.unpriced ? (
        <p className="notice notice-warn">
          {t("{n} line(s) have no rate yet, so they add nothing to the total. Price them below or upload a rate schedule.", { n: boq.unpriced })}
        </p>
      ) : null}

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 20, marginBottom: 12 }}>
        <div style={{ display: "flex", gap: 8 }}>
          <button
            type="button"
            className={`btn btn-sm ${!showAllRates ? "btn-primary" : "btn-outline"}`}
            onClick={() => setShowAllRates(false)}
          >
            {t("Used in Bill")} ({boq.lines.length})
          </button>
          <button
            type="button"
            className={`btn btn-sm ${showAllRates ? "btn-primary" : "btn-outline"}`}
            onClick={() => setShowAllRates(true)}
          >
            {t("All Library Rates")} ({Object.keys(data.rates || {}).length})
          </button>
        </div>
        <span className="muted small">
          {t("Click any cell under 'Rate used' to adjust rate manually")}
        </span>
      </div>

      <div className="rates-table scroll">
        <table className="boq rates">
          <thead>
            <tr>
              <th scope="col">{t("Rate")}</th>
              <th scope="col">{t("Unit")}</th>
              <th scope="col" className="num">
                {t("Lines")}
              </th>
              <th scope="col" className="num">
                {t("Quantity")}
              </th>
              <th scope="col" className="num">
                {t("Sample")}
              </th>
              <th scope="col" className="num">
                {t("Rate used")}
              </th>
              <th scope="col" className="num">
                {t("Amount")}
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([group, list]) => (
              <Fragment key={group}>
                <tr className="row-section">
                  <td colSpan={6}>{rateGroup(group, lang)}</td>
                  <td className="num">{fmtMoney(list.reduce((a, r) => a + r.usage.amount, 0))}</td>
                </tr>
                {list.map((r) => (
                  <tr key={r.key} className="row-line">
                    <td className="desc">{rateDesc(r.key, lang)}</td>
                    <td className="unit">{unitLabel(r.unit, lang)}</td>
                    <td className="num muted">{r.usage.lines || "—"}</td>
                    <td className="num">{r.usage.qty > 0 ? fmtQty(r.usage.qty, r.unit) : "—"}</td>
                    <td className="num muted">{fmtNum(r.sample)}</td>
                    <td className="num">
                      <RateInput
                        value={rates[r.key] ?? r.sample}
                        edited={rates[r.key] != null}
                        onChange={(v) => {
                          if (v !== (rates[r.key] ?? r.sample)) saveRate(r.key, v);
                        }}
                      />
                    </td>
                    <td className="num amount">{r.usage.amount > 0 ? fmtMoney(r.usage.amount) : "—"}</td>
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      <AddRateModal
        open={showAddModal}
        onClose={() => setShowAddModal(false)}
        onAdded={(key, item) => {
          addRateItem(key, item);
          setUploadMsg(t("Added rate: {r} ({v} AZN/{u})", { r: item.en, v: item.rate, u: item.unit }));
        }}
      />
    </div>
  );
}

function AddRateModal({
  open,
  onClose,
  onAdded,
}: {
  open: boolean;
  onClose: () => void;
  onAdded: (key: string, item: any) => void;
}) {
  const t = useT();
  const activeProjectId = useApp((s) => s.activeProjectId);
  const [desc, setDesc] = useState("");
  const [group, setGroup] = useState("Concrete works");
  const [unit, setUnit] = useState("m³");
  const [rateVal, setRateVal] = useState("180.00");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!desc.trim()) {
      setError(t("Please enter a description for the rate"));
      return;
    }
    const num = parseFloat(rateVal.replace(",", "."));
    if (isNaN(num) || num < 0) {
      setError(t("Please enter a valid numeric rate"));
      return;
    }

    setSaving(true);
    setError("");
    try {
      const res = await updateManualRate(activeProjectId, {
        en: desc.trim(),
        az: desc.trim(),
        group,
        unit,
        rate: num,
      });
      onAdded(res.key, res.rate);
      onClose();
    } catch (err: any) {
      setError(err.message || t("Failed to save rate"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="modal-card" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 480 }}>
        <header className="modal-head">
          <div>
            <h2>{t("Add Commercial Rate")}</h2>
            <p className="muted small">{t("Add a new pricing item to this project's rate schedule.")}</p>
          </div>
          <button type="button" className="icon-btn-ghost" onClick={onClose} aria-label={t("Close")}>
            <X size={18} />
          </button>
        </header>

        <form onSubmit={handleSubmit} className="modal-body" style={{ display: "grid", gap: 14 }}>
          {error ? (
            <div className="alert alert-bad" style={{ padding: "8px 12px", borderRadius: 6, background: "rgba(220, 38, 38, 0.1)", color: "#dc2626", fontSize: 13 }}>
              {error}
            </div>
          ) : null}

          <label className="field">
            <span>{t("Description / Item Name")} *</span>
            <input
              className="input"
              placeholder={t("e.g. Reinforced concrete C30/37")}
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              required
              autoFocus
            />
          </label>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <label className="field">
              <span>{t("Trade Group")}</span>
              <select className="input" value={group} onChange={(e) => setGroup(e.target.value)}>
                <option value="Concrete works">Concrete works</option>
                <option value="Reinforcement">Reinforcement</option>
                <option value="Masonry">Masonry</option>
                <option value="Finishes">Finishes</option>
                <option value="Structural steelwork">Structural steelwork</option>
                <option value="Roofing and cladding">Roofing and cladding</option>
                <option value="Doors and windows">Doors and windows</option>
                <option value="Earthworks">Earthworks</option>
                <option value="Custom rates">Custom rates</option>
              </select>
            </label>

            <label className="field">
              <span>{t("Unit")}</span>
              <select className="input" value={unit} onChange={(e) => setUnit(e.target.value)}>
                <option value="m³">m³</option>
                <option value="m²">m²</option>
                <option value="kg">kg</option>
                <option value="t">t</option>
                <option value="m">m</option>
                <option value="no">no</option>
                <option value="pcs">pcs</option>
              </select>
            </label>
          </div>

          <label className="field">
            <span>{t("Unit Rate (AZN)")} *</span>
            <input
              className="input num"
              type="number"
              step="any"
              min="0"
              placeholder="0.00"
              value={rateVal}
              onChange={(e) => setRateVal(e.target.value)}
              required
            />
          </label>

          <footer className="modal-foot" style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 10 }}>
            <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
              {t("Cancel")}
            </button>
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? t("Saving...") : t("Add to Schedule")}
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}

function RateInput({ value, edited, onChange }: { value: number; edited: boolean; onChange: (v: number) => void }) {
  const t = useT();
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      className={`input input-cell num${edited ? " edited" : ""}`}
      inputMode="decimal"
      value={draft ?? fmtNum(value)}
      onFocus={(e) => {
        setDraft(String(value));
        requestAnimationFrame(() => e.target.select());
      }}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => {
        const v = Number(String(draft).replace(",", "."));
        if (draft != null && Number.isFinite(v) && v >= 0) onChange(v);
        setDraft(null);
      }}
      onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
      aria-label={t("Rate")}
    />
  );
}

/** Percent shown with up to 4 decimals; the rate is stored as a fraction (18% = 0.18). */
const pctText = (rate: number) => String(Number((rate * 100).toFixed(4)));
const fromPct = (pct: number) => Number((pct / 100).toPrecision(12));

function PercentInput({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      className="input num"
      inputMode="decimal"
      aria-label={label}
      value={draft ?? pctText(value)}
      onFocus={(e) => {
        setDraft(pctText(value));
        requestAnimationFrame(() => e.target.select());
      }}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => {
        const v = Number(String(draft).replace(",", "."));
        if (draft != null && draft.trim() !== "" && Number.isFinite(v) && v >= 0 && v <= 100) onChange(fromPct(v));
        setDraft(null);
      }}
      onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
    />
  );
}

function MarkupEditor() {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const pid = useApp((s) => s.activeProjectId);
  const saved = useApp((s) => s.estimate.markups);
  const custom = useApp((s) => s.estimate.markupsCustom);
  const adjustments = useApp((s) => s.estimate.adjustments);
  const rates = useApp((s) => s.rates);
  const projectRev = useApp((s) => s.projectRev);
  const [draft, setDraft] = useState<MarkupRow[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const rows = draft ?? saved;
  const dirty = draft != null && JSON.stringify(draft) !== JSON.stringify(saved);
  // live preview of the draft: same calculation as the saved bill
  const preview = useMemo(() => buildBoq(rates, rows, adjustments), [rates, rows, adjustments, projectRev]);

  const edit = (i: number, patch: Partial<MarkupRow>) => setDraft(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const move = (i: number, d: -1 | 1) => {
    const next = [...rows];
    const j = i + d;
    if (j < 0 || j >= next.length) return;
    [next[i], next[j]] = [next[j]!, next[i]!];
    setDraft(next);
  };
  const add = () => setDraft([...rows, { key: `markup_${rows.length + 1}`, label: t("New mark-up"), rate: 0, base: "running" }]);
  const remove = (i: number) => setDraft(rows.filter((_, j) => j !== i));

  const save = async (value: MarkupRow[] | "default") => {
    if (value !== "default" && value.some((m) => !m.label.trim())) return setError(t("Every mark-up needs a name."));
    setBusy(true);
    setError("");
    try {
      await saveMarkups(pid, value);
      setDraft(null);
    } catch (err: any) {
      setError(err?.message || t("The mark-ups were not saved."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel markups">
      <header className="panel-head">
        <h2>{t("Mark-ups, in calculation order")}</h2>
        <span className="muted small">{t("Each mark-up applies either to the running total above it, or to the works total only.")}</span>
      </header>
      <table className="markup-table">
        <thead>
          <tr>
            <th scope="col">{t("Mark-up")}</th>
            <th scope="col" className="num">{t("Rate, %")}</th>
            <th scope="col">{t("Applies to")}</th>
            <th scope="col" className="num">{t("Amount, AZN")}</th>
            <th scope="col" className="num">{t("Running total")}</th>
            <th scope="col" aria-label={t("Order")} />
          </tr>
        </thead>
        <tbody>
          {preview.chain.filter((c) => c.rate == null).map((c) => (
            <tr key={c.key} className="markup-base">
              <td>{chainLabel(c.key, c.label, lang)}</td>
              <td />
              <td />
              <td className="num">{fmtMoney(c.amount)}</td>
              <td className="num">{fmtMoney(c.running)}</td>
              <td />
            </tr>
          ))}
          {rows.map((m, i) => {
            const step = preview.chain.filter((c) => c.rate != null)[i];
            return (
              <tr key={`${m.key}-${i}`}>
                <td>
                  <input className="input" value={m.label} onChange={(e) => edit(i, { label: e.target.value })} aria-label={t("Name of mark-up {n}", { n: i + 1 })} />
                </td>
                <td className="num">
                  <PercentInput value={m.rate} onChange={(v) => edit(i, { rate: v })} label={t("Rate of {m}", { m: m.label })} />
                </td>
                <td>
                  <select className="input" value={m.base} onChange={(e) => edit(i, { base: e.target.value as MarkupRow["base"] })} aria-label={t("What {m} applies to", { m: m.label })}>
                    <option value="running">{t("Running total")}</option>
                    <option value="works">{t("Works only")}</option>
                  </select>
                </td>
                <td className="num">{step ? fmtMoney(step.amount) : ""}</td>
                <td className="num">{step ? fmtMoney(step.running) : ""}</td>
                <td className="markup-order">
                  <button type="button" className="icon-btn" onClick={() => move(i, -1)} disabled={i === 0} aria-label={t("Move up")}>
                    <ArrowUp size={14} />
                  </button>
                  <button type="button" className="icon-btn" onClick={() => move(i, 1)} disabled={i === rows.length - 1} aria-label={t("Move down")}>
                    <ArrowDown size={14} />
                  </button>
                  <button type="button" className="icon-btn" onClick={() => remove(i)} aria-label={t("Remove {m}", { m: m.label })}>
                    <Trash2 size={14} />
                  </button>
                </td>
              </tr>
            );
          })}
          <tr className="markup-total">
            <td>{t("Total including VAT")}</td>
            <td />
            <td />
            <td />
            <td className="num">{fmtMoney(preview.total)}</td>
            <td />
          </tr>
        </tbody>
      </table>
      <div className="markup-actions">
        <button type="button" className="btn btn-ghost btn-sm" onClick={add} disabled={rows.length >= 10}>
          <Plus size={14} /> {t("Add mark-up")}
        </button>
        {custom || dirty ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => save("default")} disabled={busy}>
            <RotateCcw size={14} /> {t("Restore default mark-ups")}
          </button>
        ) : null}
        {dirty ? (
          <>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDraft(null)} disabled={busy}>
              {t("Discard changes")}
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => save(rows)} disabled={busy}>
              {t("Save mark-ups")}
            </button>
          </>
        ) : null}
        {error ? <span className="bad-text small">{error}</span> : null}
      </div>
    </section>
  );
}
