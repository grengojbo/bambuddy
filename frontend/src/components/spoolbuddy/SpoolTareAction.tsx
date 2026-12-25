import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowRight } from 'lucide-react';
import { api } from '../../api/client';
import type { MatchedSpool } from '../../hooks/useSpoolBuddyState';
import { suggestedCoreWeight } from '../../utils/spoolTare';

interface SpoolTareActionProps {
  spool: MatchedSpool;
  /** The empty-spool weight the card shows. */
  coreWeight: number;
  grossWeight: number | null;
}

/**
 * Takes the empty-spool weight of a new, full spool from the scale. Renders
 * nothing unless the reading fits a full spool, and saves only after the
 * operator has confirmed the old and new value.
 */
export function SpoolTareAction({ spool, coreWeight, grossWeight }: SpoolTareActionProps) {
  const newCoreWeight = suggestedCoreWeight({
    labelWeight: spool.label_weight,
    weightUsed: spool.weight_used,
    lastUsed: spool.last_used,
    coreWeight,
    grossWeight,
  });
  if (newCoreWeight === null || grossWeight === null) return null;

  // Keyed and mounted only while it applies, so an open dialog goes away when
  // the spool is lifted or swapped instead of saving another spool's weight.
  return (
    <TareDialog
      key={spool.id}
      spoolId={spool.id}
      coreWeight={coreWeight}
      newCoreWeight={newCoreWeight}
      grossWeight={grossWeight}
      labelWeight={Math.round(spool.label_weight)}
      weightUsed={spool.weight_used}
    />
  );
}

interface TareDialogProps {
  spoolId: number;
  coreWeight: number;
  newCoreWeight: number;
  grossWeight: number;
  labelWeight: number;
  weightUsed: number;
}

function TareDialog({ spoolId, coreWeight, newCoreWeight, grossWeight, labelWeight, weightUsed }: TareDialogProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);

  const { data: spoolmanSettings } = useQuery({
    queryKey: ['spoolman-settings'],
    queryFn: api.getSpoolmanSettings,
    staleTime: 5 * 60 * 1000,
  });
  const spoolmanMode = spoolmanSettings?.spoolman_enabled === 'true' && !!spoolmanSettings?.spoolman_url;

  const mutation = useMutation({
    mutationFn: async (weight: number) => {
      // Nothing was printed from it, so what a weight sync booked as used was
      // the wrong empty weight, and goes with it.
      const used = weightUsed > 0 ? { weight_used: 0 } : {};
      if (spoolmanMode) {
        // Lands on the spool's own spool_weight, not on the filament's.
        await api.updateSpoolmanInventorySpool(spoolId, { core_weight: weight, ...used });
      } else {
        // The weight no longer comes from a catalog entry, so the link to one
        // goes with it, as in the spool form.
        await api.updateSpool(spoolId, { core_weight: weight, core_weight_catalog_id: null, ...used });
      }
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: [spoolmanMode ? 'spoolman-inventory-spools' : 'inventory-spools'] });
      setOpen(false);
    },
  });

  // Until the inventory mode is known, a save could reach the wrong spool.
  if (!spoolmanSettings) return null;

  return (
    <>
      <button
        type="button"
        onClick={() => {
          mutation.reset();
          setOpen(true);
        }}
        aria-label={t('spoolbuddy.tare.action')}
        title={t('spoolbuddy.tare.action')}
        // The free cell beside the tag: a row of its own does not fit the
        // 600 px high kiosk screen.
        className="col-start-2 row-start-3 -my-1 min-h-[36px] px-2 flex items-center justify-between gap-2 rounded-lg text-xs whitespace-nowrap bg-green-600/15 text-green-400 hover:bg-green-600/30 transition-colors"
      >
        <span>{t('spoolbuddy.spool.coreWeight', 'Core')}</span>
        <span className="font-mono">→ {newCoreWeight}g</span>
      </button>

      {open && (
        <div
          className="fixed inset-0 z-[60] bg-black/70 flex items-center justify-center p-4"
          onClick={() => !mutation.isPending && setOpen(false)}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label={t('inventory.coreWeight')}
            className="w-full max-w-sm bg-zinc-800 border border-zinc-700 rounded-2xl p-6"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="text-lg font-semibold text-zinc-100">
              {t('inventory.coreWeight')} <span className="text-xs font-mono text-zinc-500">#{spoolId}</span>
            </h3>
            <div className="my-4 flex items-center justify-center gap-3 font-mono text-2xl">
              <span className="text-zinc-400">{coreWeight}g</span>
              <ArrowRight className="w-5 h-5 text-zinc-500" />
              <span className="font-bold text-zinc-100">{newCoreWeight}g</span>
            </div>
            <p className="text-sm text-zinc-400 mb-1 text-center font-mono">
              {grossWeight}g − {labelWeight}g = {newCoreWeight}g
            </p>
            {weightUsed > 0 && (
              <p className="text-sm text-zinc-400 mb-1 text-center">
                {t('spoolbuddy.spool.remaining', 'Remaining')}:{' '}
                <span className="font-mono">
                  {Math.max(0, Math.round(labelWeight - weightUsed))}g → {labelWeight}g
                </span>
              </p>
            )}
            <p className="text-sm text-zinc-400 mb-5">{t('spoolbuddy.tare.hint')}</p>

            {mutation.isError && (
              <p role="alert" className="mb-4 px-3 py-2 rounded-lg bg-red-500/15 text-red-400 text-sm">
                {t('spoolbuddy.tare.saveFailed')}: {mutation.error.message}
              </p>
            )}

            <div className="flex gap-3">
              <button
                type="button"
                onClick={() => setOpen(false)}
                disabled={mutation.isPending}
                className="flex-1 px-4 py-2.5 rounded-lg text-sm font-medium bg-zinc-700 text-zinc-300 hover:bg-zinc-600 disabled:opacity-50 transition-colors min-h-[44px]"
              >
                {t('common.cancel')}
              </button>
              <button
                type="button"
                onClick={() => mutation.mutate(newCoreWeight)}
                disabled={mutation.isPending}
                className="flex-1 px-4 py-2.5 rounded-lg text-sm font-medium bg-green-600 text-white hover:bg-green-700 disabled:opacity-50 transition-colors min-h-[44px]"
              >
                {mutation.isPending ? t('common.saving') : t('common.save')}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
