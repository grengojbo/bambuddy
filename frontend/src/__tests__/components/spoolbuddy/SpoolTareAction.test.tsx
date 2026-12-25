import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { SpoolInfoCard } from '../../../components/spoolbuddy/SpoolInfoCard';
import type { MatchedSpool } from '../../../hooks/useSpoolBuddyState';

const updateSpool = vi.fn();
const updateSpoolmanInventorySpool = vi.fn();
const getSpoolmanSettings = vi.fn();

vi.mock('../../../api/client', () => ({
  api: {
    getSettings: vi.fn().mockResolvedValue({}),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getSpoolmanSettings: () => getSpoolmanSettings(),
    updateSpool: (...args: unknown[]) => updateSpool(...args),
    updateSpoolmanInventorySpool: (...args: unknown[]) => updateSpoolmanInventorySpool(...args),
  },
  spoolbuddyApi: { updateSpoolWeight: vi.fn() },
}));

const newSpool: MatchedSpool = {
  id: 7,
  tag_uid: 'AABBCCDD11223344',
  material: 'PETG',
  subtype: 'Basic',
  color_name: 'Blue',
  rgba: '0A3D9EFF',
  brand: 'Test',
  label_weight: 1000,
  core_weight: 230,
  weight_used: 0,
  last_used: null,
};

// Weighed with a wrong empty weight: the sync booked the 11 g shortfall as used.
const weighedSpool: MatchedSpool = { ...newSpool, core_weight: 152, weight_used: 11 };

const ACTION = /Set empty spool weight from scale/;

describe('SpoolTareAction on the spool card', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getSpoolmanSettings.mockResolvedValue({ spoolman_enabled: 'false', spoolman_url: '' });
    updateSpool.mockResolvedValue({});
    updateSpoolmanInventorySpool.mockResolvedValue({});
  });

  it('shows the old and new weight and saves only after confirmation', async () => {
    render(<SpoolInfoCard spool={newSpool} scaleWeight={1266.3} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('230g');
    expect(dialog).toHaveTextContent('1266g − 1000g = 266g');
    expect(updateSpool).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(updateSpool).toHaveBeenCalledWith(7, { core_weight: 266, core_weight_catalog_id: null }));
    expect(updateSpoolmanInventorySpool).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('saves nothing when cancelled', async () => {
    render(<SpoolInfoCard spool={newSpool} scaleWeight={1266} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(updateSpool).not.toHaveBeenCalled();
  });

  it('writes to the Spoolman spool in Spoolman mode', async () => {
    getSpoolmanSettings.mockResolvedValue({ spoolman_enabled: 'true', spoolman_url: 'http://spoolman.test' });
    render(<SpoolInfoCard spool={newSpool} scaleWeight={1266} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(updateSpoolmanInventorySpool).toHaveBeenCalledWith(7, { core_weight: 266 }));
    expect(updateSpool).not.toHaveBeenCalled();
  });

  it('keeps the dialog open with the reason when the save fails', async () => {
    updateSpool.mockRejectedValue(new Error('boom'));
    render(<SpoolInfoCard spool={newSpool} scaleWeight={1266} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('boom');
  });

  it('closes the dialog for good when the spool is lifted', async () => {
    const { rerender } = render(<SpoolInfoCard spool={newSpool} scaleWeight={1266} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    rerender(<SpoolInfoCard spool={newSpool} scaleWeight={0} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    rerender(<SpoolInfoCard spool={newSpool} scaleWeight={1266} />);
    expect(await screen.findByRole('button', { name: ACTION })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('takes back the used weight that a sync booked on a new spool', async () => {
    render(<SpoolInfoCard spool={weighedSpool} scaleWeight={1141} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    expect(screen.getByRole('dialog')).toHaveTextContent('1141g − 1000g = 141g');
    expect(screen.getByRole('dialog')).toHaveTextContent('Remaining: 989g → 1000g');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(updateSpool).toHaveBeenCalledWith(7, { core_weight: 141, core_weight_catalog_id: null, weight_used: 0 }),
    );
  });

  it('takes back the used weight in Spoolman mode too', async () => {
    getSpoolmanSettings.mockResolvedValue({ spoolman_enabled: 'true', spoolman_url: 'http://spoolman.test' });
    render(<SpoolInfoCard spool={weighedSpool} scaleWeight={1141} />);

    fireEvent.click(await screen.findByRole('button', { name: ACTION }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(updateSpoolmanInventorySpool).toHaveBeenCalledWith(7, { core_weight: 141, weight_used: 0 }),
    );
  });

  it('is not offered on a spool that has been printed from', async () => {
    render(
      <SpoolInfoCard spool={{ ...newSpool, weight_used: 40, last_used: '2026-01-01T00:00:00Z' }} scaleWeight={1266} />,
    );

    expect(await screen.findByText('1036g')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: ACTION })).not.toBeInTheDocument();
    expect(getSpoolmanSettings).not.toHaveBeenCalled();
  });
});
