/**
 * NotificationsSection — which Mac apps have unread badges, which ones the ghost
 * should tell you about, and whether macOS has granted the permissions to know.
 *
 * Every string from the backend (app names, titles, bodies) is rendered as React text, never as HTML.
 */
import { useCallback, useEffect, useState } from 'react'
import { Bell } from 'lucide-react'
import { i18nT } from './host/i18n'
import { apiGet, apiPost } from './api'
import Card from './Card'
import ToggleRow from './ToggleRow'
import {
  NOTIFICATIONS_CLEAR_PATH,
  NOTIFICATIONS_CONFIG_PATH,
  NOTIFICATIONS_INTEREST_PATH,
  NOTIFICATIONS_PATH,
  OPEN_SETTINGS_PATH,
  POLL_MS,
  REQUEST_ACCESSIBILITY_PATH,
} from './constants'
import type { NotificationsPayload } from './types'

/** While a permission is still missing the panel re-checks sooner, to notice the grant. */
const PENDING_POLL_MS = 3_000
const HISTORY_SHOWN = 8

function whenText(unixSeconds: number): string {
  return unixSeconds > 0 ? new Date(unixSeconds * 1000).toLocaleTimeString() : ''
}

/** The backend's machine-readable `code` on a failed call (ApiError in api.ts). */
function errorCode(e: unknown): unknown {
  return (e as { code?: unknown } | null)?.code
}

