import { useMemo } from "react";
import { data, itemById } from "../data";
import type { Check, Item, Method } from "../data/types";
import { useApp } from "./store";
import {
  adjustmentMaps,
  checksByItemMap,
  computeEstimate,
  effectiveQtyDec,
  toNum,
  type Adjustment,
  type EstInput,
  type EstLine,
  type EstResult,
  type MarkupRow,
} from "./estimate";

export type LineMethod = Method | "manual";

export type Line = {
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
  items: Item[];
  method: Method;
  adjusted: "override" | "fix" | "count" | null;
  count: number | null;
  /** Sheets the quantity is printed on; more than one means identical lines were merged. */
  sheets: string[];
  checks: Check[];
  manual: boolean;
  reason?: string;
};

export type SectionBlock = { id: string; code: string; az: string; en: string; lines: Line[]; total: number };
export type BuildingBlock = { id: string; code: string; az: string; en: string; short: string; sections: SectionBlock[]; total: number };

export type ChainStep = { key: string; label: string; rate: number | null; baseKind?: string; base: number; amount: number; running: number };

export type Boq = {
  buildings: BuildingBlock[];
  lines: Line[];
  lineByItem: Map<string, Line>;
  /** Measured works: the lines read from the drawings. */
  works: number;
  manual: { lines: Line[]; total: number };
  /** Measured works plus manual lines, the base of the mark-ups. */
  subtotal: number;
  chain: ChainStep[];
  total: number;
  unpriced: number;
  methodValue: Record<Method, number>;
  methodCount: Record<Method, number>;
};

export function getChecksByItem(): Map<string, Check[]> {
  return checksByItemMap(data.checks || []) as Map<string, Check[]>;
}

/** Effective quantity of one drawing item under the saved adjustments. */
export function effectiveQty(item: Item, adjustments: Adjustment[]) {
  const e = effectiveQtyDec(item, adjustmentMaps(adjustments), checksByItemMap(data.checks || []));
  return { value: toNum(e.value), adjusted: e.how };
}

export function estimateInput(): EstInput {
  return {
    buildings: data.buildings || [],
    sections: data.sections || [],
    items: data.items || [],
    rates: (data.rates || {}) as EstInput["rates"],
    checks: (data.checks || []) as EstInput["checks"],
    lineGroups: data.lineGroups || {},
  };
}

/** Turn a calculation result (from this browser or a saved version) into the bill shown on the pages. */
export function toBoq(res: EstResult): Boq {
  const checkById = new Map((data.checks || []).map((c) => [c.id, c]));
  const lineByItem = new Map<string, Line>();
  const conv = (l: EstLine): Line => {
    const line: Line = {
      ...l,
      items: l.itemIds.map((id) => itemById.get(id)).filter(Boolean) as Item[],
      checks: l.checkIds.map((id) => checkById.get(id)).filter(Boolean) as Check[],
      method: l.method as Method,
    };
    for (const id of l.itemIds) lineByItem.set(id, line);
    return line;
  };
  const byId = new Map<string, Line>();
  const lines = res.lines.map((l) => {
    const c = conv(l);
    byId.set(c.id + "@" + c.code, c);
    return c;
  });
  const buildings: BuildingBlock[] = res.buildings.map((b) => ({
    ...b,
    sections: b.sections.map((s) => ({ ...s, lines: s.lines.map((l) => byId.get(l.id + "@" + l.code) ?? conv(l)) })),
  }));
  const manualLines = res.manual.lines.map(conv);
  return {
    buildings,
    lines,
    lineByItem,
    works: res.works,
    manual: { lines: manualLines, total: res.manual.total },
    subtotal: res.subtotal,
    chain: res.chain,
    total: res.total,
    unpriced: res.unpriced,
    methodValue: res.methodValue as Record<Method, number>,
    methodCount: res.methodCount as Record<Method, number>,
  };
}

export function buildBoq(rates: Record<string, number>, markups: MarkupRow[], adjustments: Adjustment[]): Boq {
  return toBoq(computeEstimate(estimateInput(), adjustments, markups, rates));
}

export function useBoq() {
  const rates = useApp((s) => s.rates);
  const adjustments = useApp((s) => s.estimate.adjustments);
  const markups = useApp((s) => s.estimate.markups);
  const projectRev = useApp((s) => s.projectRev);
  return useMemo(() => buildBoq(rates, markups, adjustments), [rates, markups, adjustments, projectRev]);
}

/** The server's total for the saved inputs, when the browser's own calculation disagrees with it. */
export function useServerMismatch(boq: Boq): number | null {
  const totals = useApp((s) => s.estimate.serverTotals);
  const rates = useApp((s) => s.rates);
  if (!totals || Object.keys(rates).length) return null;
  return Math.abs(totals.total - boq.total) >= 0.005 ? totals.total : null;
}
