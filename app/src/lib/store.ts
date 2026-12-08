import { create } from "zustand";
import { persist } from "zustand/middleware";
import { data, setActiveDataset, setSheetToken } from "../data";
import { DEFAULT_MARKUPS, type Adjustment, type MarkupRow } from "./estimate";

export type Session = {
  token: string;
  expires_at: number;
  user: { id: string; email: string; name: string; role: string; is_admin?: boolean };
};

export type ServerTotals = { works: number; manual: number; subtotal: number; total: number; unpriced: number };

/** Saved estimate inputs of the open project: adjustments and mark-ups come from the server. */
export type EstimateState = {
  projectId: string;
  adjustments: Adjustment[];
  markups: MarkupRow[];
  markupsCustom: boolean;
  serverTotals: ServerTotals | null;
};

const emptyEstimate = (projectId = ""): EstimateState => ({
  projectId,
  adjustments: [],
  markups: DEFAULT_MARKUPS.map((m) => ({ ...m })),
  markupsCustom: false,
  serverTotals: null,
});

type State = {
  lang: "az" | "en";
  user: string | null;
  userEmail: string;
  isAdmin: boolean;
  token: string | null;
  tokenExpires: number;
  activeProjectId: string;
  activeProjectTitle: string;
  /** Project whose dataset is loaded in this tab (not persisted: a refresh loads it again). */
  datasetProjectId: string;
  projectRev: number;
  generated: boolean;
  /** Rates being edited before the server confirms them (key to rate). */
  rates: Record<string, number>;
  estimate: EstimateState;
  /** Edits of the read-only demo (no server), kept in this browser per project. */
  demoEstimates: Record<string, EstimateState>;
  setLang: (l: "az" | "en") => void;
  signIn: (session: Session) => void;
  signOut: () => void;
  setActiveProject: (id: string, dataset?: any, server?: ServerProject) => void;
  applyServerState: (projectId: string, s: Partial<ServerEstimate>) => void;
  setLocalEstimate: (projectId: string, change: (e: EstimateState) => EstimateState) => void;
  bumpProjectRev: () => void;
  setGenerated: (v: boolean) => void;
  setRate: (key: string, value: number | null) => void;
  setFullRates: (rates: Record<string, number>) => void;
  addRateItem: (key: string, item: any) => void;
  mergeServerRates: (rates: Record<string, any>) => void;
};

export type ServerEstimate = { adjustments: Adjustment[]; markups: MarkupRow[]; markups_custom: boolean; totals: ServerTotals | null };
export type ServerProject = Partial<ServerEstimate> & { sheet_token?: string | null };

