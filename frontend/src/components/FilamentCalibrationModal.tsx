import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Camera, CheckCircle2, Loader2, X } from 'lucide-react';
import {
  api,
  ApiError,
  type FilamentCalibration,
  type FilamentCalibrationStatus,
  type KProfileReplaceCandidate,
  type LoadedSpoolTray,
  type PaPatternStartRequest,
  type PresetRef,
  type PrinterStatus,
  type UnifiedPreset,
  type UnifiedPresetsResponse,
} from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { trayForSlot } from '../utils/amsHelpers';
import { formatDateOnly } from '../utils/date';
import {
  buildFilamentNameIndex,
  matchSlotPreset,
  pickConnectedPrinterPreset,
  printerProfileModel,
  sameModel,
} from '../utils/sliceLoadedSpools';
import { profileNozzleDiameter } from '../utils/sliceNozzleFlow';
import {
  findPreset,
  listedRef,
  pickFilamentForSlot,
  pickProcessDefault,
  refValue,
  SLICE_MODAL_TIER_ORDER,
  type Slot,
} from '../utils/slicePresetPicker';
import { buildCompatibilityIndex, presetCompatibility } from '../utils/slicerPrinterMatch';
import { externalSlotIndex } from '../utils/trayIds';
import { Button } from './Button';
import { Card, CardContent } from './Card';
import { ConfirmModal } from './ConfirmModal';
import { ScrollableModalOverlay } from './ScrollableModalOverlay';

const PA_PATTERN = 'pa_pattern';
const CALIBRATIONS_KEY = 'filamentCalibrations';
const POLL_MS = 15_000;

// Bambu Studio's PA Pattern range for a direct drive extruder.
const DEFAULT_RANGE = { start: '0', end: '0.08', step: '0.005' };

// What the result route accepts.
const K_MAX = 2;
const PHOTO_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
const PHOTO_MAX_BYTES = 10 * 1024 * 1024;

const STATUS_LABELS: Partial<Record<FilamentCalibrationStatus, string>> = {
  queued: 'queue.summary.queued',
  printing: 'queue.status.printing',
  printed: 'queue.status.completed',
  failed: 'queue.status.failed',
  cancelled: 'queue.status.cancelled',
};

const TIER_LABELS: Record<(typeof SLICE_MODAL_TIER_ORDER)[number], string> = {
  local: 'slice.tier.local',
  orca_cloud: 'slice.tier.orcaCloud',
  cloud: 'slice.tier.cloud',
  standard: 'slice.tier.standard',
};

// text-base on a phone: iOS zooms the page into any field below 16px.
const FIELD_CLASS =
  'w-full min-w-0 min-h-[44px] md:min-h-0 px-3 py-2 rounded-md bg-bambu-dark border border-bambu-dark-tertiary text-white text-base md:text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50';

export interface CalibrationSlot {
  amsId: number;
  trayId: number;
  trayType?: string;
  trayColor?: string;
  traySubBrands?: string;
  trayInfoIdx?: string;
}

interface FilamentCalibrationModalProps {
  printerId: number;
  printerModel?: string;
  nozzleDiameter?: string;
  slot: CalibrationSlot;
  slotLabel: string;
  onClose: () => void;
}

const isSaved = (run: FilamentCalibration) => run.status === 'saved' || run.status === 'saved_not_selected';
const isUnfinished = (run: FilamentCalibration) => !isSaved(run) && run.status !== 'discarded';

/** A phone's decimal keypad types a comma in half of the languages. NaN when empty. */
const parseDecimal = (raw: string) => (raw.trim() ? Number(raw.trim().replace(',', '.')) : NaN);

const formatK = (k: number) => k.toFixed(3);

/** The K profile the printer uses for a slot now. */
function slotCaliIdx(status: PrinterStatus | undefined, amsId: number, trayId: number) {
  const tray =
    amsId === 255
      ? status?.vt_tray?.find((vt) => externalSlotIndex(vt.id ?? 254) === trayId)
      : trayForSlot(status?.ams?.find((unit) => unit.id === amsId)?.tray ?? [], trayId);
  return tray?.cali_idx;
}

