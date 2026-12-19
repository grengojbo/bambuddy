/**
 * The slot menu's "PA calibration" entry: offered on a loaded AMS, AMS-HT and
 * external slot, and opens the dialog for that very slot.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const permissions = vi.hoisted(() => ({ denied: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({ ...actual.useAuth(), hasPermission: (p: string) => !permissions.denied.has(p) }),
  };
});

import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';

const printer = {
  id: 5,
  name: 'Test P1S',
  ip_address: '192.0.2.10',
  serial_number: 'SN-TEST',
  access_code: '12345678',
  model: 'P1S',
  enabled: true,
  auto_archive: true,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

const tray = {
  tray_color: 'FF0000FF',
  tray_type: 'PLA',
  tray_sub_brands: 'PLA Matte',
  tray_id_name: '',
  tray_info_idx: 'PTEST1',
  remain: 80,
  k: 0.02,
  cali_idx: null,
  tag_uid: null,
  tray_uuid: null,
  nozzle_temp_min: 190,
  nozzle_temp_max: 230,
  state: 11,
};

const unit = (id: number, trays: unknown[]) => ({
  id,
  humidity: 30,
  temp: 25,
  is_ams_ht: id >= 128,
  serial_number: `AMS-TEST-${id}`,
  sw_ver: '1.0.0',
  dry_time: 0,
  dry_status: 0,
  dry_sub_status: 0,
  dry_sf_reason: [],
  module_type: id >= 128 ? 'n3s' : 'ams',
  tray: trays,
});

const ams = [unit(0, [0, 1, 2, 3].map((id) => ({ id, ...tray })))];
const external = [{ id: 254, ...tray }];

function setup(status: Record<string, unknown>) {
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.get('/api/v1/printers/:id/status', () =>
      HttpResponse.json({
        connected: true,
        state: 'IDLE',
        progress: 0,
        temperatures: { nozzle: 25, bed: 25 },
        vt_tray: [],
        ams: [],
        ...status,
      }),
    ),
    http.get('/api/v1/filament-calibrations/', () => HttpResponse.json([])),
    http.get('/api/v1/filament-calibrations/suggest', () => HttpResponse.json({ values: [] })),
  );
  render(<PrintersPage />);
}

async function openSlot(index: number) {
  await waitFor(() => expect(screen.getAllByTestId('filament-slot').length).toBeGreaterThan(index));
  fireEvent.mouseEnter(screen.getAllByTestId('filament-slot')[index]);
  await screen.findByRole('button', { name: 'Load' });
}

const ENTRY = { name: 'PA calibration' };

describe('PA calibration on the slot menu', () => {
  beforeEach(() => permissions.denied.clear());

  it.each([
    ['an AMS slot', { ams }, 2, 'AMS-A Slot 3 · PLA Matte'],
    ['an AMS-HT', { ams: [unit(128, [{ id: 0, ...tray }])] }, 0, 'HT-A · PLA Matte'],
    ['the external spool', { vt_tray: external }, 0, 'External · PLA Matte'],
  ])('opens for %s', async (_name, status, index, label) => {
    const user = userEvent.setup();
    setup(status);
    await openSlot(index);
    await user.click(screen.getByRole('button', ENTRY));
    const dialog = await screen.findByRole('dialog', ENTRY);
    expect(dialog).toHaveTextContent(label);
    // The slot card sits above dialogs, so it has to give way.
    expect(screen.queryByRole('button', { name: 'Load' })).not.toBeInTheDocument();
  });

  it('is not offered on a dual-nozzle printer', async () => {
    setup({ ams, temperatures: { nozzle: 25, nozzle_2: 25, bed: 25 } });
    await openSlot(0);
    expect(screen.queryByRole('button', ENTRY)).not.toBeInTheDocument();
  });

  it('is not offered to someone who may neither start a test nor save its result', async () => {
    permissions.denied = new Set(['queue:create', 'kprofiles:update']);
    setup({ ams });
    await openSlot(0);
    expect(screen.queryByRole('button', ENTRY)).not.toBeInTheDocument();
  });

  it('stays available to someone who may only save the result', async () => {
    permissions.denied = new Set(['queue:create']);
    setup({ ams });
    await openSlot(0);
    expect(screen.getByRole('button', ENTRY)).toBeInTheDocument();
  });
});
