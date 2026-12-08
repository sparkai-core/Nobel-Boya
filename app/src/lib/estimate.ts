/**
 * Bill of quantities calculation, the browser copy of server/estimate.py.
 *
 * Exact decimals (BigInt digits and a scale) built from the shortest text form of each number;
 * every rounding is half away from zero. server/tests/fixtures/estimate_cases.json holds cases
 * computed by the server, and estimate.test.ts checks this file gives the same result to the cent.
 */

export type AdjustmentKind = "qty_override" | "count" | "fix_accepted" | "manual_line";

export type Adjustment = {
  kind: AdjustmentKind;
  target: string;
  value: Record<string, any>;
  reason?: string;
  user?: string;
  updated_at?: string;
};

export type MarkupRow = { key: string; label: string; rate: number; base: "running" | "works" };

export const DEFAULT_MARKUPS: MarkupRow[] = [
  { key: "overheads", label: "Overheads", rate: 0.08, base: "running" },
  { key: "profit", label: "Profit", rate: 0.06, base: "running" },
  { key: "contingency", label: "Contingency", rate: 0.05, base: "running" },
  { key: "vat", label: "VAT", rate: 0.18, base: "running" },
];

// ------------------------------------------------------------------ exact decimals

export type Dec = { n: bigint; s: number };

const ZERO: Dec = { n: 0n, s: 0 };
const NUM_RE = /^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/;

export function dec(v: unknown): Dec {
  if (v == null || v === "" || typeof v === "boolean") return ZERO;
  let str: string;
  if (typeof v === "number") {
    if (!Number.isFinite(v)) return ZERO;
    str = String(v);
  } else if (typeof v === "bigint") {
    return { n: v, s: 0 };
  } else {
    str = String(v).trim();
  }
  const m = NUM_RE.exec(str);
  if (!m || (!m[2] && !m[3])) return ZERO;
  const frac = m[3] ?? "";
  const digits = (m[2] || "") + frac || "0";
  const scale = frac.length - Number(m[4] ?? 0);
  let n = BigInt(digits);
  let s = scale;
  if (s < 0) {
    n *= 10n ** BigInt(-s);
    s = 0;
  }
  return { n: m[1] === "-" ? -n : n, s };
}

function rescale(a: Dec, s: number): bigint {
  return a.s === s ? a.n : a.n * 10n ** BigInt(s - a.s);
}

export function add(a: Dec, b: Dec): Dec {
  const s = Math.max(a.s, b.s);
  return { n: rescale(a, s) + rescale(b, s), s };
}

export function mul(a: Dec, b: Dec): Dec {
  return { n: a.n * b.n, s: a.s + b.s };
}

export function isZero(a: Dec): boolean {
  return a.n === 0n;
}

/** Round to `places` decimals, ties away from zero (Python ROUND_HALF_UP). */
export function round(a: Dec, places: number): Dec {
  if (a.s <= places) return { n: rescale(a, places), s: places };
  const f = 10n ** BigInt(a.s - places);
  let q = a.n / f;
  const r = a.n % f;
  const absR = r < 0n ? -r : r;
  if (absR * 2n >= f) q += a.n < 0n ? -1n : 1n;
  return { n: q, s: places };
}

export function toStr(a: Dec): string {
  const neg = a.n < 0n;
  let digits = (neg ? -a.n : a.n).toString();
  if (a.s > 0) {
    digits = digits.padStart(a.s + 1, "0");
    digits = `${digits.slice(0, -a.s)}.${digits.slice(-a.s)}`;
  }
  return (neg ? "-" : "") + digits;
}

export function toNum(a: Dec): number {
  return Number(toStr(a));
}

const sumDec = (list: Dec[]) => list.reduce(add, ZERO);

// ------------------------------------------------------------------ inputs and result

export type EstItem = {
  id: string;
  building: string;
  section: string;
  az?: string;
  en?: string;
  unit: string;
  qty: number;
  rate: string;
  method: string;
  line?: string | null;
  src?: { sheet: string; role?: string | null }[];
};

export type EstCheck = { id: string; items?: string[]; fix?: { item: string; qty: number } | null };

export type EstInput = {
  buildings: { id: string; az?: string; en?: string; short?: string }[];
  sections: { id: string; az?: string; en?: string }[];
  items: EstItem[];
  rates: Record<string, { rate?: number } | number | undefined>;
  checks: EstCheck[];
  lineGroups?: Record<string, { az: string; en: string }>;
};

export type EstLine = {
  id: string;
  code: string;
  building: string;
  section: string;
  az: string;
  en: string;
  unit: string;
  qty: number;
  printedQty: number;
  rateKey: string;
  rate: number;
  sampleRate: number;
  amount: number;
  itemIds: string[];
  method: string;
  adjusted: "override" | "fix" | "count" | null;
  count: number | null;
  sheets: string[];
  checkIds: string[];
  manual: boolean;
  reason?: string;
};

