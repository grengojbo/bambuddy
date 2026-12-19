/**
 * The calibration result is the one multipart call of the feature: the K, the
 * profile to replace and the photo travel together, and the "table is full"
 * refusal has to reach the caller with its code and candidate list intact.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError } from '../../api/client';

function stubFetch(status: number, body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('filament calibration API', () => {
  it('sends photo and k as form data', async () => {
    const fetchMock = stubFetch(200, { id: 7, status: 'saved' });
    const photo = new File(['x'], 'test.jpg', { type: 'image/jpeg' });

    await api.saveCalibrationResult(7, { kValue: 0.022, replaceSlotId: 0, photo });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/filament-calibrations/7/result');
    expect(init.method).toBe('POST');
    const form = init.body as FormData;
    expect(form.get('k_value')).toBe('0.022');
    // Slot 0 is a real slot and must not be dropped as falsy.
    expect(form.get('replace_slot_id')).toBe('0');
    expect((form.get('photo') as File).name).toBe('test.jpg');
    // The browser writes the multipart boundary itself.
    expect(new Headers(init.headers).has('Content-Type')).toBe(false);
  });

  it('leaves out the photo and the slot when there are none', async () => {
    const fetchMock = stubFetch(200, { id: 7, status: 'saved' });
    await api.saveCalibrationResult(7, { kValue: 0.02 });
    const form = fetchMock.mock.calls[0][1].body as FormData;
    expect([...form.keys()]).toEqual(['k_value']);
  });

  it('keeps the code and candidates of a full K profile table', async () => {
    const candidates = [{ slot_id: 3, name: 'Old', filament_id: 'PTEST1', k_value: '0.020', suggested: true }];
    stubFetch(409, { detail: { code: 'kprofile_table_full', candidates } });

    const error = await api.saveCalibrationResult(7, { kValue: 0.02 }).catch((e) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe('kprofile_table_full');
    expect(error.detail.candidates).toEqual(candidates);
  });

  it('reads the message of a validation error', async () => {
    stubFetch(422, { detail: [{ msg: 'Value error, K is out of range' }] });
    await expect(api.saveCalibrationResult(7, { kValue: 5 })).rejects.toThrow('K is out of range');
  });

  it('filters the history by printer, material and mode', async () => {
    const fetchMock = stubFetch(200, []);
    await api.listFilamentCalibrations({ printerId: 1, materialType: 'PLA-CF', mode: 'pa_pattern' });
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/v1/filament-calibrations/?printer_id=1&material_type=PLA-CF&mode=pa_pattern',
    );
  });
});
