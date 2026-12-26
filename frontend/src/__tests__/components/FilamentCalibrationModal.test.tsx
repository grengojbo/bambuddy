/**
 * The PA calibration dialog of an AMS slot: starts a test from the slicer
 * presets, and once it is printed takes the photo and the best K.
 */
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { render, screen, waitFor, within } from '../utils';
import { FilamentCalibrationModal } from '../../components/FilamentCalibrationModal';
import {
  api,
  ApiError,
  type FilamentCalibration,
  type PrinterStatus,
  type UnifiedPreset,
  type UnifiedPresetsResponse,
} from '../../api/client';

const permissions = vi.hoisted(() => ({ denied: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({ ...actual.useAuth(), hasPermission: (p: string) => !permissions.denied.has(p) }),
  };
});

const preset = (id: string, name: string, extra: Partial<UnifiedPreset> = {}): UnifiedPreset => ({
  id,
  name,
  source: 'standard',
  ...extra,
});

const noPresets = { printer: [], process: [], filament: [] };
const presets: UnifiedPresetsResponse = {
  local: {
    ...noPresets,
    filament: [preset('11', 'Acme PLA Matte', { source: 'local', filament_type: 'PLA' })],
  },
  orca_cloud: noPresets,
  cloud: noPresets,
  standard: {
    printer: [
      preset('x1c', 'Bambu Lab X1 Carbon 0.4 nozzle'),
      preset('p1s06', 'Bambu Lab P1S 0.6 nozzle'),
      preset('p1s', 'Bambu Lab P1S 0.4 nozzle'),
    ],
    process: [
      preset('fine', '0.08mm Extra Fine @BBL P1S'),
      preset('std', '0.20mm Standard @BBL P1S'),
      preset('x1cstd', '0.20mm Standard @BBL X1C'),
    ],
    filament: [preset('gpla', 'Generic PLA', { filament_type: 'PLA' })],
  },
  cloud_status: 'ok',
  orca_cloud_status: 'ok',
};

const run = (extra: Partial<FilamentCalibration> = {}): FilamentCalibration => ({
  id: 7,
  printer_id: 1,
  mode: 'pa_pattern',
  material_type: 'PLA',
  filament_id: 'PTEST1',
  filament_preset: 'Acme PLA Matte',
  spool_id: null,
  ams_id: 0,
  tray_id: 2,
  nozzle_diameter: '0.4',
  params_json: '{}',
  library_file_id: 5,
  queue_item_id: 9,
  status: 'printed',
  queue_status: 'completed',
  result_value: null,
  result_json: null,
  has_photo: false,
  photo_source: null,
  kprofile_name: null,
  created_by_id: null,
  created_at: '2026-12-14T10:00:00Z',
  completed_at: null,
  ...extra,
});

const candidates = [
  { slot_id: 3, name: 'Loaded PETG', filament_id: 'POTHER1', k_value: '0.030', suggested: false },
  { slot_id: 4, name: 'Old PLA', filament_id: 'POTHER2', k_value: '0.020', suggested: true },
];

const tableFull = () =>
  new ApiError('HTTP 409', 409, 'kprofile_table_full', { code: 'kprofile_table_full', candidates });

/** Every run the backend knows; the list endpoint filters them like the real one. */
let runs: FilamentCalibration[] = [];

const onClose = vi.fn();
const renderModal = () =>
  render(
    <FilamentCalibrationModal
      printerId={1}
      printerModel="P1S"
      nozzleDiameter="0.4"
      slot={{
        amsId: 0,
        trayId: 2,
        trayType: 'PLA',
        trayColor: 'FF0000FF',
        traySubBrands: 'PLA Matte',
        trayInfoIdx: 'PTEST1',
      }}
      slotLabel="AMS-A Slot 3"
      onClose={onClose}
    />,
  );

