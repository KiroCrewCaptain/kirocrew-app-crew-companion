/**
 * the roaming switch and seconds field write through the backend config
 * patch (the same `onCfg` path as the break interval), never through browser storage.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import RoamingSettings from '../src/RoamingSettings'
import type { RemindersPayload } from '../src/types'

function rem(over: Partial<RemindersPayload> = {}): RemindersPayload {
  return {
    reminders: [],
    breakNudgesEnabled: false,
    sessionNotificationsEnabled: false,
    breakReminderMins: 45,
    language: 'en',
    present: true,
    ...over,
  }
}

describe('RoamingSettings', () => {
  it('is disabled while the backend has not answered', () => {
    render(<RoamingSettings rem={null} onCfg={vi.fn()} />)
    expect((screen.getByRole('switch') as HTMLButtonElement).disabled).toBe(true)
  })

  it('patches roamEnabled and hides the seconds field while off', () => {
    const onCfg = vi.fn()
    render(<RoamingSettings rem={rem()} onCfg={onCfg} />)
    expect(screen.queryByRole('spinbutton')).toBeNull()
    fireEvent.click(screen.getByRole('switch'))
    expect(onCfg).toHaveBeenCalledWith({ roamEnabled: true })
  })

  it('shows the stored seconds and patches a valid value', () => {
    const onCfg = vi.fn()
    render(<RoamingSettings rem={rem({ roamEnabled: true, roamEverySec: 90 })} onCfg={onCfg} />)
    const field = screen.getByRole('spinbutton') as HTMLInputElement
    expect(field.value).toBe('90')
    fireEvent.change(field, { target: { value: '200' } })
    expect(onCfg).toHaveBeenCalledWith({ roamEverySec: 200 })
  })

  it('clamps a value above the range and ignores one below it', () => {
    const onCfg = vi.fn()
    render(<RoamingSettings rem={rem({ roamEnabled: true })} onCfg={onCfg} />)
    const field = screen.getByRole('spinbutton')
    fireEvent.change(field, { target: { value: '99999' } })
    expect(onCfg).toHaveBeenLastCalledWith({ roamEverySec: 3600 })
    onCfg.mockClear()
    fireEvent.change(field, { target: { value: '3' } })
    expect(onCfg).not.toHaveBeenCalled()
  })

  it('defaults to 120 seconds when the backend sent no value', () => {
    render(<RoamingSettings rem={rem({ roamEnabled: true })} onCfg={vi.fn()} />)
    expect((screen.getByRole('spinbutton') as HTMLInputElement).value).toBe('120')
  })
})
