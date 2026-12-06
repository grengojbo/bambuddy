/**
 * Event macros: the print dialog's opt-in list and the settings tab.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const permissions = { denied: new Set<string>() };

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({
      user: { id: 1, username: 'operator', permissions: [] },
      authEnabled: true,
      loading: false,
      isAdmin: false,
      hasPermission: (p: string) => !permissions.denied.has(p),
      hasAnyPermission: () => true,
      canModify: () => true,
    }),
  };
});

import { render } from '../utils';
import { EventMacros } from '../../components/PrintModal/EventMacros';
import { MacrosSettings } from '../../components/MacrosSettings';

const MACROS = [
  {
    id: 1, name: 'Light off', event: 'layer_reached', action_type: 'mqtt_action', mqtt_action: 'chamber_light',
    mqtt_action_param: 'off', trigger_layer: 3, delay_seconds: 0, printer_models: ['P1S'], enabled: true,
  },
  {
    id: 2, name: 'Quiet start', event: 'print_started', action_type: 'mqtt_action', mqtt_action: 'print_speed',
    mqtt_action_param: '1', trigger_layer: null, delay_seconds: 30, printer_models: ['*'], enabled: true,
  },
  {
    id: 3, name: 'X1 only', event: 'print_started', action_type: 'mqtt_action', mqtt_action: 'print_speed',
    mqtt_action_param: '3', trigger_layer: null, delay_seconds: 0, printer_models: ['X1C'], enabled: true,
  },
];

const META = {
  events: ['print_started', 'layer_reached'],
  actions: [
    { id: 'chamber_light', label: 'Chamber light', default: 'off', choices: [{ value: 'off', label: 'Off' }, { value: 'on', label: 'On' }] },
    { id: 'print_speed', label: 'Print speed', default: '2', choices: [{ value: '2', label: 'Standard' }, { value: '1', label: 'Silent' }] },
  ],
};

beforeEach(() => {
  permissions.denied = new Set();
  server.use(
    http.get('/api/v1/macros/', () => HttpResponse.json(MACROS)),
    http.get('/api/v1/macros/meta', () => HttpResponse.json(META)),
  );
});

describe('EventMacros (print dialog)', () => {
  it('offers only macros for the job printers, none ticked', async () => {
    render(<EventMacros models={['P1S']} selected={[]} onChange={vi.fn()} />);

    expect(await screen.findByText('Light off')).toBeInTheDocument();
    expect(screen.getByText('Quiet start')).toBeInTheDocument();
    expect(screen.queryByText('X1 only')).toBeNull();
    expect(screen.getByText('Chamber light: Off · at layer 3')).toBeInTheDocument();
    expect(screen.getByText('Print speed: Silent · on print start · after 30 s')).toBeInTheDocument();
    for (const box of screen.getAllByRole('checkbox')) expect(box).not.toBeChecked();
  });

  it('reports the ticked ids', async () => {
    const onChange = vi.fn();
    render(<EventMacros models={['P1S']} selected={[2]} onChange={onChange} />);

    await userEvent.click(await screen.findByLabelText(/Light off/));

    expect(onChange).toHaveBeenCalledWith([2, 1]);
  });

  it('renders nothing when no macro applies', async () => {
    const { container } = render(<EventMacros models={['A1 Mini']} selected={[]} onChange={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText('Light off')).toBeNull());
    expect(container.querySelector('[data-testid="event-macros"]')).toBeNull();
  });
});

describe('MacrosSettings', () => {
  it('lists macros and creates one', async () => {
    const created: unknown[] = [];
    server.use(
      http.post('/api/v1/macros/', async ({ request }) => {
        created.push(await request.json());
        return HttpResponse.json({ ...MACROS[0], id: 9 }, { status: 201 });
      }),
    );
    render(<MacrosSettings />);

    expect(await screen.findByText('Light off')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Add macro/ }));
    await userEvent.type(screen.getByLabelText('Name'), 'Lamp off');
    await userEvent.clear(screen.getByLabelText('Layer'));
    await userEvent.type(screen.getByLabelText('Layer'), '5');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({
      name: 'Lamp off',
      event: 'layer_reached',
      mqtt_action: 'chamber_light',
      mqtt_action_param: 'off',
      trigger_layer: 5,
      printer_models: ['*'],
    });
  });

  it('is read-only without printers:control', async () => {
    permissions.denied = new Set(['printers:control']);
    render(<MacrosSettings />);

    expect(await screen.findByText('Light off')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Add macro/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
  });
});