export default function NotificationsSection() {
  const [data, setData] = useState<NotificationsPayload | null>(null)
  const [failed, setFailed] = useState(false)
  /** The backend answers the owner only; anyone else gets no card and no more polling. */
  const [notOwner, setNotOwner] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saveError, setSaveError] = useState('')

  const load = useCallback(async () => {
    try {
      const next = await apiGet<NotificationsPayload>(NOTIFICATIONS_PATH)
      if (!next || !next.permissions || !Array.isArray(next.apps)) throw new Error('unexpected payload')
      setData(next)
      setFailed(false)
    } catch (e: unknown) {
      if (errorCode(e) === 'owner_only') setNotOwner(true)
      setFailed(true)
    }
  }, [])

  const permissionPending =
    data !== null &&
    (data.permissions.accessibility === 'missing' ||
      (data.config.showContent && data.permissions.fullDiskAccess === 'missing'))

  useEffect(() => {
    if (notOwner) return
    void load()
    const t = setInterval(() => { void load() }, permissionPending ? PENDING_POLL_MS : POLL_MS)
    return () => clearInterval(t)
  }, [load, permissionPending, notOwner])

  /** A write, then a fresh read. The read cannot show that a write was not saved, so that is said here. */
  const act = useCallback(async (run: () => Promise<unknown>) => {
    setBusy(true)
    setSaveError('')
    try {
      await run()
    } catch (e: unknown) {
      if (errorCode(e) === 'store_write_failed') {
        setSaveError(e instanceof Error ? e.message : 'store_write_failed')
      }
    }
    await load()
    setBusy(false)
  }, [load])

  if (notOwner) return null
  if (failed && data === null) {
    return (
      <Card title={i18nT('apps.crewCompanion.notifications.title')} icon={Bell}>
        <div className="cc-hint">{i18nT('apps.crewCompanion.notifications.unavailable')}</div>
      </Card>
    )
  }
  if (data === null) {
    return (
      <Card title={i18nT('apps.crewCompanion.notifications.title')} icon={Bell}>
        <div className="cc-hint">{i18nT('apps.crewCompanion.notifications.checking')}</div>
      </Card>
    )
  }

  const { permissions, config } = data
  /** The backend opens the pane (the desktop shell only forwards https links). */
  const openSettings = (kind: 'accessibility' | 'full_disk') => {
    void act(() => apiPost(OPEN_SETTINGS_PATH, { kind }))
  }
  const watchSwitch = (
    <ToggleRow
      label={i18nT('apps.crewCompanion.notifications.watch')}
      hint={i18nT('apps.crewCompanion.notifications.watch_hint')}
      on={config.watch}
      disabled={busy}
      onChange={(v) => { void act(() => apiPost(NOTIFICATIONS_CONFIG_PATH, { watch: v })) }}
    />
  )
  const saveNote = saveError ? (
    <div className="cc-hint" role="alert">
      {i18nT('apps.crewCompanion.reminders.couldnt_save', { error: saveError })}
    </div>
  ) : null

  if (!config.watch) {
    return (
      <Card title={i18nT('apps.crewCompanion.notifications.title')} icon={Bell}>
        {watchSwitch}
        {saveNote}
      </Card>
    )
  }

  return (
    <Card title={i18nT('apps.crewCompanion.notifications.title')} icon={Bell}>
      {watchSwitch}
      {saveNote}

      <div className="cc-note" role="status">
        {i18nT('apps.crewCompanion.notifications.permissions_row', {
          ax: i18nT(`apps.crewCompanion.notifications.state_${permissions.accessibility}`),
          fda: i18nT(`apps.crewCompanion.notifications.state_${permissions.fullDiskAccess}`),
        })}
      </div>

      {permissions.accessibility === 'missing' ? (
        <div className="cc-hint" role="alert">
          <p>{i18nT('apps.crewCompanion.notifications.ax_missing')}</p>
          <p>{i18nT('apps.crewCompanion.notifications.permission_owner_note')}</p>
          <button
            type="button"
            className="cc-btn"
            disabled={busy || permissions.prompted}
            onClick={() => { void act(() => apiPost(REQUEST_ACCESSIBILITY_PATH, {})) }}
          >
            {i18nT('apps.crewCompanion.notifications.grant_access')}
          </button>{' '}
          <button type="button" className="cc-btn" disabled={busy} onClick={() => openSettings('accessibility')}>
            {i18nT('apps.crewCompanion.notifications.open_settings')}
          </button>
          {permissions.prompted ? (
            <p>{i18nT('apps.crewCompanion.notifications.restart_hint')}</p>
          ) : null}
        </div>
      ) : null}

      {config.showContent && permissions.fullDiskAccess === 'missing' ? (
        <div className="cc-hint" role="alert">
          <p>{i18nT('apps.crewCompanion.notifications.fda_missing')}</p>
          <button type="button" className="cc-btn" disabled={busy} onClick={() => openSettings('full_disk')}>
            {i18nT('apps.crewCompanion.notifications.open_settings')}
          </button>
        </div>
      ) : null}

      {data.source.dock === 'error' || data.source.db === 'schema_mismatch' || data.source.db === 'error' ||
      (data.source.db === 'fda_missing' && permissions.fullDiskAccess === 'granted') ? (
        <div className="cc-hint">{i18nT('apps.crewCompanion.notifications.degraded')}</div>
      ) : null}

      {data.apps.length === 0 ? (
        <div className="cc-hint">{i18nT('apps.crewCompanion.notifications.empty')}</div>
      ) : (
        data.apps.map((a) => (
          <ToggleRow
            key={a.app}
            label={a.app}
            hint={i18nT('apps.crewCompanion.notifications.row_hint', {
              count: a.plus ? `${a.count}+` : a.count,
              time: whenText(a.lastChange),
            })}
            on={a.interest}
            disabled={busy}
            onChange={(v) => {
              void act(() => apiPost(NOTIFICATIONS_INTEREST_PATH, { app: a.app, interest: v }))
            }}
          />
        ))
      )}

      <div style={{ display: 'flex', gap: 8, margin: '8px 0' }}>
        <button
          type="button"
          className="cc-btn"
          disabled={busy}
          onClick={() => { void act(() => apiPost(NOTIFICATIONS_CLEAR_PATH, { what: 'read' })) }}
        >
          {i18nT('apps.crewCompanion.notifications.mark_read')}
        </button>
        <button
          type="button"
          className="cc-btn"
          disabled={busy}
          onClick={() => { void act(() => apiPost(NOTIFICATIONS_CLEAR_PATH, { what: 'history' })) }}
        >
          {i18nT('apps.crewCompanion.notifications.clear')}
        </button>
      </div>

      <ToggleRow
        label={i18nT('apps.crewCompanion.notifications.show_content')}
        hint={i18nT('apps.crewCompanion.notifications.show_content_hint')}
        on={config.showContent}
        disabled={busy}
        onChange={(v) => { void act(() => apiPost(NOTIFICATIONS_CONFIG_PATH, { showContent: v })) }}
      />

      {data.history.length > 0 ? (
        <ul className="cc-muted" aria-label={i18nT('apps.crewCompanion.notifications.history')}>
          {data.history.slice(0, HISTORY_SHOWN).map((h, i) => (
            <li key={`${h.at}-${h.app}-${i}`}>
              {whenText(h.at)} {h.app}
              {h.count !== null ? ` (${h.count})` : ''}
              {h.title ? `: ${h.title}` : ''}
              {h.body ? ` ${h.body}` : ''}
            </li>
          ))}
        </ul>
      ) : null}

      <div className="cc-note">{i18nT('apps.crewCompanion.notifications.privacy_note')}</div>
    </Card>
  )
}
