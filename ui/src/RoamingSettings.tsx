/**
 * RoamingSettings — the "autonomous walk" switch and its interval in seconds.
 *
 * The values are part of the backend
 * config, written through the same `onCfg` path as the break interval
 * (`POST /reminders/config`) and read by the overlay with the rest of the config.
 */
import { i18nT } from './host/i18n'
import ToggleRow from './ToggleRow'
import { NumberField } from './NumberField'
import { ROAM_DEFAULT_SEC, ROAM_MAX_SEC, ROAM_MIN_SEC } from './useRoaming'
import type { ReminderConfigPatch, RemindersPayload } from './types'

export default function RoamingSettings({ rem, onCfg }: {
  rem: RemindersPayload | null
  onCfg: (patch: ReminderConfigPatch) => void
}) {
  const enabled = rem?.roamEnabled ?? false
  const everySec = rem?.roamEverySec ?? ROAM_DEFAULT_SEC

  /**
   * A value above the range is clamped down at once. One below it is ignored: it is
   * usually a number still being typed ("1" on the way to "120"), and NumberField's
   * blur puts the last valid value back, so a bad entry never gets stored.
   */
  const setEverySec = (typed: number) => {
    if (!Number.isFinite(typed) || typed < ROAM_MIN_SEC) return
    onCfg({ roamEverySec: Math.min(ROAM_MAX_SEC, Math.round(typed)) })
  }

  return (
    <>
      <ToggleRow
        label={i18nT('apps.crewCompanion.settings.roam')}
        hint={i18nT('apps.crewCompanion.settings.roam_hint')}
        on={enabled}
        disabled={!rem}
        onChange={(v) => onCfg({ roamEnabled: v })}
      />
      {rem && enabled ? (
        <NumberField
          label={i18nT('apps.crewCompanion.settings.roam_every')}
          value={everySec}
          min={ROAM_MIN_SEC}
          max={ROAM_MAX_SEC}
          onChange={setEverySec}
          width={80}
        />
      ) : null}
    </>
  )
}