beforeEach(() => {
  runs = [];
  permissions.denied.clear();
  // The shared setup's localStorage stores nothing.
  const store = new Map<string, string>();
  vi.mocked(localStorage.getItem).mockImplementation((key: string) => store.get(key) ?? null);
  vi.mocked(localStorage.setItem).mockImplementation((key: string, value: string) => void store.set(key, value));
  vi.spyOn(api, 'listFilamentCalibrations').mockImplementation(async (f = {}) =>
    runs.filter(
      (r) =>
        (f.printerId === undefined || r.printer_id === f.printerId) &&
        (!f.materialType || r.material_type === f.materialType),
    ),
  );
  vi.spyOn(api, 'getSlicerPresets').mockResolvedValue(presets);
  vi.spyOn(api, 'getSlicerPrinterModels').mockResolvedValue({
    'Bambu Lab P1S': 'P1S',
    'Bambu Lab X1 Carbon': 'X1C',
  });
  vi.spyOn(api, 'getSlicerLoadedSpools').mockResolvedValue({
    printers: [
      {
        id: 1,
        name: 'Test printer',
        model: 'P1S',
        external: [],
        external_holders: 1,
        ams: [
          {
            id: 0,
            is_ams_ht: false,
            trays: [
              {
                ams_id: 0,
                tray_id: 2,
                tray_type: 'PLA',
                tray_sub_brands: 'PLA Matte',
                tray_color: 'FF0000FF',
                tray_info_idx: 'PTEST1',
                exists: true,
                state: 11,
                saved_preset: {
                  preset_id: 'local_11',
                  preset_name: 'Acme PLA Matte',
                  preset_source: 'local',
                  tray_info_idx: 'PTEST1',
                },
              },
            ],
          },
        ],
      },
    ],
  });
  vi.spyOn(api, 'suggestK').mockResolvedValue({ values: [0.02, 0.022] });
  vi.spyOn(api, 'getReplaceCandidates').mockResolvedValue(candidates);
  vi.spyOn(api, 'startPaPattern').mockImplementation(async () => {
    const started = run({ status: 'queued', queue_status: 'pending' });
    runs = [started];
    return started;
  });
  vi.spyOn(api, 'saveCalibrationResult').mockImplementation(async () => {
    runs = [run({ status: 'saved', result_value: 0.022 })];
    return runs[0];
  });
  vi.spyOn(api, 'discardCalibration').mockImplementation(async () => {
    runs = [run({ status: 'discarded' })];
    return runs[0];
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.mocked(localStorage.getItem).mockReset();
  vi.mocked(localStorage.setItem).mockReset();
  onClose.mockClear();
});

const queueButton = () => screen.findByRole('button', { name: 'Add to queue' });
const saveButton = () => screen.findByRole('button', { name: 'Save to printer' });

describe('FilamentCalibrationModal: start', () => {
  it('renders start form with BS defaults', async () => {
    renderModal();
    expect(await screen.findByLabelText('Start K')).toHaveValue('0');
    expect(screen.getByLabelText('End K')).toHaveValue('0.08');
    expect(screen.getByLabelText('K step')).toHaveValue('0.005');
    expect(await screen.findByText('PLA: 0.020, 0.022')).toBeInTheDocument();
  });

  it('queues with selected presets', async () => {
    const user = userEvent.setup();
    renderModal();
    await waitFor(async () => expect(await queueButton()).toBeEnabled());
    // Defaults: this printer at the fitted nozzle, the 0.20 mm process, the slot's own preset.
    expect(screen.getByLabelText('Printer profile')).toHaveValue('standard:p1s');
    expect(screen.getByLabelText('Process profile')).toHaveValue('standard:std');
    expect(screen.getByLabelText('Filament profile')).toHaveValue('local:11');

    await user.selectOptions(screen.getByLabelText('Process profile'), 'standard:fine');
    await user.selectOptions(screen.getByLabelText('Filament profile'), 'standard:gpla');
    await user.clear(screen.getByLabelText('End K'));
    await user.type(screen.getByLabelText('End K'), '0,06');
    await user.click(await queueButton());

    expect(api.startPaPattern).toHaveBeenCalledWith({
      printer_id: 1,
      ams_id: 0,
      tray_id: 2,
      printer_preset: { source: 'standard', id: 'p1s' },
      process_preset: { source: 'standard', id: 'fine' },
      filament_preset: { source: 'standard', id: 'gpla' },
      spec: { start: 0, end: 0.06, step: 0.005 },
    });
    // The run it started is what the dialog shows next.
    expect(await screen.findByText('Queued')).toBeInTheDocument();
  });

  it('opens on the printer and process used last time', async () => {
    localStorage.setItem(
      'bambuddy.calibration.presets.1',
      JSON.stringify({ printer: { source: 'standard', id: 'p1s06' }, process: { source: 'standard', id: 'fine' } }),
    );
    renderModal();
    await waitFor(() => expect(screen.getByLabelText('Printer profile')).toHaveValue('standard:p1s06'));
    expect(screen.getByLabelText('Process profile')).toHaveValue('standard:fine');
  });

  it('remembers the printer and process once queued', async () => {
    const user = userEvent.setup();
    renderModal();
    await waitFor(async () => expect(await queueButton()).toBeEnabled());
    await user.selectOptions(screen.getByLabelText('Process profile'), 'standard:fine');
    await user.click(await queueButton());
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem('bambuddy.calibration.presets.1') ?? 'null')).toEqual({
        printer: { source: 'standard', id: 'p1s' },
        process: { source: 'standard', id: 'fine' },
      }),
    );
  });

  it('offers no process of another printer', async () => {
    renderModal();
    const process = await screen.findByLabelText('Process profile');
    expect(within(process).queryByText('0.20mm Standard @BBL X1C')).not.toBeInTheDocument();
  });

  it('does not queue an empty range', async () => {
    const user = userEvent.setup();
    renderModal();
    await waitFor(async () => expect(await queueButton()).toBeEnabled());
    await user.clear(screen.getByLabelText('End K'));
    await user.type(screen.getByLabelText('End K'), '0');
    expect(await queueButton()).toBeDisabled();
    expect(screen.getByText(/End K must be above start K/)).toBeInTheDocument();
  });

  it('shows why the start was refused', async () => {
    vi.mocked(api.startPaPattern).mockRejectedValue(new ApiError('The slot is empty', 400));
    const user = userEvent.setup();
    renderModal();
    await waitFor(async () => expect(await queueButton()).toBeEnabled());
    await user.click(await queueButton());
    expect(await screen.findByRole('alert')).toHaveTextContent('The slot is empty');
  });

  it('cannot start without the queue permission', async () => {
    permissions.denied.add('queue:create');
    renderModal();
    await screen.findByLabelText('Printer profile');
    expect(await queueButton()).toBeDisabled();
  });

  it('does not offer a second start when the runs could not be read', async () => {
    vi.mocked(api.listFilamentCalibrations).mockRejectedValue(new ApiError('boom', 500));
    renderModal();
    expect(await screen.findByRole('alert')).toHaveTextContent('boom');
    expect(screen.queryByRole('button', { name: 'Add to queue' })).not.toBeInTheDocument();
  });
});

