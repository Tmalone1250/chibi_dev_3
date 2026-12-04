import test from "node:test";
import assert from "node:assert/strict";
import { mergeOhlcvCandles } from "../src/lib/ohlcv-utils.ts";
import type { OhlcvCandle } from "../src/lib/discovery-types.ts";

test("mergeOhlcvCandles updates forming candle in place without duplicating timestamps", () => {
  const existing: OhlcvCandle[] = [
    { timestamp: 1700000000, open: 1.0, high: 1.1, low: 0.9, close: 1.05, volume: 10, state: "CLOSED" },
    { timestamp: 1700000300, open: 1.05, high: 1.12, low: 1.02, close: 1.08, volume: 5, state: "FORMING" },
  ];
  const incoming: OhlcvCandle[] = [
    { timestamp: 1700000300, open: 1.05, high: 1.2, low: 1.02, close: 1.18, volume: 12, state: "CLOSED" },
    { timestamp: 1700000600, open: 1.18, high: 1.22, low: 1.17, close: 1.2, volume: 3, state: "FORMING" },
  ];
  const merged = mergeOhlcvCandles(existing, incoming);
  assert.equal(merged.length, 3);
  assert.deepEqual(
    merged.map((c) => c.timestamp),
    [1700000000, 1700000300, 1700000600],
  );
  assert.equal(merged[1].state, "CLOSED");
  assert.equal(merged[1].close, 1.18);
  assert.equal(merged[2].state, "FORMING");
});

test("mergeOhlcvCandles preserves historical coverage up to maxCandles", () => {
  const existing: OhlcvCandle[] = Array.from({ length: 120 }, (_, i) => ({
    timestamp: 1700000000 + i * 300,
    open: 1,
    high: 1.1,
    low: 0.9,
    close: 1.05,
    volume: 10,
    state: "CLOSED" as const,
  }));
  const incoming: OhlcvCandle[] = [
    { timestamp: 1700000000 + 120 * 300, open: 1.05, high: 1.15, low: 1.0, close: 1.1, volume: 8, state: "FORMING" },
  ];
  const merged = mergeOhlcvCandles(existing, incoming, 120);
  assert.equal(merged.length, 120);
  assert.equal(merged[0].timestamp, 1700000300);
  assert.equal(merged[119].timestamp, 1700000000 + 120 * 300);
});
