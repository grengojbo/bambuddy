import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Pencil, Plus, Trash2, Zap } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { api } from '../api/client';
import type { Macro, MacroInput, MacroMeta } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { macroActionLabel, macroSummary, macroValueLabel } from '../utils/macros';
import { Button } from './Button';
import { Card, CardContent, CardHeader } from './Card';
import { Toggle } from './Toggle';

const EMPTY: MacroInput = {
  name: '',
  event: 'layer_reached',
  mqtt_action: 'chamber_light',
  mqtt_action_param: 'off',
  trigger_layer: 2,
  delay_seconds: 0,
  printer_models: ['*'],
  enabled: true,
};

const inputClass =
  'w-full rounded-md border border-bambu-dark-tertiary bg-bambu-dark px-2 py-1.5 text-sm text-white focus:border-bambu-green focus:outline-none';

function MacroForm({
  meta,
  initial,
  onSave,
  onCancel,
  saving,
}: {
  meta: MacroMeta | undefined;
  initial: MacroInput;
  onSave: (data: MacroInput) => void;
  onCancel: () => void;
  saving: boolean;
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState<MacroInput>(initial);
  const [models, setModels] = useState(initial.printer_models.includes('*') ? '' : initial.printer_models.join(', '));
  const action = meta?.actions.find((a) => a.id === form.mqtt_action);

  const submit = () => {
    const list = models.split(',').map((m) => m.trim()).filter(Boolean);
    onSave({
      ...form,
      trigger_layer: form.event === 'layer_reached' ? form.trigger_layer : null,
      printer_models: list.length ? list : ['*'],
    });
  };

  return (
    <div className="grid gap-3 rounded-lg border border-bambu-dark-tertiary p-3 sm:grid-cols-2" data-testid="macro-form">
      <label className="text-xs text-bambu-gray sm:col-span-2">
        {t('macros.name')}
        <input className={inputClass} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <label className="text-xs text-bambu-gray">
        {t('macros.event')}
        <select
          className={inputClass}
          value={form.event}
          onChange={(e) => setForm({ ...form, event: e.target.value as MacroInput['event'] })}
        >
          <option value="print_started">{t('macros.eventPrintStarted')}</option>
          <option value="layer_reached">{t('macros.eventLayerReached')}</option>
        </select>
      </label>
      {form.event === 'layer_reached' ? (
        <label className="text-xs text-bambu-gray">
          {t('macros.layer')}
          <input
            type="number"
            min={1}
            className={inputClass}
            value={form.trigger_layer ?? ''}
            onChange={(e) => setForm({ ...form, trigger_layer: e.target.value ? Number(e.target.value) : null })}
          />
        </label>
      ) : (
        <div />
      )}
      <label className="text-xs text-bambu-gray">
        {t('macros.action')}
        <select
          className={inputClass}
          value={form.mqtt_action}
          onChange={(e) => {
            const next = meta?.actions.find((a) => a.id === e.target.value);
            setForm({ ...form, mqtt_action: e.target.value, mqtt_action_param: next?.default ?? null });
          }}
        >
          {(meta?.actions ?? []).map((a) => (
            <option key={a.id} value={a.id}>
              {macroActionLabel(t, a.id)}
            </option>
          ))}
        </select>
      </label>
      <label className="text-xs text-bambu-gray">
        {t('macros.value')}
        <select
          className={inputClass}
          value={form.mqtt_action_param ?? ''}
          onChange={(e) => setForm({ ...form, mqtt_action_param: e.target.value })}
        >
          {(action?.choices ?? []).map((c) => (
            <option key={c.value} value={c.value}>
              {macroValueLabel(t, form.mqtt_action, c.value)}
            </option>
          ))}
        </select>
      </label>
      <label className="text-xs text-bambu-gray">
        {t('macros.delay')}
        <input
          type="number"
          min={0}
          className={inputClass}
          value={form.delay_seconds}
          onChange={(e) => setForm({ ...form, delay_seconds: Math.max(0, Number(e.target.value) || 0) })}
        />
      </label>
      <label className="text-xs text-bambu-gray">
        {t('macros.models')}
        <input
          className={inputClass}
          placeholder={t('macros.modelsHint')}
          value={models}
          onChange={(e) => setModels(e.target.value)}
        />
      </label>
      <div className="flex items-center justify-end gap-2 sm:col-span-2">
        <Button variant="secondary" onClick={onCancel}>
          {t('common.cancel')}
        </Button>
        <Button onClick={submit} disabled={saving || !form.name.trim() || (form.event === 'layer_reached' && !form.trigger_layer)}>
          {t('common.save')}
        </Button>
      </div>
    </div>
  );
}

/** Settings tab: the event macros a print dialog can tick for a job. */
export function MacrosSettings() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canEdit = hasPermission('printers:control');
  const [editing, setEditing] = useState<Macro | 'new' | null>(null);

  const { data: macros = [] } = useQuery({ queryKey: ['macros'], queryFn: () => api.getMacros() });
  const { data: meta } = useQuery({ queryKey: ['macros', 'meta'], queryFn: api.getMacroMeta });

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['macros'] });
  const onError = (error: Error) => showToast(error.message, 'error');

  const save = useMutation({
    mutationFn: (data: MacroInput) =>
      editing && editing !== 'new' ? api.updateMacro(editing.id, data) : api.createMacro(data),
    onSuccess: () => {
      invalidate();
      setEditing(null);
      showToast(t('macros.saved'), 'success');
    },
    onError,
  });
  const toggle = useMutation({
    mutationFn: (macro: Macro) => api.updateMacro(macro.id, { ...macro, enabled: !macro.enabled }),
    onSuccess: invalidate,
    onError,
  });
  const remove = useMutation({
    mutationFn: (id: number) => api.deleteMacro(id),
    onSuccess: () => {
      invalidate();
      showToast(t('macros.deleted'), 'success');
    },
    onError,
  });

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-lg font-semibold text-white">
            <Zap className="h-5 w-5 text-bambu-green" />
            {t('macros.title')}
          </h2>
          {canEdit && editing === null && (
            <Button onClick={() => setEditing('new')}>
              <Plus className="h-4 w-4" />
              {t('macros.add')}
            </Button>
          )}
        </div>
        <p className="mt-1 text-sm text-bambu-gray">{t('macros.intro')}</p>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {editing === 'new' && (
          <MacroForm meta={meta} initial={EMPTY} onSave={save.mutate} onCancel={() => setEditing(null)} saving={save.isPending} />
        )}
        {macros.length === 0 && editing === null && <p className="text-sm text-bambu-gray">{t('macros.empty')}</p>}
        {macros.map((macro) =>
          editing !== null && editing !== 'new' && editing.id === macro.id ? (
            <MacroForm
              key={macro.id}
              meta={meta}
              initial={macro}
              onSave={save.mutate}
              onCancel={() => setEditing(null)}
              saving={save.isPending}
            />
          ) : (
            <div
              key={macro.id}
              className="flex items-center justify-between gap-3 rounded-lg border border-bambu-dark-tertiary px-3 py-2"
            >
              <div className="min-w-0">
                <div className="text-sm font-medium text-white">{macro.name}</div>
                <div className="text-xs text-bambu-gray">
                  {macroSummary(t, macro)}
                  {!macro.printer_models.includes('*') && ` · ${macro.printer_models.join(', ')}`}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <Toggle checked={macro.enabled} onChange={() => toggle.mutate(macro)} disabled={!canEdit} />
                {canEdit && (
                  <>
                    <button
                      type="button"
                      className="p-1 text-bambu-gray hover:text-white"
                      onClick={() => setEditing(macro)}
                      aria-label={t('common.edit')}
                    >
                      <Pencil className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      className="p-1 text-bambu-gray hover:text-red-400"
                      onClick={() => remove.mutate(macro.id)}
                      aria-label={t('common.delete')}
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </>
                )}
              </div>
            </div>
          ),
        )}
      </CardContent>
    </Card>
  );
}