export const useApp = create<State>()(
  persist(
    (set, get) => ({
      lang: "en",
      user: null,
      userEmail: "",
      isAdmin: false,
      token: null,
      tokenExpires: 0,
      activeProjectId: "",
      activeProjectTitle: "",
      datasetProjectId: "",
      projectRev: 0,
      generated: true,
      rates: {},
      estimate: emptyEstimate(),
      demoEstimates: {},
      setLang: (lang) => set({ lang }),
      signIn: (session) => {
        const email = session.user.email.toLowerCase();
        const sameUser = get().userEmail === email;
        set((s) => ({
          user: session.user.name || email,
          userEmail: email,
          isAdmin: !!session.user.is_admin,
          token: session.token,
          tokenExpires: session.expires_at,
          // a different account never inherits the previous account's open project or edits
          ...(sameUser ? {} : { activeProjectId: "", activeProjectTitle: "", datasetProjectId: "", rates: {}, estimate: emptyEstimate(), demoEstimates: {} }),
          projectRev: s.projectRev + 1,
        }));
      },
      signOut: () => {
        setSheetToken(null);
        set({
          user: null,
          userEmail: "",
          isAdmin: false,
          token: null,
          tokenExpires: 0,
          activeProjectId: "",
          activeProjectTitle: "",
          datasetProjectId: "",
          rates: {},
          estimate: emptyEstimate(),
          projectRev: get().projectRev + 1,
        });
      },
      setActiveProject: (activeProjectId, dataset, server) => {
        if (dataset) setActiveDataset(dataset);
        if (server && "sheet_token" in server) setSheetToken(server.sheet_token ?? null);
        set((s) => {
          const keep = s.estimate.projectId === activeProjectId;
          const local = s.demoEstimates[activeProjectId];
          const estimate: EstimateState = server?.adjustments
            ? {
                projectId: activeProjectId,
                adjustments: server.adjustments,
                markups: server.markups ?? DEFAULT_MARKUPS,
                markupsCustom: !!server.markups_custom,
                serverTotals: server.totals ?? null,
              }
            : local ?? (keep ? s.estimate : emptyEstimate(activeProjectId));
          return {
            activeProjectId,
            ...(dataset ? { activeProjectTitle: dataset.project?.name || activeProjectId, rates: {}, datasetProjectId: activeProjectId } : {}),
            ...(!activeProjectId ? { activeProjectTitle: "", datasetProjectId: "" } : {}),
            estimate,
            projectRev: s.projectRev + 1,
          };
        });
      },
      applyServerState: (projectId, srv) =>
        set((s) => {
          if (s.activeProjectId !== projectId) return {};
          return {
            estimate: {
              projectId,
              adjustments: srv.adjustments ?? s.estimate.adjustments,
              markups: srv.markups ?? s.estimate.markups,
              markupsCustom: srv.markups_custom ?? s.estimate.markupsCustom,
              serverTotals: srv.totals ?? s.estimate.serverTotals,
            },
            projectRev: s.projectRev + 1,
          };
        }),
      setLocalEstimate: (projectId, change) =>
        set((s) => {
          const next = { ...change(s.estimate.projectId === projectId ? s.estimate : emptyEstimate(projectId)), projectId, serverTotals: null };
          return { estimate: next, demoEstimates: { ...s.demoEstimates, [projectId]: next }, projectRev: s.projectRev + 1 };
        }),
      bumpProjectRev: () => set((s) => ({ projectRev: s.projectRev + 1 })),
      setGenerated: (generated) => set({ generated }),
      setRate: (key, value) =>
        set((s) => {
          const rates = { ...s.rates };
          if (value == null) delete rates[key];
          else rates[key] = value;
          return { rates };
        }),
      setFullRates: (newRates) =>
        set((s) => ({
          rates: { ...s.rates, ...newRates },
          projectRev: s.projectRev + 1,
        })),
      addRateItem: (key, item) => {
        if (!data.rates) (data as any).rates = {};
        data.rates[key] = item;
        set((s) => ({
          rates: { ...s.rates, [key]: item.rate },
          projectRev: s.projectRev + 1,
        }));
      },
      mergeServerRates: (serverRates) => {
        // the server copy is the saved library; replace it and drop local overrides for the same keys
        (data as any).rates = { ...(data.rates || {}), ...serverRates };
        set((s) => {
          const rates = { ...s.rates };
          for (const k of Object.keys(serverRates)) delete rates[k];
          return { rates, projectRev: s.projectRev + 1 };
        });
      },
    }),
    {
      name: "nobel.boq.v2",
      version: 3,
      migrate: (persisted: any, version) => {
        if (!persisted || version >= 3) return persisted;
        // v2 kept quantity overrides, accepted corrections and mark-ups in the browser only
        const pid = persisted.activeProjectId || "";
        const adjustments: Adjustment[] = [];
        for (const [target, o] of Object.entries<any>(persisted.qty || {}))
          adjustments.push({ kind: "qty_override", target, value: { qty: o.qty }, reason: o.reason || "Edited by reviewer" });
        for (const [target, on] of Object.entries<any>(persisted.fixes || {})) if (on) adjustments.push({ kind: "fix_accepted", target, value: {} });
        const m = persisted.markups;
        const markups: MarkupRow[] = m
          ? DEFAULT_MARKUPS.map((d) => ({ ...d, rate: typeof m[d.key] === "number" ? m[d.key] : d.rate }))
          : DEFAULT_MARKUPS.map((d) => ({ ...d }));
        const custom = markups.some((x, i) => x.rate !== DEFAULT_MARKUPS[i]!.rate);
        const { qty: _q, fixes: _f, markups: _m, rates: _r, ...rest } = persisted;
        return {
          ...rest,
          demoEstimates: pid && (adjustments.length || custom)
            ? { [pid]: { projectId: pid, adjustments, markups, markupsCustom: custom, serverTotals: null } }
            : {},
        };
      },
      partialize: (s) => ({
        lang: s.lang,
        user: s.user,
        userEmail: s.userEmail,
        isAdmin: s.isAdmin,
        token: s.token,
        tokenExpires: s.tokenExpires,
        activeProjectId: s.activeProjectId,
        activeProjectTitle: s.activeProjectTitle,
        generated: s.generated,
        demoEstimates: s.demoEstimates,
      }),
    },
  ),
);
