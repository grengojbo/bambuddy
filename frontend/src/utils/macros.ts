import type { TFunction } from 'i18next';
import type { Macro, MacroInput } from '../api/client';

const ACTION_KEYS: Record<string, string> = {
  chamber_light: 'macros.actionChamberLight',
  print_speed: 'macros.actionPrintSpeed',
};

const VALUE_KEYS: Record<string, Record<string, string>> = {
  chamber_light: { on: 'macros.valueOn', off: 'macros.valueOff' },
  print_speed: {
    '1': 'macros.valueSilent',
    '2': 'macros.valueStandard',
    '3': 'macros.valueSport',
    '4': 'macros.valueLudicrous',
  },
};

export function macroActionLabel(t: TFunction, action: string): string {
  return ACTION_KEYS[action] ? t(ACTION_KEYS[action]) : action;
}

export function macroValueLabel(t: TFunction, action: string, value: string | null | undefined): string {
  const key = value != null ? VALUE_KEYS[action]?.[value] : undefined;
  return key ? t(key) : (value ?? '');
}

/** "Chamber light: Off · at layer 3 · after 30 s" */
export function macroSummary(t: TFunction, macro: MacroInput): string {
  const parts = [`${macroActionLabel(t, macro.mqtt_action)}: ${macroValueLabel(t, macro.mqtt_action, macro.mqtt_action_param)}`];
  parts.push(
    macro.event === 'layer_reached'
      ? t('macros.atLayer', { layer: macro.trigger_layer })
      : t('macros.onStart'),
  );
  if (macro.delay_seconds > 0) parts.push(t('macros.afterDelay', { seconds: macro.delay_seconds }));
  return parts.join(' · ');
}

/** Whether a macro applies to any of the given printer models (["*"] applies to all). */
export function macroAppliesTo(macro: Macro, models: (string | null | undefined)[]): boolean {
  if (macro.printer_models.includes('*')) return true;
  const wanted = new Set(macro.printer_models.map((m) => m.trim().toLowerCase()));
  return models.some((m) => m != null && wanted.has(m.trim().toLowerCase()));
}