const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error));

interface RememberedPresets {
  printer?: PresetRef;
  process?: PresetRef;
}

const presetsKey = (printerId: number) => `bambuddy.calibration.presets.${printerId}`;

function readRemembered(printerId: number): RememberedPresets {
  try {
    return JSON.parse(localStorage.getItem(presetsKey(printerId)) ?? '{}') ?? {};
  } catch {
    return {};
  }
}

function remember(printerId: number, presets: RememberedPresets): void {
  try {
    localStorage.setItem(presetsKey(printerId), JSON.stringify(presets));
  } catch {
    // Storage blocked: the choice simply isn't remembered.
  }
}

function DecimalField({
  label,
  value,
  onChange,
  disabled,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  return (
    <label className="block min-w-0">
      <span className="block text-xs text-bambu-gray mb-1">{label}</span>
      <input
        type="text"
        inputMode="decimal"
        autoComplete="off"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className={FIELD_CLASS}
      />
    </label>
  );
}

function PresetSelect({
  label,
  slot,
  data,
  value,
  onChange,
  disabled,
  hide,
}: {
  label: string;
  slot: Slot;
  data: UnifiedPresetsResponse;
  value: PresetRef | null;
  onChange: (ref: PresetRef) => void;
  disabled?: boolean;
  /** Presets of another printer. Never hides the selected one, nor all of them. */
  hide?: (preset: UnifiedPreset) => boolean;
}) {
  const { t } = useTranslation();
  const selected = value ? refValue(value) : '';
  const all = SLICE_MODAL_TIER_ORDER.flatMap((tier) => data[tier][slot]);
  const fitting = hide ? all.filter((p) => !hide(p) || refValue(p) === selected) : all;
  const shown = new Set(hide && !all.some((p) => !hide(p)) ? all : fitting);
  return (
    <label className="block min-w-0">
      <span className="block text-xs text-bambu-gray mb-1">{label}</span>
      <select
        value={selected}
        onChange={(e) => {
          const preset = all.find((p) => refValue(p) === e.target.value);
          if (preset) onChange({ source: preset.source, id: preset.id });
        }}
        disabled={disabled}
        className={FIELD_CLASS}
      >
        {!selected && <option value="">—</option>}
        {SLICE_MODAL_TIER_ORDER.map((tier) => {
          const entries = data[tier][slot].filter((p) => shown.has(p));
          return entries.length > 0 ? (
            <optgroup key={tier} label={t(TIER_LABELS[tier])}>
              {entries.map((p) => (
                <option key={refValue(p)} value={refValue(p)}>
                  {p.name}
                </option>
              ))}
            </optgroup>
          ) : null;
        })}
      </select>
    </label>
  );
}

interface FormProps {
  onError: (message: string | null) => void;
  onBusy: (busy: boolean) => void;
}

function StartForm({
  printerId,
  printerModel,
  nozzleDiameter = '0.4',
  slot,
  onStarted,
  onError,
  onBusy,
}: FormProps &
  Pick<FilamentCalibrationModalProps, 'printerId' | 'printerModel' | 'nozzleDiameter' | 'slot'> & {
    onStarted: (run: FilamentCalibration) => void;
  }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [printer, setPrinter] = useState<PresetRef | null>(null);
  const [process, setProcess] = useState<PresetRef | null>(null);
  const [filament, setFilament] = useState<PresetRef | null>(null);
  const [range, setRange] = useState(DEFAULT_RANGE);
  const [remembered] = useState(() => readRemembered(printerId));

  const presetsQuery = useQuery({ queryKey: ['slicerPresets'], queryFn: () => api.getSlicerPresets() });
  const modelsQuery = useQuery({
    queryKey: ['slicerPrinterModels'],
    queryFn: api.getSlicerPrinterModels,
    staleTime: Infinity,
  });
  // Carries the preset each slot was configured with. Without it the filament
  // is matched by name and material.
  const spoolsQuery = useQuery({ queryKey: ['slicerLoadedSpools'], queryFn: api.getSlicerLoadedSpools });
  const suggestQuery = useQuery({
    queryKey: [CALIBRATIONS_KEY, 'suggest', slot.trayType, nozzleDiameter],
    queryFn: () => api.suggestK(slot.trayType ?? '', nozzleDiameter),
    enabled: !!slot.trayType,
  });

  const data = presetsQuery.data;
  const picked = useMemo(() => {
    if (!data) return null;
    const models = modelsQuery.data ?? {};
    const parents: Record<string, string> = {};
    for (const tier of SLICE_MODAL_TIER_ORDER) {
      for (const p of data[tier].printer) {
        if (p.inherits && !Object.hasOwn(parents, p.name)) parents[p.name] = p.inherits;
      }
    }
    const compat = buildCompatibilityIndex(models, parents);
    const listed = (ref: PresetRef | null | undefined, kind: Slot) => {
      if (!ref || !data[ref.source]) return null;
      const current = listedRef(data, ref);
      return findPreset(data, current, kind) ? current : null;
    };

    const forPrinter = SLICE_MODAL_TIER_ORDER.flatMap((tier) => data[tier].printer).find(
      (p) =>
        sameModel(printerModel, printerProfileModel(p.name, models, parents)) &&
        profileNozzleDiameter(p.name) === nozzleDiameter,
    );
    const printerRef =
      printer ??
      listed(remembered.printer, 'printer') ??
      (forPrinter
        ? { source: forPrinter.source, id: forPrinter.id }
        : pickConnectedPrinterPreset(data, [printerModel ?? null], models, parents));
    const printerName = findPreset(data, printerRef, 'printer')?.name ?? null;
    const isForOtherPrinter = (kind: 'process' | 'filament') => (p: UnifiedPreset) =>
      presetCompatibility(p, kind, printerName, compat) === 'mismatch';

    const rememberedProcess = listed(remembered.process, 'process');
    const rememberedFits =
      rememberedProcess && !isForOtherPrinter('process')(findPreset(data, rememberedProcess, 'process')!);
    const processRef =
      process ?? (rememberedFits ? rememberedProcess : pickProcessDefault(data, printerName, compat));

    const loaded = spoolsQuery.data?.printers.find((p) => p.id === printerId);
    const tray: LoadedSpoolTray = [...(loaded?.ams.flatMap((u) => u.trays) ?? []), ...(loaded?.external ?? [])].find(
      (tr) => tr.ams_id === slot.amsId && tr.tray_id === slot.trayId,
    ) ?? {
      ams_id: slot.amsId,
      tray_id: slot.trayId,
      tray_type: slot.trayType ?? null,
      tray_sub_brands: slot.traySubBrands ?? null,
      tray_color: slot.trayColor ?? null,
      tray_info_idx: slot.trayInfoIdx ?? null,
      exists: true,
      state: null,
      saved_preset: null,
    };
    const filamentRef =
      filament ??
      matchSlotPreset(tray, data, buildFilamentNameIndex(data), printerName, compat)?.ref ??
      pickFilamentForSlot(data, { type: slot.trayType ?? '', color: slot.trayColor ?? '' }, printerName, compat);

    return { printerRef, processRef, filamentRef, isForOtherPrinter };
  }, [
    data, modelsQuery.data, spoolsQuery.data, printer, process, filament, remembered,
    printerId, printerModel, nozzleDiameter, slot,
  ]);

  const spec = { start: parseDecimal(range.start), end: parseDecimal(range.end), step: parseDecimal(range.step) };
  const rangeValid = spec.start >= 0 && spec.end > spec.start && spec.step > 0 && Number.isFinite(spec.end);

  const start = useMutation({
    mutationFn: (data: PaPatternStartRequest) => api.startPaPattern(data),
    onMutate: () => {
      onError(null);
      onBusy(true);
    },
    onSuccess: (run, sent) => {
      remember(printerId, { printer: sent.printer_preset, process: sent.process_preset });
      onStarted(run);
    },
    onError: (e) => onError(errorText(e)),
    onSettled: () => onBusy(false),
  });

  if (presetsQuery.isPending || modelsQuery.isPending || spoolsQuery.isPending) {
    return (
      <p className="flex items-center gap-2 text-sm text-bambu-gray">
        <Loader2 className="w-4 h-4 animate-spin" />
        {t('slice.loadingPresets')}
      </p>
    );
  }
  if (!data || !picked) {
    return (
      <p role="alert" className="text-sm text-red-700 dark:text-red-400">
        {t('slice.presetsLoadFailed')}
      </p>
    );
  }

  const { printerRef, processRef, filamentRef, isForOtherPrinter } = picked;
  const denied = !hasPermission('printers:control')
    ? t('printers.permission.noControl')
    : !hasPermission('queue:create')
      ? t('archives.permission.noAddToQueue')
      : undefined;
  const suggestions = suggestQuery.data?.values ?? [];

  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (!printerRef || !processRef || !filamentRef) return;
        start.mutate({
          printer_id: printerId,
          ams_id: slot.amsId,
          tray_id: slot.trayId,
          printer_preset: printerRef,
          process_preset: processRef,
          filament_preset: filamentRef,
          spec,
        });
      }}
    >
      <PresetSelect
        label={t('slice.printer')}
        slot="printer"
        data={data}
        value={printerRef}
        onChange={(ref) => {
          // The other two were picked for the previous printer.
          setPrinter(ref);
          setProcess(null);
          setFilament(null);
        }}
        disabled={start.isPending}
      />
      <PresetSelect
        label={t('slice.process')}
        slot="process"
        data={data}
        value={processRef}
        onChange={setProcess}
        disabled={start.isPending}
        hide={isForOtherPrinter('process')}
      />
      <PresetSelect
        label={t('slice.filament')}
        slot="filament"
        data={data}
        value={filamentRef}
        onChange={setFilament}
        disabled={start.isPending}
        hide={isForOtherPrinter('filament')}
      />
      <div className="grid grid-cols-3 gap-2 items-end">
        {(['start', 'end', 'step'] as const).map((key) => (
          <DecimalField
            key={key}
            label={t(`filamentCalibration.${key}`)}
            value={range[key]}
            onChange={(value) => setRange((r) => ({ ...r, [key]: value }))}
            disabled={start.isPending}
          />
        ))}
      </div>
      {!rangeValid && (
        <p className="text-xs text-red-700 dark:text-red-400">{t('filamentCalibration.rangeInvalid')}</p>
      )}
      {suggestions.length > 0 && (
        <p className="text-xs text-bambu-gray">{`${slot.trayType}: ${suggestions.map(formatK).join(', ')}`}</p>
      )}
      <Button
        type="submit"
        className="w-full"
        disabled={start.isPending || !!denied || !rangeValid || !printerRef || !processRef || !filamentRef}
        title={denied}
      >
        {start.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
        {t('filamentCalibration.queue')}
      </Button>
      {start.isPending && <p className="text-xs text-bambu-gray">{t('filamentCalibration.slicing')}</p>}
    </form>
  );
}