export type EstSection = { id: string; code: string; az: string; en: string; lines: EstLine[]; total: number };
export type EstBuilding = { id: string; code: string; az: string; en: string; short: string; sections: EstSection[]; total: number };
export type EstChainStep = { key: string; label: string; rate: number | null; baseKind?: string; base: number; amount: number; running: number };

export type EstResult = {
  buildings: EstBuilding[];
  lines: EstLine[];
  manual: { lines: EstLine[]; total: number };
  works: number;
  subtotal: number;
  chain: EstChainStep[];
  total: number;
  unpriced: number;
  methodValue: Record<string, number>;
  methodCount: Record<string, number>;
};

export function adjustmentMaps(adjustments: Adjustment[]) {
  const overrides = new Map<string, Record<string, any>>();
  const counts = new Map<string, Dec>();
  const fixes = new Set<string>();
  const manual: (Record<string, any> & { id: string; reason: string })[] = [];
  for (const a of adjustments || []) {
    const v = a.value || {};
    if (a.kind === "qty_override") overrides.set(a.target, v);
    else if (a.kind === "count") counts.set(a.target, dec(v.count));
    else if (a.kind === "fix_accepted") fixes.add(a.target);
    else if (a.kind === "manual_line") manual.push({ ...v, id: a.target, reason: a.reason || "" });
  }
  return { overrides, counts, fixes, manual };
}

export function checksByItemMap(checks: EstCheck[]) {
  const map = new Map<string, EstCheck[]>();
  for (const c of checks || []) for (const id of c.items || []) map.set(id, [...(map.get(id) ?? []), c]);
  return map;
}

type Maps = ReturnType<typeof adjustmentMaps>;

export function effectiveQtyDec(item: EstItem, maps: Maps, cmap: Map<string, EstCheck[]>): { value: Dec; how: EstLine["adjusted"] } {
  const ov = maps.overrides.get(item.id);
  if (ov) return { value: dec(ov.qty), how: "override" };
  for (const c of cmap.get(item.id) ?? []) {
    if (c.fix && c.fix.item === item.id && maps.fixes.has(c.id)) return { value: dec(c.fix.qty), how: "fix" };
  }
  const cnt = maps.counts.get(item.id);
  if (cnt) return { value: mul(dec(item.qty), cnt), how: "count" };
  return { value: dec(item.qty), how: null };
}

function rateOf(rates: EstInput["rates"], key: string): Dec {
  const r = rates?.[key];
  if (r != null && typeof r === "object") return dec((r as { rate?: number }).rate);
  return dec(r);
}

