/**
 * the notifications panel section, driven through a stubbed transport.
 *
 * What a user sees per permission state, that a switch posts the closed body the
 * backend expects, and that text from the backend is rendered as text.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

import {
  NOTIFICATIONS_CLEAR_PATH,
  NOTIFICATIONS_CONFIG_PATH,
  NOTIFICATIONS_INTEREST_PATH,
  NOTIFICATIONS_PATH,
  OPEN_SETTINGS_PATH,
  REQUEST_ACCESSIBILITY_PATH,
} from '../src/constants'
import { policyFor, isSticky, SESSION_DONE_MS, type NotifKind } from '../src/notificationPolicy'
import type { NotificationsPayload } from '../src/types'

const apiGet = vi.fn()
const apiPost = vi.fn()
vi.mock('../src/api', () => ({
  apiGet: (path: string) => apiGet(path),
  apiPost: (path: string, body?: unknown) => apiPost(path, body),
}))

const NotificationsSection = (await import('../src/NotificationsSection')).default

function payload(over: Partial<NotificationsPayload> = {}): NotificationsPayload {
  return {
    supported: true,
    permissions: {
      accessibility: 'granted',
      fullDiskAccess: 'unknown',
      prompted: false,
    },
    source: { dock: 'ok', db: 'off' },
    config: { watch: true, pollSec: 5, retentionMax: 200, retentionHours: 72, showContent: false },
    apps: [{ app: 'Mail', count: 3, plus: false, interest: false, lastChange: 1_800_000_000 }],
    history: [{ app: 'Mail', count: 3, at: 1_800_000_000 }],
    ...over,
  }
}

beforeEach(() => {
  apiGet.mockReset()
  apiPost.mockReset()
  apiPost.mockResolvedValue({ ok: true })
})

describe('NotificationsSection', () => {
  it('lists the apps and posts the closed interest body', async () => {
    apiGet.mockResolvedValue(payload())
    render(<NotificationsSection />)
    const toggle = await screen.findByRole('switch', { name: 'Mail' })
    fireEvent.click(toggle)
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith(NOTIFICATIONS_INTEREST_PATH, { app: 'Mail', interest: true }),
    )
  })

  it('shows the permission banner and asks for Accessibility through the owner route', async () => {
    apiGet.mockResolvedValue(
      payload({ permissions: { ...payload().permissions, accessibility: 'missing' } }),
    )
    render(<NotificationsSection />)
    const grant = await screen.findByRole('button', { name: 'Grant access' })
    fireEvent.click(grant)
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(REQUEST_ACCESSIBILITY_PATH, {}))
    expect(screen.getByRole('alert')).toHaveTextContent('Accessibility')
  })

  it('disables the grant button once the native dialog was shown, and asks the backend to open Settings', async () => {
    apiGet.mockResolvedValue(
      payload({ permissions: { ...payload().permissions, accessibility: 'missing', prompted: true } }),
    )
    render(<NotificationsSection />)
    expect(await screen.findByRole('button', { name: 'Grant access' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(OPEN_SETTINGS_PATH, { kind: 'accessibility' }))
    expect(screen.queryByRole('link', { name: 'Open Settings' })).toBeNull()
  })

  it('shows only the switch while watching is off, and turns it on', async () => {
    apiGet.mockResolvedValue(payload({ config: { ...payload().config, watch: false } }))
    render(<NotificationsSection />)
    const toggle = await screen.findByRole('switch', { name: 'Watch Mac notifications' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getAllByRole('switch')).toHaveLength(1)
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Clear history' })).toBeNull()
    fireEvent.click(toggle)
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(NOTIFICATIONS_CONFIG_PATH, { watch: true }))
  })

  it('asks for Full Disk Access only when content is on', async () => {
    const missing = { ...payload().permissions, fullDiskAccess: 'missing' as const }
    apiGet.mockResolvedValue(payload({ permissions: missing }))
    const { unmount } = render(<NotificationsSection />)
    await screen.findByRole('switch', { name: 'Mail' })
    expect(screen.queryByRole('button', { name: 'Open Settings' })).toBeNull()
    unmount()

    apiGet.mockResolvedValue(
      payload({ permissions: missing, config: { ...payload().config, showContent: true } }),
    )
    render(<NotificationsSection />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open Settings' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(OPEN_SETTINGS_PATH, { kind: 'full_disk' }))
  })

  it('posts the content opt-in and clear with closed bodies', async () => {
    apiGet.mockResolvedValue(payload())
    render(<NotificationsSection />)
    fireEvent.click(await screen.findByRole('switch', { name: 'Show content' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(NOTIFICATIONS_CONFIG_PATH, { showContent: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Clear history' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(NOTIFICATIONS_CLEAR_PATH, { what: 'history' }))
  })

  it('says when turning content off was not saved, and clears it on the next write', async () => {
    apiGet.mockResolvedValue(payload())
    apiPost.mockRejectedValueOnce(
      Object.assign(new Error('could not save to disk'), { code: 'store_write_failed' }),
    )
    render(<NotificationsSection />)
    fireEvent.click(await screen.findByRole('switch', { name: 'Show content' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('could not save to disk')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Clear history' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Clear history' }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })

  it('says that reading failed when the database cannot be opened although access is granted', async () => {
    apiGet.mockResolvedValue(
      payload({
        permissions: { ...payload().permissions, fullDiskAccess: 'granted' },
        source: { dock: 'ok', db: 'fda_missing' },
      }),
    )
    render(<NotificationsSection />)
    expect(await screen.findByText(/reading failed/)).toBeInTheDocument()
  })

  it('renders backend text as text, never as markup', async () => {
    const hostile = '<img src=x onerror=alert(1)>'
    apiGet.mockResolvedValue(
      payload({
        apps: [{ app: hostile, count: 1, plus: false, interest: false, lastChange: 1 }],
        history: [{ app: hostile, count: null, at: 1, title: hostile, body: hostile }],
        config: { ...payload().config, showContent: true },
      }),
    )
    const { container } = render(<NotificationsSection />)
    await screen.findByRole('switch', { name: hostile })
    expect(container.querySelector('img')).toBeNull()
  })

  it('says it is unavailable when the read fails', async () => {
    apiGet.mockRejectedValue(new Error('503'))
    render(<NotificationsSection />)
    expect(await screen.findByText('Notifications are not available right now.')).toBeInTheDocument()
  })

  it('draws no card for a caller who is not the owner', async () => {
    apiGet.mockRejectedValue(Object.assign(new Error('owner authorization required'), { code: 'owner_only' }))
    const { container } = render(<NotificationsSection />)
    await waitFor(() => expect(container).toBeEmptyDOMElement())
    expect(apiGet).toHaveBeenCalledTimes(1)
  })

  it('draws no card off macOS, where its switch could do nothing', async () => {
    apiGet.mockResolvedValue(payload({ supported: false }))
    const { container } = render(<NotificationsSection />)
    await waitFor(() => expect(container).toBeEmptyDOMElement())
  })

  it('disables Clear history while there is none', async () => {
    apiGet.mockResolvedValue(payload({ history: [] }))
    render(<NotificationsSection />)
    expect(await screen.findByRole('button', { name: 'Clear history' })).toBeDisabled()
  })

  it('treats a payload of the wrong shape as unavailable', async () => {
    apiGet.mockResolvedValue({ nonsense: true })
    render(<NotificationsSection />)
    expect(await screen.findByText('Notifications are not available right now.')).toBeInTheDocument()
    expect(apiGet).toHaveBeenCalledWith(NOTIFICATIONS_PATH)
  })
})

describe('the "99+" badge', () => {
  it('shows the plus next to the count', async () => {
    apiGet.mockResolvedValue(
      payload({ apps: [{ app: 'Mail', count: 99, plus: true, interest: false, lastChange: 1 }] }),
    )
    render(<NotificationsSection />)
    expect(await screen.findByText(/99\+ pending/)).toBeInTheDocument()
  })
})

describe('the macapp bubble kind', () => {
  it('falls to the default policy: a short, closable glance like "other"', () => {
    const kind: NotifKind = 'macapp'
    expect(policyFor(kind)).toEqual(policyFor('other'))
    expect(policyFor(kind).dismissMs).toBe(SESSION_DONE_MS)
    expect(isSticky(kind)).toBe(false)
  })
})