function PhotoField({
  photo,
  onChange,
  disabled,
}: {
  photo: File | undefined;
  onChange: (photo: File | undefined) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [invalid, setInvalid] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);

  useEffect(() => {
    if (!photo) return;
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => {
      setPreview(null);
      URL.revokeObjectURL(url);
    };
  }, [photo]);

  return (
    <div className="space-y-2">
      <label
        className={`flex items-center justify-center gap-2 min-h-[44px] px-4 py-2 rounded-lg text-sm font-medium text-white bg-bambu-dark-tertiary focus-within:ring-2 focus-within:ring-bambu-green ${
          disabled ? 'opacity-50' : 'cursor-pointer hover:bg-bambu-gray-dark'
        }`}
      >
        <Camera className="w-4 h-4" />
        {t('filamentCalibration.takePhoto')}
        <input
          type="file"
          accept="image/*"
          capture="environment"
          className="sr-only"
          disabled={disabled}
          onChange={(e) => {
            const file = e.target.files?.[0];
            // So that taking the same file again still fires a change.
            e.target.value = '';
            if (!file) return;
            const ok = PHOTO_TYPES.includes(file.type) && file.size <= PHOTO_MAX_BYTES;
            setInvalid(!ok);
            onChange(ok ? file : undefined);
          }}
        />
      </label>
      {invalid && <p className="text-xs text-red-700 dark:text-red-400">{t('filamentCalibration.photoInvalid')}</p>}
      {photo && preview ? (
        <img
          src={preview}
          alt={t('filamentCalibration.photoAlt')}
          className="w-full max-h-64 object-contain rounded-md bg-bambu-dark"
        />
      ) : (
        <p className="text-xs text-bambu-gray">{t('filamentCalibration.photoHint')}</p>
      )}
    </div>
  );
}