export function computeEstimate(
  ds: EstInput,
  adjustments: Adjustment[] = [],
  markups: MarkupRow[] = DEFAULT_MARKUPS,
  rateOverrides: Record<string, number> = {},
): EstResult {
  const maps = adjustmentMaps(adjustments);
  const cmap = checksByItemMap(ds.checks || []);
  const sections = ds.sections || [];
  const sectionOrder = new Map(sections.map((s, i) => [s.id, i]));
  const sectionById = new Map(sections.map((s) => [s.id, s]));
  const lineGroups = ds.lineGroups || {};
  const items = ds.items || [];

  const methodValue: Record<string, Dec> = { schedule: ZERO, image: ZERO, derived: ZERO, manual: ZERO };
  const methodCount: Record<string, number> = { schedule: 0, image: 0, derived: 0, manual: 0 };
  const buildings: EstBuilding[] = [];
  const lines: EstLine[] = [];
  const buildingTotals: Dec[] = [];
  let unpriced = 0;

  const rateFor = (key: string) => {
    const sample = rateOf(ds.rates, key);
    const ov = rateOverrides[key];
    return { rate: ov != null ? dec(ov) : sample, sample };
  };

  for (const b of ds.buildings || []) {
    const bItems = items.filter((i) => i.building === b.id);
    const bySection = new Map<string, EstItem[]>();
    for (const it of bItems) {
      const sid = it.section || "other";
      bySection.set(sid, [...(bySection.get(sid) ?? []), it]);
    }
    const secIds = [...bySection.keys()].sort((a, z) => (sectionOrder.get(a) ?? 0) - (sectionOrder.get(z) ?? 0));
    const bCode = String(buildings.length + 1);
    const secs: EstSection[] = [];
    const secTotals: Dec[] = [];
    secIds.forEach((sid, si) => {
      const sec = sectionById.get(sid) || { id: sid, az: sid, en: sid };
      const sCode = `${bCode}.${si + 1}`;
      const groups: EstItem[][] = [];
      const seen = new Map<string, EstItem[]>();
      for (const it of bySection.get(sid)!) {
        if (it.line) {
          const g = seen.get(it.line);
          if (g) g.push(it);
          else {
            const ng = [it];
            seen.set(it.line, ng);
            groups.push(ng);
          }
        } else groups.push([it]);
      }
      const secLines: EstLine[] = [];
      const lineAmounts: Dec[] = [];
      groups.forEach((group, li) => {
        const first = group[0]!;
        const desc = (first.line && lineGroups[first.line]) || { az: first.az || first.en || "", en: first.en || first.az || "" };
        let q = ZERO;
        let printed = ZERO;
        let adjusted: EstLine["adjusted"] = null;
        let countVal: Dec | null = null;
        for (const it of group) {
          const e = effectiveQtyDec(it, maps, cmap);
          q = add(q, e.value);
          printed = add(printed, dec(it.qty));
          if (e.how) adjusted = adjusted === "override" ? "override" : e.how;
          if (e.how === "count") countVal = maps.counts.get(it.id)!;
        }
        const rateKey = first.rate || "";
        const { rate, sample } = rateFor(rateKey);
        const methods = new Set(group.map((g) => g.method));
        const method = methods.size === 1 ? first.method : methods.has("image") ? "image" : "derived";
        const amount = round(mul(q, rate), 2);
        const sheets: string[] = [];
        for (const it of group)
          for (const s of it.src || []) if (s.sheet && !sheets.includes(s.sheet) && (s.role == null || s.role === "repeat")) sheets.push(s.sheet);
        const checkIds: string[] = [];
        for (const it of group) for (const c of cmap.get(it.id) ?? []) if (!checkIds.includes(c.id)) checkIds.push(c.id);
        if (isZero(rate)) unpriced += 1;
        const line: EstLine = {
          id: first.line || first.id,
          code: `${sCode}.${li + 1}`,
          building: b.id,
          section: sid,
          az: desc.az || "",
          en: desc.en || "",
          unit: first.unit || "",
          qty: toNum(round(q, 3)),
          printedQty: toNum(round(printed, 3)),
          rateKey,
          rate: toNum(rate),
          sampleRate: toNum(sample),
          amount: toNum(amount),
          itemIds: group.map((g) => g.id),
          method,
          adjusted,
          count: countVal ? toNum(countVal) : null,
          sheets,
          checkIds,
          manual: false,
        };
        const mk = method in methodValue ? method : "derived";
        methodValue[mk] = add(methodValue[mk]!, amount);
        methodCount[mk] = (methodCount[mk] ?? 0) + 1;
        lines.push(line);
        secLines.push(line);
        lineAmounts.push(amount);
      });
      const secTotal = sumDec(lineAmounts);
      secTotals.push(secTotal);
      secs.push({ id: sid, code: sCode, az: sec.az ?? sid, en: sec.en ?? sid, lines: secLines, total: toNum(secTotal) });
    });
    const bTotal = sumDec(secTotals);
    buildingTotals.push(bTotal);
    buildings.push({ id: b.id, code: bCode, az: b.az ?? "", en: b.en ?? "", short: b.short ?? "", sections: secs, total: toNum(bTotal) });
  }

  const manualLines: EstLine[] = [];
  const manualAmounts: Dec[] = [];
  maps.manual.forEach((m, mi) => {
    const q = dec(m.qty);
    const rate = dec(m.rate);
    const amount = round(mul(q, rate), 2);
    if (isZero(rate)) unpriced += 1;
    manualLines.push({
      id: m.id,
      code: `M.${mi + 1}`,
      building: m.building || "",
      section: m.section || "other",
      az: m.az || m.en || "",
      en: m.en || m.az || "",
      unit: m.unit || "",
      qty: toNum(round(q, 3)),
      printedQty: 0,
      rateKey: "",
      rate: toNum(rate),
      sampleRate: toNum(rate),
      amount: toNum(amount),
      itemIds: [],
      method: "manual",
      adjusted: null,
      count: null,
      sheets: [],
      checkIds: [],
      manual: true,
      reason: m.reason || "",
    });
    manualAmounts.push(amount);
    methodValue.manual = add(methodValue.manual!, amount);
    methodCount.manual = (methodCount.manual ?? 0) + 1;
  });

  const works = sumDec(buildingTotals);
  const manualTotal = sumDec(manualAmounts);
  const subtotal = add(works, manualTotal);
  let running = subtotal;
  const chain: EstChainStep[] = [{ key: "works", label: "Measured works", rate: null, base: toNum(works), amount: toNum(works), running: toNum(works) }];
  if (manualLines.length) {
    chain.push({ key: "manual", label: "Manual lines", rate: null, base: toNum(manualTotal), amount: toNum(manualTotal), running: toNum(subtotal) });
  }
  for (const m of markups) {
    const r = dec(m.rate);
    const base = m.base === "works" ? subtotal : running;
    const amount = round(mul(base, r), 2);
    running = round(add(running, amount), 2);
    chain.push({ key: m.key, label: m.label || m.key, rate: toNum(r), baseKind: m.base || "running", base: toNum(base), amount: toNum(amount), running: toNum(running) });
  }

  return {
    buildings,
    lines,
    manual: { lines: manualLines, total: toNum(manualTotal) },
    works: toNum(works),
    subtotal: toNum(subtotal),
    chain,
    total: toNum(running),
    unpriced,
    methodValue: Object.fromEntries(Object.entries(methodValue).map(([k, v]) => [k, toNum(v)])),
    methodCount,
  };
}
