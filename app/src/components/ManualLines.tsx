import { useState, type FormEvent } from "react";
import { Plus, Trash2 } from "lucide-react";
import { data } from "../data";
import type { Line } from "../lib/boq";
import { fmtMoney, fmtQty, unitLabel } from "../lib/format";
import { useT } from "../lib/i18n";
import { useApp } from "../lib/store";
import { removeAdjustment, saveAdjustment } from "../lib/api";

type Draft = { en: string; unit: string; qty: string; rate: string; section: string; building: string; reason: string };

const UNITS = ["m³", "m²", "m", "kg", "t", "ədəd", "dəst", "sum"];

function draftOf(line?: Line): Draft {
  return {
    en: line?.en ?? "",
    unit: line?.unit ?? "m³",
    qty: line ? String(line.qty) : "",
    rate: line ? String(line.rate) : "",
    section: line?.section ?? "other",
    building: line?.building ?? "",
    reason: line?.reason ?? "",
  };
}

function ManualForm({ initial, onDone, submitLabel }: { initial?: Line; onDone: () => void; submitLabel: string }) {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const pid = useApp((s) => s.activeProjectId);
  const [d, setD] = useState<Draft>(draftOf(initial));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => setD({ ...d, [k]: e.target.value });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const qty = Number(d.qty.replace(",", "."));
    const rate = Number(d.rate.replace(",", "."));
    if (!d.en.trim()) return setError(t("Describe the line."));
    if (!d.unit.trim()) return setError(t("Give the unit."));
    if (!(d.qty.trim() !== "" && Number.isFinite(qty) && qty >= 0 && qty <= 1e9)) return setError(t("Enter a quantity of zero or more."));
    if (!(d.rate.trim() !== "" && Number.isFinite(rate) && rate >= 0 && rate <= 1e7)) return setError(t("Enter a rate of zero or more."));
    if (!d.reason.trim()) return setError(t("Say where the quantity comes from."));
    setBusy(true);
    setError("");
    try {
      await saveAdjustment(pid, {
        kind: "manual_line",
        target: initial?.id ?? "",
        value: { en: d.en.trim(), az: d.en.trim(), unit: d.unit.trim(), qty, rate, section: d.section, building: d.building },
        reason: d.reason.trim(),
      });
      onDone();
    } catch (err: any) {
      setError(err?.message || t("The line was not saved."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="manual-form" onSubmit={submit}>
      <label className="field">
        <span>{t("Description")}</span>
        <input className="input" value={d.en} onChange={set("en")} placeholder={t("e.g. Excavation for foundations")} autoFocus />
      </label>
      <div className="manual-grid">
        <label className="field">
          <span>{t("Unit")}</span>
          <input className="input" list="manual-units" value={d.unit} onChange={set("unit")} />
          <datalist id="manual-units">
            {UNITS.map((u) => (
              <option key={u} value={u} />
            ))}
          </datalist>
        </label>
        <label className="field">
          <span>{t("Quantity")}</span>
          <input className="input num" inputMode="decimal" value={d.qty} onChange={set("qty")} />
        </label>
        <label className="field">
          <span>{t("Rate, AZN")}</span>
          <input className="input num" inputMode="decimal" value={d.rate} onChange={set("rate")} />
        </label>
      </div>
      <div className="manual-grid">
        <label className="field">
          <span>{t("Trade")}</span>
          <select className="input" value={d.section} onChange={set("section")}>
            {(data.sections || []).map((s) => (
              <option key={s.id} value={s.id}>
                {lang === "az" ? s.az : s.en}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{t("Structure")}</span>
          <select className="input" value={d.building} onChange={set("building")}>
            <option value="">{t("Whole project")}</option>
            {(data.buildings || []).map((b) => (
              <option key={b.id} value={b.id}>
                {lang === "az" ? b.az : b.en}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label className="field">
        <span>{t("Where the quantity comes from (required)")}</span>
        <input className="input" value={d.reason} onChange={set("reason")} placeholder={t("e.g. Measured from the foundation plan KS-4")} />
      </label>
      {error ? <p className="bad-text small">{error}</p> : null}
      <div className="manual-actions">
        <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
          {submitLabel}
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onDone} disabled={busy}>
          {t("Cancel")}
        </button>
      </div>
    </form>
  );
}

/** "Add manual line" button and form, for the Bill page. */
export function AddManualLine() {
  const t = useT();
  const [open, setOpen] = useState(false);
  return open ? (
    <div className="manual-add card">
      <header className="card-head">
        <h2>{t("Add a manual line")}</h2>
        <p className="muted small">{t("For work that is not printed on the drawings, such as earthworks or provisional sums. Manual lines are totalled separately.")}</p>
      </header>
      <ManualForm onDone={() => setOpen(false)} submitLabel={t("Add line")} />
    </div>
  ) : (
    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(true)}>
      <Plus size={14} /> {t("Add manual line")}
    </button>
  );
}

/** Inspector for a manual line. */
export function ManualLineEditor({ line }: { line: Line }) {
  const t = useT();
  const lang = useApp((s) => s.lang);
  const pid = useApp((s) => s.activeProjectId);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const remove = async () => {
    if (!confirm(t("Delete this manual line?"))) return;
    try {
      await removeAdjustment(pid, "manual_line", line.id);
    } catch (err: any) {
      setError(err?.message || t("The line was not deleted."));
    }
  };
  return (
    <div className="inspector">
      <section className="insp-desc">
        <span className="tag tag-manual">{t("Manual line")}</span>
        <p className="insp-primary">{lang === "az" ? line.az : line.en}</p>
      </section>
      {editing ? (
        <section className="insp-figures">
          <ManualForm initial={line} onDone={() => setEditing(false)} submitLabel={t("Save")} />
        </section>
      ) : (
        <>
          <section className="insp-figures">
            <div className="figure">
              <span className="figure-label">{t("Quantity")}</span>
              <span className="figure-value num">
                {fmtQty(line.qty, line.unit)} <small>{unitLabel(line.unit, lang)}</small>
              </span>
            </div>
            <div className="figure">
              <span className="figure-label">{t("Rate, AZN per {u}", { u: unitLabel(line.unit, lang) })}</span>
              <span className="figure-value num">{fmtMoney(line.rate)}</span>
            </div>
            <div className="figure">
              <span className="figure-label">{t("Amount, AZN")}</span>
              <span className="figure-value num">{fmtMoney(line.amount)}</span>
            </div>
          </section>
          <section className="insp-sources">
            <h3>{t("Where the number comes from")}</h3>
            <p className="evidence-note">{line.reason || t("No reason given")}</p>
            <p className="muted small">{t("Entered by hand. Not read from the drawings.")}</p>
            <div className="manual-actions">
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(true)}>
                {t("Edit")}
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={remove}>
                <Trash2 size={14} /> {t("Delete")}
              </button>
            </div>
            {error ? <p className="bad-text small">{error}</p> : null}
          </section>
        </>
      )}
    </div>
  );
}