function ReplaceList({
  candidates,
  selected,
  onSelect,
  disabled,
}: {
  candidates: KProfileReplaceCandidate[];
  selected: number | undefined;
  onSelect: (slotId: number) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm text-amber-700 dark:text-amber-400 mb-2">{t('filamentCalibration.tableFull')}</legend>
      <div className="max-h-64 overflow-y-auto space-y-1">
        {candidates.map((c) => (
          <label
            key={c.slot_id}
            className={`flex items-center gap-3 min-h-[44px] px-3 py-2 rounded-md border cursor-pointer ${
              selected === c.slot_id ? 'border-bambu-green bg-bambu-green/10' : 'border-transparent bg-bambu-dark'
            }`}
          >
            <input
              type="radio"
              name="replace-kprofile"
              checked={selected === c.slot_id}
              onChange={() => onSelect(c.slot_id)}
              className="shrink-0"
            />
            <span className="min-w-0 flex-1">
              <span className="block text-sm text-white break-words">{c.name}</span>
              <span className="block text-xs text-bambu-gray break-all">{c.filament_id}</span>
            </span>
            <span className="shrink-0 text-sm text-white tabular-nums">{c.k_value}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function ResultForm({
  run,
  onSaved,
  onDiscarded,
  onStale,
  onError,
  onBusy,
}: FormProps & {
  run: FilamentCalibration;
  onSaved: (run: FilamentCalibration) => void;
  onDiscarded: (run: FilamentCalibration) => void;
  /** The server refused: the run may have moved on elsewhere. */
  onStale: () => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [k, setK] = useState('');
  const [photo, setPhoto] = useState<File>();
  const [candidates, setCandidates] = useState<KProfileReplaceCandidate[] | null>(null);
  const [replaceSlotId, setReplaceSlotId] = useState<number>();
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const canUpdate = hasPermission('kprofiles:update');
  const printed = run.status === 'printed';
  const kValue = parseDecimal(k);
  const kValid = kValue > 0 && kValue <= K_MAX;

  // Saving overwrites the profile this filament already has, so name it first.
  const profilesQuery = useQuery({
    queryKey: [CALIBRATIONS_KEY, 'profiles', run.id],
    queryFn: () => api.getReplaceCandidates(run.id),
    enabled: printed && canUpdate,
  });
  const statusQuery = useQuery({
    queryKey: ['printerStatus', run.printer_id],
    queryFn: () => api.getPrinterStatus(run.printer_id),
    enabled: printed && canUpdate,
  });
  // The backend's rule: of several profiles of this filament, only the one the
  // slot uses is updated. With none in use it adds a new one.
  const own = profilesQuery.data?.filter((c) => c.filament_id === run.filament_id) ?? [];
  const activeSlotId = slotCaliIdx(statusQuery.data, run.ams_id, run.tray_id);
  const ownProfile = own.find((c) => c.slot_id === activeSlotId) ?? (own.length === 1 ? own[0] : undefined);

  const save = useMutation({
    mutationFn: (slotId: number | undefined) =>
      api.saveCalibrationResult(run.id, { kValue, photo, replaceSlotId: slotId }),
    onMutate: () => {
      onError(null);
      onBusy(true);
    },
    onSuccess: onSaved,
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'kprofile_table_full') {
        // The suggested one first: the list scrolls, and it starts out selected.
        const offered = [...((e.detail?.candidates ?? []) as KProfileReplaceCandidate[])].sort(
          (a, b) => Number(b.suggested) - Number(a.suggested),
        );
        setCandidates(offered);
        setReplaceSlotId(offered.find((c) => c.suggested)?.slot_id);
        return;
      }
      // The list may be out of date; the next save brings a fresh one.
      setCandidates(null);
      setReplaceSlotId(undefined);
      onError(errorText(e));
      onStale();
    },
    onSettled: () => onBusy(false),
  });

  const discard = useMutation({
    mutationFn: () => api.discardCalibration(run.id),
    onMutate: () => onError(null),
    onSuccess: onDiscarded,
    onError: (e) => {
      setConfirmDiscard(false);
      onError(errorText(e));
      onStale();
    },
    onSettled: () => onBusy(false),
  });

  const denied = canUpdate ? undefined : t('kProfiles.permission.noUpdate');
  const statusLabel = STATUS_LABELS[run.status];

  // The dialog behind the question keeps still, its Escape included.
  const askDiscard = (open: boolean) => {
    setConfirmDiscard(open);
    onBusy(open);
  };

  return (
    <>
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (printed && kValid && canUpdate) save.mutate(candidates ? replaceSlotId : undefined);
        }}
      >
        <div className="flex items-center justify-between gap-3 text-sm">
          <span className="min-w-0 break-words text-white">{run.filament_preset ?? run.material_type}</span>
          {statusLabel && (
            <span className="shrink-0 px-2 py-0.5 rounded bg-bambu-dark-tertiary text-white text-xs">
              {t(statusLabel)}
            </span>
          )}
        </div>

        {printed ? (
          <>
            <p className="text-sm text-bambu-gray">{t('filamentCalibration.resultHint')}</p>
            <PhotoField photo={photo} onChange={setPhoto} disabled={save.isPending} />
            <DecimalField label={t('filamentCalibration.bestK')} value={k} onChange={setK} disabled={save.isPending} />
            {k.trim() && !kValid && (
              <p className="text-xs text-red-700 dark:text-red-400">{t('filamentCalibration.kInvalid')}</p>
            )}
            {ownProfile && !candidates && (
              <p className="text-xs text-amber-700 dark:text-amber-400">
                {t('filamentCalibration.willUpdate', { name: ownProfile.name, k: ownProfile.k_value })}
              </p>
            )}
            {candidates && (
              <ReplaceList
                candidates={candidates}
                selected={replaceSlotId}
                onSelect={setReplaceSlotId}
                disabled={save.isPending}
              />
            )}
          </>
        ) : (
          <p className="text-sm text-bambu-gray">
            {t(
              run.status === 'queued' || run.status === 'printing'
                ? 'filamentCalibration.printingHint'
                : 'filamentCalibration.endedHint',
            )}
          </p>
        )}

        <div className="flex flex-col sm:flex-row-reverse gap-2">
          {printed && (
            <Button
              type="submit"
              className="flex-1"
              disabled={save.isPending || !kValid || !canUpdate || (!!candidates && replaceSlotId === undefined)}
              title={denied}
            >
              {save.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
              {t(candidates ? 'filamentCalibration.replaceAndSave' : 'filamentCalibration.save')}
            </Button>
          )}
          <Button
            type="button"
            variant="secondary"
            className="flex-1"
            onClick={() => askDiscard(true)}
            disabled={save.isPending || !canUpdate}
            title={denied}
          >
            {t('filamentCalibration.discard')}
          </Button>
        </div>
      </form>
      {confirmDiscard && (
        <ConfirmModal
          title={t('filamentCalibration.discard')}
          message={t('filamentCalibration.discardConfirm')}
          variant="danger"
          overlayZIndex="z-[60]"
          isLoading={discard.isPending}
          onConfirm={() => discard.mutate()}
          onCancel={() => askDiscard(false)}
        />
      )}
    </>
  );
}

function History({ material }: { material: string }) {
  const { t } = useTranslation();
  const historyQuery = useQuery({
    queryKey: [CALIBRATIONS_KEY, 'history', material],
    queryFn: () => api.listFilamentCalibrations({ materialType: material, mode: PA_PATTERN }),
  });
  const title = t('filamentCalibration.history', { material });
  const saved = (historyQuery.data ?? []).filter((run) => isSaved(run) && run.result_value !== null);

  return (
    <section className="pt-4 border-t border-bambu-dark-tertiary">
      <h3 className="text-sm font-medium text-white mb-2">{title}</h3>
      {historyQuery.isSuccess && saved.length === 0 && (
        <p className="text-xs text-bambu-gray">{t('filamentCalibration.historyEmpty')}</p>
      )}
      {saved.length > 0 && (
        <ul aria-label={title} className="space-y-2">
          {saved.map((run) => (
            <li key={run.id} className="flex items-center gap-3 text-sm">
              {run.has_photo && (
                <a href={api.calibrationPhotoUrl(run.id)} target="_blank" rel="noreferrer" className="shrink-0">
                  <img
                    src={api.calibrationPhotoUrl(run.id)}
                    alt={t('filamentCalibration.photoAlt')}
                    loading="lazy"
                    className="w-12 h-12 object-cover rounded bg-bambu-dark"
                  />
                </a>
              )}
              <span className="min-w-0 flex-1">
                <span className="block text-white break-words">{run.filament_preset ?? run.material_type}</span>
                <span className="block text-xs text-bambu-gray">
                  {formatDateOnly(run.completed_at ?? run.created_at)} · {run.nozzle_diameter} mm
                </span>
              </span>
              <span className="shrink-0 text-white tabular-nums">{formatK(run.result_value!)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * Pressure advance calibration of one AMS slot or external spool.
 *
 * Shows the start form, or the slot's unfinished test: its print status, then
 * the photo and the K read off it. No K profile is given up without the user
 * naming it: a full table comes back as a list to choose from.
 */
export function FilamentCalibrationModal({
  printerId,
  printerModel,
  nozzleDiameter,
  slot,
  slotLabel,
  onClose,
}: FilamentCalibrationModalProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [outcome, setOutcome] = useState<FilamentCalibration | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const runsKey = [CALIBRATIONS_KEY, 'printer', printerId];
  const runsQuery = useQuery({
    queryKey: runsKey,
    queryFn: () => api.listFilamentCalibrations({ printerId, mode: PA_PATTERN }),
    // A cached list could hide a test started from another device.
    refetchOnMount: 'always',
    refetchInterval: (query) =>
      query.state.data?.some((r) => r.status === 'queued' || r.status === 'printing') ? POLL_MS : false,
  });
  const unfinished = (runsQuery.data ?? [])
    .filter((r) => r.ams_id === slot.amsId && r.tray_id === slot.trayId && isUnfinished(r))
    .sort((a, b) => b.id - a.id)[0];

  // Written to the list at once, so the dialog never falls back to the form
  // it just left while the refetch is under way.
  const refresh = (run?: FilamentCalibration) => {
    if (run) {
      queryClient.setQueryData<FilamentCalibration[]>(runsKey, (old = []) => [
        run,
        ...old.filter((r) => r.id !== run.id),
      ]);
    }
    void queryClient.invalidateQueries({ queryKey: [CALIBRATIONS_KEY] });
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  let body: ReactNode;
  if (outcome) {
    const selected = outcome.status === 'saved';
    const Icon = selected ? CheckCircle2 : AlertTriangle;
    body = (
      <div className="space-y-4">
        <p role="status" className="flex items-start gap-2 text-sm text-white">
          <Icon className={`w-5 h-5 shrink-0 ${selected ? 'text-bambu-green' : 'text-amber-500'}`} />
          {t(selected ? 'filamentCalibration.saved' : 'filamentCalibration.savedNotSelected')}
        </p>
        <Button className="w-full" onClick={onClose}>
          {t('common.close')}
        </Button>
      </div>
    );
  } else if (!runsQuery.isFetchedAfterMount) {
    body = (
      <p className="flex items-center gap-2 text-sm text-bambu-gray">
        <Loader2 className="w-4 h-4 animate-spin" />
        {t('common.loading')}
      </p>
    );
  } else if (!runsQuery.data) {
    // Not the start form: there may be a test under way that can't be seen.
    body = (
      <div className="space-y-3">
        <p role="alert" className="text-sm text-red-700 dark:text-red-400">
          {errorText(runsQuery.error)}
        </p>
        <Button variant="secondary" onClick={() => void runsQuery.refetch()}>
          {t('common.retry')}
        </Button>
      </div>
    );
  } else if (unfinished) {
    body = (
      <ResultForm
        key={unfinished.id}
        run={unfinished}
        onSaved={(run) => {
          setOutcome(run);
          refresh(run);
          void queryClient.invalidateQueries({ queryKey: ['kprofiles', printerId] });
          void queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
        }}
        onDiscarded={refresh}
        onStale={() => refresh()}
        onError={setError}
        onBusy={setBusy}
      />
    );
  } else {
    body = (
      <StartForm
        printerId={printerId}
        printerModel={printerModel}
        nozzleDiameter={nozzleDiameter}
        slot={slot}
        onStarted={(run) => {
          refresh(run);
          void queryClient.invalidateQueries({ queryKey: ['queue'] });
        }}
        onError={setError}
        onBusy={setBusy}
      />
    );
  }

  return (
    <ScrollableModalOverlay className="bg-black/50">
      <Card className="w-full max-w-lg">
        <CardContent className="p-4 sm:p-6 space-y-4">
          <div role="dialog" aria-modal="true" aria-labelledby="filament-calibration-title" className="space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h2 id="filament-calibration-title" className="text-lg font-semibold text-white">
                  {t('filamentCalibration.title')}
                </h2>
                <p className="flex items-center gap-2 text-sm text-bambu-gray">
                  <span
                    className="w-3 h-3 shrink-0 rounded-full border border-white/20"
                    style={{ backgroundColor: slot.trayColor ? `#${slot.trayColor.slice(0, 6)}` : 'transparent' }}
                  />
                  <span className="min-w-0 break-words">
                    {[slotLabel, slot.traySubBrands || slot.trayType].filter(Boolean).join(' · ')}
                  </span>
                </p>
              </div>
              <button
                type="button"
                onClick={onClose}
                disabled={busy}
                aria-label={t('common.close')}
                className="shrink-0 -mt-2 -mr-2 p-3 text-bambu-gray hover:text-white disabled:opacity-50"
              >
                <X className="w-5 h-5" />
              </button>
            </div>
            {error && (
              <p role="alert" className="text-sm text-red-700 dark:text-red-400 break-words">
                {error}
              </p>
            )}
            {body}
            {slot.trayType && <History material={slot.trayType} />}
          </div>
        </CardContent>
      </Card>
    </ScrollableModalOverlay>
  );
}
