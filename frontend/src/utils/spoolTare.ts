/** Smaller differences are scale noise, not a wrong empty-spool weight. */
export const MIN_TARE_CORRECTION_G = 5;

/**
 * How far the measured filament may be from the label weight, as a share of
 * it, for the spool to still pass as full. Wide enough for a cardboard spool
 * (about 140 g) saved with the 250 g default.
 */
export const FULL_SPOOL_TOLERANCE = 0.15;

interface TareInput {
  labelWeight: number | null | undefined;
  weightUsed: number | null | undefined;
  /** Last print from the spool, null for never, undefined when not known. */
  lastUsed?: string | null;
  /** The empty-spool weight in effect now. */
  coreWeight: number;
  /** Whole grams on the scale. */
  grossWeight: number | null;
}

/**
 * The empty-spool weight a full spool on the scale implies (gross - label), or
 * null when it should not be offered. On a spool that has been printed from the
 * same formula would book the missing filament to the empty spool.
 *
 * The used weight alone does not tell: with a wrong empty weight, a weight sync
 * books the shortfall of a new spool as used. It decides only when the last use
 * is not known.
 */
export function suggestedCoreWeight({
  labelWeight,
  weightUsed,
  lastUsed,
  coreWeight,
  grossWeight,
}: TareInput): number | null {
  if (grossWeight === null || !labelWeight || labelWeight <= 0) return null;
  if (lastUsed || (lastUsed === undefined && (weightUsed ?? 0) > 0)) return null;

  const label = Math.round(labelWeight);
  const suggested = grossWeight - label;
  const correction = Math.abs(suggested - coreWeight);
  if (suggested <= 0 || correction < MIN_TARE_CORRECTION_G || correction > label * FULL_SPOOL_TOLERANCE) return null;
  return suggested;
}
