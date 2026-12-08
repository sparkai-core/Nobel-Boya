import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import qobu from "../data/qobu.json";
import { computeEstimate, dec, mul, round, toStr, type EstInput } from "./estimate";

type Case = {
  input: EstInput & { adjustments: any[]; markups: any[] | null; rateOverrides: Record<string, number> };
  expected: {
    total: number;
    works: number;
    subtotal: number;
    manual: number;
    unpriced: number;
    chain: [string, number, number, number][];
    lines: [string, number, number, number, string | null][];
    buildings: [string, number, number[]][];
  };
};

const cases: Case[] = JSON.parse(readFileSync(new URL("../../../server/tests/fixtures/estimate_cases.json", import.meta.url), "utf-8"));

describe("exact decimals", () => {
  it("parse the shortest text form of a number", () => {
    expect(toStr(dec(0.1))).toBe("0.1");
    expect(toStr(dec(1e21))).toBe("1000000000000000000000");
    expect(toStr(dec(1.5e-7))).toBe("0.00000015");
    expect(toStr(dec("1250.50"))).toBe("1250.50");
    expect(toStr(dec(-2.5))).toBe("-2.5");
  });
  it("round half away from zero", () => {
    expect(toStr(round(dec("15250.125"), 2))).toBe("15250.13");
    expect(toStr(round(dec("2.345"), 2))).toBe("2.35");
    expect(toStr(round(dec("2.344999"), 2))).toBe("2.34");
    expect(toStr(round(dec("-2.345"), 2))).toBe("-2.35");
    expect(toStr(round(mul(dec(554.55), dec(27.5)), 2))).toBe("15250.13");
    expect(toStr(round(dec(7), 2))).toBe("7.00");
  });
});

describe("the bill calculation matches the server", () => {
  it("prices the Qobu reference project exactly", () => {
    const r = computeEstimate(qobu as unknown as EstInput);
    expect(r.lines.find((l) => l.id === "wh-carb")!.amount).toBe(15250.13);
    expect(r.works).toBe(841932.65);
    expect(r.total).toBe(1194203.34);
    expect(r.chain.map((c) => c.running)).toEqual([841932.65, 909287.26, 963844.5, 1012036.73, 1194203.34]);
    expect(r.lines.length).toBe(313);
  });

  it(`gives the same result as server/estimate.py on ${cases.length} shared cases`, () => {
    expect(cases.length).toBe(500);
    cases.forEach((c, i) => {
      const { adjustments, markups, rateOverrides, ...ds } = c.input;
      const r = computeEstimate(ds, adjustments, markups ?? undefined, rateOverrides);
      const got = {
        total: r.total,
        works: r.works,
        subtotal: r.subtotal,
        manual: r.manual.total,
        unpriced: r.unpriced,
        chain: r.chain.map((s) => [s.key, s.base, s.amount, s.running]),
        lines: [...r.lines, ...r.manual.lines].map((l) => [l.code, l.qty, l.rate, l.amount, l.adjusted]),
        buildings: r.buildings.map((b) => [b.code, b.total, b.sections.map((s) => s.total)]),
      };
      expect(got, `case ${i}`).toEqual(c.expected);
    });
  });
});