describe('FilamentCalibrationModal: result', () => {
  it('shows result form for unfinished run', async () => {
    runs = [run()];
    renderModal();
    expect(await screen.findByLabelText('Best K')).toBeInTheDocument();
    const photo = screen.getByLabelText('Photograph the test');
    expect(photo).toHaveAttribute('accept', 'image/*');
    expect(photo).toHaveAttribute('capture', 'environment');
    expect(screen.queryByRole('button', { name: 'Add to queue' })).not.toBeInTheDocument();
  });

  it('ignores the unfinished run of another slot', async () => {
    runs = [run({ tray_id: 1 })];
    renderModal();
    expect(await queueButton()).toBeInTheDocument();
  });

  it('takes no result before the print is done', async () => {
    runs = [run({ status: 'printing', queue_status: 'printing' })];
    renderModal();
    expect(await screen.findByText('Printing')).toBeInTheDocument();
    expect(screen.queryByLabelText('Best K')).not.toBeInTheDocument();
  });

  it('only lets a failed run be discarded', async () => {
    runs = [run({ status: 'failed', queue_status: 'failed' })];
    renderModal();
    expect(await screen.findByText('Failed')).toBeInTheDocument();
    expect(screen.queryByLabelText('Best K')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Discard' })).toBeEnabled();
  });

  it('sends the photo and the K', async () => {
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    const photo = new File(['x'], 'test.jpg', { type: 'image/jpeg' });
    await user.upload(await screen.findByLabelText('Photograph the test'), photo);
    await user.type(screen.getByLabelText('Best K'), '0,022');
    await user.click(await saveButton());

    expect(api.saveCalibrationResult).toHaveBeenCalledWith(7, { kValue: 0.022, photo, replaceSlotId: undefined });
    expect(await screen.findByText('Profile saved and selected on the slot.')).toBeInTheDocument();
  });

  it('refuses a K out of range', async () => {
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    expect(await saveButton()).toBeDisabled();
    await user.type(screen.getByLabelText('Best K'), '22');
    expect(await saveButton()).toBeDisabled();
    expect(screen.getByText(/at most 2/)).toBeInTheDocument();
  });

  it('refuses a photo the server would not take', async () => {
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    await user.upload(
      await screen.findByLabelText('Photograph the test'),
      new File(['x'], 'test.heic', { type: 'image/heic' }),
    );
    expect(screen.getByText(/JPEG, PNG or WebP/)).toBeInTheDocument();
    await user.type(screen.getByLabelText('Best K'), '0.02');
    await user.click(await saveButton());
    expect(api.saveCalibrationResult).toHaveBeenCalledWith(7, {
      kValue: 0.02,
      photo: undefined,
      replaceSlotId: undefined,
    });
  });

  it('warns when the profile was written but not selected', async () => {
    runs = [run()];
    vi.mocked(api.saveCalibrationResult).mockResolvedValue(run({ status: 'saved_not_selected' }));
    const user = userEvent.setup();
    renderModal();
    await user.type(await screen.findByLabelText('Best K'), '0.022');
    await user.click(await saveButton());
    expect(await screen.findByText(/saved but not selected/)).toBeInTheDocument();
  });

  describe('the profile the save will update', () => {
    const own = (slot_id: number, name: string) => ({
      slot_id,
      name,
      filament_id: 'PTEST1',
      k_value: '0.018',
      suggested: false,
    });
    const slotUses = (cali_idx: number | null) =>
      vi.spyOn(api, 'getPrinterStatus').mockResolvedValue({
        ams: [{ id: 0, tray: [{ id: 1, cali_idx: 9 }, { id: 2, cali_idx }] }],
        vt_tray: [],
      } as unknown as PrinterStatus);

    it('is the only one of this filament', async () => {
      runs = [run()];
      slotUses(null);
      vi.mocked(api.getReplaceCandidates).mockResolvedValue([...candidates, own(9, 'Acme only')]);
      renderModal();
      expect(await screen.findByText(/Acme only/)).toBeInTheDocument();
    });

    it('is the one the slot uses when there are several', async () => {
      runs = [run()];
      slotUses(10);
      vi.mocked(api.getReplaceCandidates).mockResolvedValue([own(9, 'Acme first'), own(10, 'Acme active')]);
      renderModal();
      expect(await screen.findByText(/Acme active/)).toBeInTheDocument();
      expect(screen.queryByText(/Acme first/)).not.toBeInTheDocument();
    });

    it('is none of several when the slot uses none of them', async () => {
      runs = [run()];
      const status = slotUses(4);
      vi.mocked(api.getReplaceCandidates).mockResolvedValue([own(9, 'Acme first'), own(10, 'Acme second')]);
      renderModal();
      await screen.findByLabelText('Best K');
      await waitFor(() => expect(api.getReplaceCandidates).toHaveBeenCalled());
      await waitFor(() => expect(status).toHaveBeenCalled());
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(screen.queryByText(/Saving updates the K profile/)).not.toBeInTheDocument();
    });
  });

  it('shows why the printer did not take the profile and keeps the form for a retry', async () => {
    runs = [run()];
    // The real client call, so the string detail is read off the response itself.
    vi.mocked(api.saveCalibrationResult).mockRestore();
    const detail = 'The new profile did not appear; "Old PLA" (K 0.020) could not be restored';
    server.use(
      http.post('/api/v1/filament-calibrations/7/result', () => HttpResponse.json({ detail }, { status: 502 })),
    );
    const user = userEvent.setup();
    renderModal();
    const photo = new File(['x'], 'test.jpg', { type: 'image/jpeg' });
    await user.upload(await screen.findByLabelText('Photograph the test'), photo);
    await user.type(screen.getByLabelText('Best K'), '0.022');
    await user.click(await saveButton());

    expect(await screen.findByRole('alert')).toHaveTextContent(detail);
    expect(screen.getByLabelText('Best K')).toHaveValue('0.022');
    expect(screen.getByRole('img', { name: 'Photo of the calibration test' })).toBeInTheDocument();
    const retry = vi.spyOn(api, 'saveCalibrationResult').mockResolvedValue(run({ status: 'saved' }));
    await user.click(await saveButton());
    expect(retry).toHaveBeenCalledWith(7, { kValue: 0.022, photo, replaceSlotId: undefined });
    expect(await screen.findByText('Profile saved and selected on the slot.')).toBeInTheDocument();
  });

  it('offers replace candidates on table full and resends with replace_slot_id', async () => {
    runs = [run()];
    vi.mocked(api.saveCalibrationResult).mockRejectedValueOnce(tableFull());
    const user = userEvent.setup();
    renderModal();
    const photo = new File(['x'], 'test.jpg', { type: 'image/jpeg' });
    await user.upload(await screen.findByLabelText('Photograph the test'), photo);
    await user.type(screen.getByLabelText('Best K'), '0.022');
    await user.click(await saveButton());

    const suggested = await screen.findByRole('radio', { name: /Old PLA/ });
    expect(suggested).toBeChecked();
    // Fifteen profiles scroll: the one about to be replaced must be in view.
    expect(screen.getAllByRole('radio')[0]).toBe(suggested);
    expect(api.saveCalibrationResult).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('radio', { name: /Loaded PETG/ }));
    await user.click(screen.getByRole('button', { name: 'Replace and save' }));
    expect(api.saveCalibrationResult).toHaveBeenLastCalledWith(7, { kValue: 0.022, photo, replaceSlotId: 3 });
    expect(await screen.findByText('Profile saved and selected on the slot.')).toBeInTheDocument();
  });

  it('replaces nothing until a profile is picked when none is suggested', async () => {
    runs = [run()];
    vi.mocked(api.saveCalibrationResult).mockRejectedValueOnce(
      new ApiError('HTTP 409', 409, 'kprofile_table_full', {
        code: 'kprofile_table_full',
        candidates: candidates.map((c) => ({ ...c, suggested: false })),
      }),
    );
    const user = userEvent.setup();
    renderModal();
    await user.type(await screen.findByLabelText('Best K'), '0.022');
    await user.click(await saveButton());
    expect(await screen.findByRole('button', { name: 'Replace and save' })).toBeDisabled();
  });

  it('drops a stale candidate list when the replacement is refused', async () => {
    runs = [run()];
    vi.mocked(api.saveCalibrationResult)
      .mockRejectedValueOnce(tableFull())
      .mockRejectedValueOnce(new ApiError('That profile is gone', 409));
    const user = userEvent.setup();
    renderModal();
    await user.type(await screen.findByLabelText('Best K'), '0.022');
    await user.click(await saveButton());
    await user.click(await screen.findByRole('button', { name: 'Replace and save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('That profile is gone');
    expect(await saveButton()).toBeEnabled();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  });

  it('discards after a confirmation and goes back to the start form', async () => {
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    // With a valid K typed in, the question's buttons must not submit the form.
    await user.type(await screen.findByLabelText('Best K'), '0.022');
    await user.click(await screen.findByRole('button', { name: 'Discard' }));
    expect(api.discardCalibration).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(api.discardCalibration).toHaveBeenCalledWith(7);
    expect(api.saveCalibrationResult).not.toHaveBeenCalled();
    expect(await queueButton()).toBeInTheDocument();
  });

  it('cannot save without the K profile permission', async () => {
    permissions.denied.add('kprofiles:update');
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    await user.type(await screen.findByLabelText('Best K'), '0.022');
    expect(await saveButton()).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Discard' })).toBeDisabled();
    expect(api.getReplaceCandidates).not.toHaveBeenCalled();
  });
});

describe('FilamentCalibrationModal: closing', () => {
  it('closes on Escape, but only the question when one is open', async () => {
    runs = [run()];
    const user = userEvent.setup();
    renderModal();
    await user.click(await screen.findByRole('button', { name: 'Discard' }));
    await user.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('FilamentCalibrationModal: history', () => {
  it('lists the saved results of this material with their photos', async () => {
    runs = [
      run({ id: 3, tray_id: 1, status: 'saved', result_value: 0.02, has_photo: true }),
      run({ id: 4, tray_id: 1, status: 'saved', result_value: 0.031, material_type: 'PETG' }),
      run({ id: 5, tray_id: 1, status: 'discarded' }),
    ];
    renderModal();
    const history = await screen.findByRole('list', { name: 'PLA: earlier results' });
    const items = await within(history).findAllByRole('listitem');
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent('0.020');
    expect(within(items[0]).getByRole('img')).toHaveAttribute('src', '/api/v1/filament-calibrations/3/photo');
  });

  it('says so when there are none', async () => {
    renderModal();
    expect(await screen.findByText('No saved results yet.')).toBeInTheDocument();
  });
});
