import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Zap } from 'lucide-react';

import { api } from '../../api/client';
import { macroAppliesTo, macroSummary } from '../../utils/macros';

interface EventMacrosProps {
  /** Models of the printers the job may run on. */
  models: (string | null | undefined)[];
  selected: number[];
  onChange: (ids: number[]) => void;
}

/**
 * The event macros to run for this print. Nothing is ticked by default: a
 * macro runs only for a job that opted into it.
 */
export function EventMacros({ models, selected, onChange }: EventMacrosProps) {
  const { t } = useTranslation();
  const { data: macros } = useQuery({
    queryKey: ['macros', 'enabled'],
    queryFn: () => api.getMacros({ enabledOnly: true }),
  });

  const applicable = (macros ?? []).filter((m) => macroAppliesTo(m, models));
  if (applicable.length === 0) return null;

  const toggle = (id: number, checked: boolean) =>
    onChange(checked ? [...selected, id] : selected.filter((s) => s !== id));

  return (
    <div className="rounded-lg border border-bambu-dark-tertiary p-3" data-testid="event-macros">
      <div className="mb-2 flex items-center gap-2 text-sm font-medium text-white">
        <Zap className="h-4 w-4 text-bambu-green" />
        {t('macros.pickerTitle')}
      </div>
      <div className="flex flex-col gap-2">
        {applicable.map((macro) => (
          <label key={macro.id} className="flex cursor-pointer items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={selected.includes(macro.id)}
              onChange={(e) => toggle(macro.id, e.target.checked)}
            />
            <span>
              <span className="text-white">{macro.name}</span>
              <span className="block text-xs text-bambu-gray">{macroSummary(t, macro)}</span>
            </span>
          </label>
        ))}
      </div>
    </div>
  );
}
