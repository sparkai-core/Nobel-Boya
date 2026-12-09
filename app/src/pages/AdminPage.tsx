import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import { Copy, KeyRound, RefreshCw, UserPlus } from "lucide-react";
import { PageHead } from "../components/Shell";
import { Segmented } from "../components/ui";
import {
  createAccount,
  fetchAccounts,
  fetchUsage,
  resetAccountPassword,
  setAccountDisabled,
  type AccountPlaces,
  type AdminUser,
  type UsageSummary,
} from "../lib/api";
import { useT } from "../lib/i18n";
import { useApp } from "../lib/store";

const KIND_LABEL: Record<string, string> = {
  login: "Signed in",
  login_failed: "Sign-in failed",
  project_created: "Created a project",
  files_added: "Added drawings",
  takeoff_failed: "Drawings could not be read",
  project_opened: "Opened a project",
  project_deleted: "Deleted a project",
  rates_uploaded: "Uploaded rates",
  rate_edited: "Edited a rate",
  comparison_uploaded: "Compared a client bill",
  export: "Exported Excel",
  print: "Printed or saved PDF",
  adjustment: "Changed the bill",
  markups_changed: "Changed mark-ups",
  version_issued: "Issued a version",
};

function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00Z` : iso);
  if (Number.isNaN(d.getTime())) return iso;
  const days = Math.floor((Date.now() - d.getTime()) / 86_400_000);
  const stamp = iso.length === 10 ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  if (days <= 0) return `${stamp}`;
  return `${stamp} (${days} d)`;
}

type Credentials = { name: string; email: string; password: string };

function TeamAccounts({ onChanged }: { onChanged: () => void }) {
  const t = useT();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [places, setPlaces] = useState<AccountPlaces>({ limit: 0, used: 0 });
  const [form, setForm] = useState({ name: "", email: "", password: "" });
  const [issued, setIssued] = useState<Credentials | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  const load = useCallback(() => {
    fetchAccounts()
      .then((r) => {
        setUsers(r.users);
        setPlaces({ limit: r.limit, used: r.used });
      })
      .catch((err) => setError(err?.message || t("Could not load accounts")));
  }, [t]);

  useEffect(load, [load]);

  const run = async (job: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await job();
      load();
      onChanged();
    } catch (err) {
      setError((err as Error)?.message || t("Something went wrong"));
    } finally {
      setBusy(false);
    }
  };

  const full = places.limit > 0 && places.used >= places.limit;

  const create = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      const r = await createAccount({ email: form.email.trim(), name: form.name.trim(), password: form.password || undefined });
      setIssued({ name: r.user.name, email: r.user.email, password: r.password ?? form.password });
      setCopied(false);
      setForm({ name: "", email: "", password: "" });
    });
  };

  const newPassword = (u: AdminUser) => {
    if (!window.confirm(t("Give {name} a new password? The old one stops working.", { name: u.name }))) return;
    run(async () => {
      const r = await resetAccountPassword(u.id);
      if (r.password) {
        setIssued({ name: u.name, email: u.email, password: r.password });
        setCopied(false);
      }
    });
  };

  const toggle = (u: AdminUser) => {
    if (!u.disabled && !window.confirm(t("Disable {name}? They are signed out and cannot sign in until enabled again. Their projects are kept.", { name: u.name }))) return;
    run(async () => {
      await setAccountDisabled(u.id, !u.disabled);
    });
  };

  const copy = () => {
    if (!issued) return;
    navigator.clipboard
      ?.writeText(`${issued.email}\n${issued.password}`)
      .then(() => setCopied(true))
      .catch(() => setCopied(false));
  };

  return (
    <section className="card">
      <header className="card-head">
        <h2>{t("Team accounts")}</h2>
        <span className="muted small">
          {places.limit
            ? t("{used} of {limit} account places used. Admins do not take a place; disabling an account frees one.", { used: places.used, limit: places.limit })
            : t("{used} active accounts", { used: places.used })}
        </span>
      </header>

      {issued ? (
        <div className="notice admin-issued" role="status">
          <div>
            <strong>{t("Give these to {name} privately. The password is shown only now.", { name: issued.name })}</strong>
            <div className="admin-cred">
              <span className="muted small">{t("Email")}</span> <code>{issued.email}</code>
              <span className="muted small">{t("Password")}</span> <code>{issued.password}</code>
            </div>
          </div>
          <div className="admin-issued-actions">
            <button type="button" className="btn btn-ghost" onClick={copy}>
              <Copy size={15} /> {copied ? t("Copied") : t("Copy")}
            </button>
            <button type="button" className="btn btn-ghost" onClick={() => setIssued(null)}>
              {t("Done")}
            </button>
          </div>
        </div>
      ) : null}

      <form className="admin-new-account" onSubmit={create} noValidate>
        <label className="field">
          <span>{t("Name")}</span>
          <input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} disabled={full} />
        </label>
        <label className="field">
          <span>{t("Email")}</span>
          <input className="input" type="email" autoComplete="off" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} disabled={full} />
        </label>
        <label className="field">
          <span>{t("Password")}</span>
          <input
            className="input"
            type="text"
            autoComplete="new-password"
            placeholder={t("Leave empty to generate one")}
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
            disabled={full}
          />
        </label>
        <button type="submit" className="btn btn-primary" disabled={busy || full || !form.email.trim()}>
          <UserPlus size={15} /> {t("Create account")}
        </button>
      </form>
      {full ? <p className="muted small">{t("All account places are in use. Disable an account to add someone new.")}</p> : null}
      {error ? <p className="notice notice-bad">{error}</p> : null}

      <div className="scroll">
        <table className="boq admin-table">
          <thead>
            <tr>
              <th scope="col">{t("Account")}</th>
              <th scope="col">{t("Created")}</th>
              <th scope="col">{t("Last sign-in")}</th>
              <th scope="col" className="num">{t("Actions")}</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id} className={u.disabled ? "muted" : ""}>
                <td>
                  <strong>{u.name}</strong>
                  <div className="muted small">
                    {u.email}
                    {u.is_admin ? ` · ${t("admin")}` : ""}
                    {u.disabled ? ` · ${t("disabled")}` : ""}
                  </div>
                </td>
                <td className="small">{when(u.created_at)}</td>
                <td className="small">{when(u.last_login_at)}</td>
                <td className="num">
                  <div className="admin-row-actions">
                    <button type="button" className="btn btn-ghost" onClick={() => newPassword(u)} disabled={busy}>
                      <KeyRound size={15} /> {t("New password")}
                    </button>
                    {u.is_admin ? null : (
                      <button type="button" className="btn btn-ghost" onClick={() => toggle(u)} disabled={busy || (u.disabled && full)}>
                        {u.disabled ? t("Enable") : t("Disable")}
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function AdminPage() {
  const t = useT();
  const isAdmin = useApp((s) => s.isAdmin);
  const [days, setDays] = useState<"7" | "30" | "90">("30");
  const [data, setData] = useState<UsageSummary | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError("");
    fetchUsage(Number(days))
      .then(setData)
      .catch((err) => setError(err?.message || t("Could not load usage")))
      .finally(() => setLoading(false));
  }, [days, t]);

  useEffect(() => {
    if (isAdmin) load();
  }, [isAdmin, load]);

  if (!isAdmin) return <Navigate to="/projects" replace />;

  const maxReq = Math.max(1, ...(data?.daily.map((d) => d.active_users) ?? [1]));

  return (
    <div className="page admin">
      <PageHead
        title={t("Usage")}
        lead={t("Who signs in and what they do. Counted on the server for every account; drawing contents are not shown here.")}
        actions={
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <Segmented<"7" | "30" | "90">
              label={t("Period")}
              value={days}
              onChange={setDays}
              options={[
                { value: "7", label: t("7 days") },
                { value: "30", label: t("30 days") },
                { value: "90", label: t("90 days") },
              ]}
            />
            <button type="button" className="btn btn-ghost" onClick={load} disabled={loading}>
              <RefreshCw size={15} /> {t("Refresh")}
            </button>
          </div>
        }
      />
      {error ? <p className="notice notice-bad">{error}</p> : null}
      <TeamAccounts onChanged={load} />
      {data ? (
        <>
          <section className="admin-totals">
            {[
              { k: t("Accounts"), v: data.totals.accounts },
              { k: t("Active in 7 days"), v: data.totals.active_7d },
              { k: t("Active in {n} days", { n: data.days }), v: data.totals.active_30d },
              { k: t("Projects"), v: data.totals.projects },
              { k: t("Pages read"), v: data.totals.pages_processed },
              { k: t("Exports in {n} days", { n: data.days }), v: data.totals.exports_30d },
            ].map((x) => (
              <div key={x.k} className="card admin-stat">
                <span className="figure-label">{x.k}</span>
                <strong className="num-inline">{x.v}</strong>
              </div>
            ))}
          </section>

          <section className="card admin-chart">
            <header className="card-head">
              <h2>{t("Active accounts per day")}</h2>
              <span className="muted small">{t("Bars: accounts that used the platform that day. Hover for details.")}</span>
            </header>
            <div className="admin-bars" role="img" aria-label={t("Active accounts per day")}>
              {data.daily.map((d) => (
                <div
                  key={d.day}
                  className="admin-bar"
                  title={t("{d}: {u} active, {l} sign-ins, {up} uploads, {e} exports, {r} requests", {
                    d: d.day,
                    u: d.active_users,
                    l: d.logins,
                    up: d.uploads,
                    e: d.exports,
                    r: d.requests,
                  })}
                >
                  <span style={{ height: `${(d.active_users / maxReq) * 100}%` }} />
                </div>
              ))}
            </div>
            <div className="admin-bars-axis muted small">
              <span>{data.daily[0]?.day}</span>
              <span>{data.daily[data.daily.length - 1]?.day}</span>
            </div>
          </section>

          <section className="card">
            <header className="card-head">
              <h2>{t("Accounts")}</h2>
              <span className="muted small">{t("Activity of every account in the chosen period.")}</span>
            </header>
            <div className="scroll">
              <table className="boq admin-table">
                <thead>
                  <tr>
                    <th scope="col">{t("Account")}</th>
                    <th scope="col">{t("Last sign-in")}</th>
                    <th scope="col">{t("Last activity")}</th>
                    <th scope="col" className="num">{t("Sign-ins 7 / {n} d", { n: data.days })}</th>
                    <th scope="col" className="num">{t("Active days 7 / {n} d", { n: data.days })}</th>
                    <th scope="col" className="num">{t("Projects")}</th>
                    <th scope="col" className="num">{t("Pages read")}</th>
                    <th scope="col" className="num">{t("Uploads")}</th>
                    <th scope="col" className="num">{t("Edits")}</th>
                    <th scope="col" className="num">{t("Exports")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.accounts.map((a) => (
                    <tr key={a.id} className={a.disabled ? "muted" : ""}>
                      <td>
                        <strong>{a.name}</strong>
                        <div className="muted small">
                          {a.email}
                          {a.is_admin ? ` · ${t("admin")}` : ""}
                          {a.disabled ? ` · ${t("disabled")}` : ""}
                        </div>
                      </td>
                      <td className="small">{when(a.last_login_at)}</td>
                      <td className="small">{when(a.last_activity)}</td>
                      <td className="num">{a.logins_7d} / {a.logins_30d}</td>
                      <td className="num">{a.active_days_7d} / {a.active_days_30d}</td>
                      <td className="num">{a.projects}</td>
                      <td className="num">{a.pages_processed}</td>
                      <td className="num">{a.uploads_30d}</td>
                      <td className="num">{a.edits_30d}</td>
                      <td className="num">{a.exports_30d}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card">
            <header className="card-head">
              <h2>{t("Latest events")}</h2>
            </header>
            {data.recent.length ? (
              <ul className="admin-events">
                {data.recent.map((e, i) => (
                  <li key={i}>
                    <span className="muted small num-inline">{when(e.at)}</span>
                    <span className="truncate">{e.email ?? t("unknown account")}</span>
                    <span>{t(KIND_LABEL[e.kind] ?? e.kind)}</span>
                    <span className="muted small truncate">
                      {e.project ?? ""}
                      {e.meta?.pages ? ` · ${t("{n} pages", { n: e.meta.pages })}` : ""}
                      {e.meta?.seconds ? ` · ${e.meta.seconds} s` : ""}
                      {e.meta?.reason === "disabled" ? ` · ${t("account disabled")}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted small">{t("Nothing has happened yet.")}</p>
            )}
          </section>
        </>
      ) : loading ? (
        <p className="muted">{t("Loading…")}</p>
      ) : null}
    </div>
  );
}
