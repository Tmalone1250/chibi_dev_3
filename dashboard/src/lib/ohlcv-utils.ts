import type { OhlcvCandle } from "./discovery-types";

/**
 * Merge incoming OHLCV candles into an existing series by Unix timestamp.
 * Replaces any updated forming or rolled-over candle without duplicating timestamps
 * and preserves historical coverage up to `maxCandles`.
 */
export function mergeOhlcvCandles(
  existing: OhlcvCandle[],
  incoming: OhlcvCandle[],
  maxCandles = 120,
): OhlcvCandle[] {
  if (incoming.length === 0) return existing;
  const byTs = new Map<number, OhlcvCandle>();
  for (const c of existing) {
    byTs.set(Math.trunc(c.timestamp), c);
  }
  for (const c of incoming) {
    byTs.set(Math.trunc(c.timestamp), c);
  }
  const merged = Array.from(byTs.values()).sort((a, b) => a.timestamp - b.timestamp);
  if (merged.length > maxCandles) {
    return merged.slice(merged.length - maxCandles);
  }
  return merged;
}
