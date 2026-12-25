import { describe, it, expect } from 'vitest';
import { suggestedCoreWeight } from '../../utils/spoolTare';

const full = { labelWeight: 1000, weightUsed: 0, coreWeight: 230, grossWeight: 1266 };

describe('suggestedCoreWeight', () => {
  it('is the reading minus the label weight on a full spool', () => {
    expect(suggestedCoreWeight(full)).toBe(266);
  });

  it('also lowers a weight that is too high (cardboard spool, 250 g default)', () => {
    expect(suggestedCoreWeight({ ...full, coreWeight: 250, grossWeight: 1140 })).toBe(140);
  });

  it('is offered on a new spool whose shortfall a weight sync booked as used', () => {
    expect(
      suggestedCoreWeight({ labelWeight: 1000, weightUsed: 11, lastUsed: null, coreWeight: 152, grossWeight: 1141 }),
    ).toBe(141);
  });

  it('is not offered once the spool has been printed from', () => {
    const lastUsed = '2026-01-01T00:00:00Z';
    expect(suggestedCoreWeight({ ...full, weightUsed: 11, lastUsed })).toBeNull();
    expect(suggestedCoreWeight({ ...full, weightUsed: 0, lastUsed })).toBeNull();
  });

  it('goes by the used weight when the last use is unknown', () => {
    expect(suggestedCoreWeight({ ...full, weightUsed: 0, lastUsed: undefined })).toBe(266);
    expect(suggestedCoreWeight({ ...full, weightUsed: 0.5, lastUsed: undefined })).toBeNull();
  });

  it('is not offered when the reading is too far from a full spool', () => {
    expect(suggestedCoreWeight({ ...full, grossWeight: 1230 + 150 })).toBe(380);
    expect(suggestedCoreWeight({ ...full, grossWeight: 1230 + 151 })).toBeNull();
    expect(suggestedCoreWeight({ ...full, grossWeight: 1230 - 151 })).toBeNull();
    // The tolerance follows the spool size.
    expect(suggestedCoreWeight({ ...full, labelWeight: 250, grossWeight: 230 + 250 + 60 })).toBeNull();
  });

  it('ignores scale noise', () => {
    expect(suggestedCoreWeight({ ...full, grossWeight: 1234 })).toBeNull();
    expect(suggestedCoreWeight({ ...full, grossWeight: 1235 })).toBe(235);
  });

  it('needs a reading, a label weight and a positive result', () => {
    expect(suggestedCoreWeight({ ...full, grossWeight: null })).toBeNull();
    expect(suggestedCoreWeight({ ...full, grossWeight: 0 })).toBeNull();
    expect(suggestedCoreWeight({ ...full, labelWeight: 0 })).toBeNull();
    expect(suggestedCoreWeight({ ...full, coreWeight: 100, grossWeight: 1000 })).toBeNull();
  });
});
