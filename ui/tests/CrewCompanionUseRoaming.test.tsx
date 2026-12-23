/**
 * the roaming hook with fake timers and fake callbacks.
 *
 * Covers what the pure tests cannot: the settings are read from the backend config
 * on every tick (not from browser storage), a walk that never starts is forgotten,
 * a gate closing mid-walk cancels it, and the arrival gesture follows a real walk.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook } from '@testing-library/react'

import { useRoaming, type RoamingOptions, type RoamSettings } from '../src/useRoaming'

function options(over: Partial<RoamingOptions> = {}): RoamingOptions {
  return {
    isWalking: false,
    readSettings: vi.fn(async (): Promise<RoamSettings> => ({ enabled: true, everySec: 120 })),
    canStart: () => true,
    keepGoing: () => true,
    getPos: () => ({ x: 0, y: 0 }),
    walkTo: vi.fn(),
    cancelWalk: vi.fn(),
    setMood: vi.fn(),
    playFidget: vi.fn(),
    setCelebrateProp: vi.fn(),
    getIsDefaultPack: () => true,
    getSavedProp: () => 'none',
    ...over,
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(Math, 'random').mockReturnValue(0)
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('useRoaming', () => {
  it('reads the settings from the backend on each tick and walks when enabled', async () => {
    const o = options()
    renderHook(() => useRoaming(o))
    await vi.advanceTimersByTimeAsync(5_000)
    expect(o.readSettings).toHaveBeenCalledTimes(1)
    expect(o.walkTo).toHaveBeenCalledTimes(1)
  })

  it('does not walk while the backend says it is off, and keeps asking', async () => {
    const o = options({ readSettings: vi.fn(async () => ({ enabled: false, everySec: 120 })) })
    renderHook(() => useRoaming(o))
    await vi.advanceTimersByTimeAsync(15_000)
    expect(o.walkTo).not.toHaveBeenCalled()
    expect((o.readSettings as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('treats a failing read as off', async () => {
    const o = options({ readSettings: vi.fn(async () => { throw new Error('offline') }) })
    renderHook(() => useRoaming(o))
    await vi.advanceTimersByTimeAsync(5_000)
    expect(o.walkTo).not.toHaveBeenCalled()
  })

  it('does not start while a gate is closed', async () => {
    const o = options({ canStart: () => false })
    renderHook(() => useRoaming(o))
    await vi.advanceTimersByTimeAsync(5_000)
    expect(o.walkTo).not.toHaveBeenCalled()
  })

  it('cancels a walk in progress when a gate closes, and plays no gesture', async () => {
    let quiet = true
    const o = options({ keepGoing: () => quiet, canStart: () => quiet })
    const { rerender } = renderHook((p: RoamingOptions) => useRoaming(p), { initialProps: o })
    await vi.advanceTimersByTimeAsync(5_000)
    rerender({ ...o, isWalking: true })
    quiet = false
    await vi.advanceTimersByTimeAsync(500)
    expect(o.cancelWalk).toHaveBeenCalledTimes(1)
    rerender({ ...o, isWalking: false })
    expect(o.setCelebrateProp).not.toHaveBeenCalled()
    expect(o.setMood).not.toHaveBeenCalled()
  })

  it('forgets a walk that never started, so a later user walk plays no gesture', async () => {
    const o = options()
    const { rerender } = renderHook((p: RoamingOptions) => useRoaming(p), { initialProps: o })
    await vi.advanceTimersByTimeAsync(5_000)
    expect(o.walkTo).toHaveBeenCalledTimes(1)
    // isWalking never became true; the watcher notices and clears the request.
    await vi.advanceTimersByTimeAsync(500)
    rerender({ ...o, isWalking: true })
    rerender({ ...o, isWalking: false })
    expect(o.setCelebrateProp).not.toHaveBeenCalled()
    expect(o.cancelWalk).not.toHaveBeenCalled()
  })

  it('plays an arrival gesture after a walk that really started and ended', async () => {
    const o = options()
    const { rerender } = renderHook((p: RoamingOptions) => useRoaming(p), { initialProps: o })
    await vi.advanceTimersByTimeAsync(5_000)
    rerender({ ...o, isWalking: true })
    rerender({ ...o, isWalking: false })
    expect(o.setCelebrateProp).toHaveBeenCalledWith('sunglasses')
    await vi.advanceTimersByTimeAsync(4_000)
    expect(o.setCelebrateProp).toHaveBeenLastCalledWith(null)
  })

  it('plays look without a mood, whose own motion would hide it', async () => {
    // 0.3 is under the arrival chance and picks the second gesture, by day and by night.
    vi.mocked(Math.random).mockReturnValue(0.3)
    const o = options()
    const { rerender } = renderHook((p: RoamingOptions) => useRoaming(p), { initialProps: o })
    await vi.advanceTimersByTimeAsync(5_000)
    rerender({ ...o, isWalking: true })
    rerender({ ...o, isWalking: false })
    expect(o.playFidget).toHaveBeenCalledWith('look', 2_500)
    expect(o.setMood).not.toHaveBeenCalled()
  })

  it('skips accessory gestures when the user already wears a prop', async () => {
    const o = options({ getSavedProp: () => 'flower' })
    const { rerender } = renderHook((p: RoamingOptions) => useRoaming(p), { initialProps: o })
    await vi.advanceTimersByTimeAsync(5_000)
    rerender({ ...o, isWalking: true })
    rerender({ ...o, isWalking: false })
    expect(o.setCelebrateProp).not.toHaveBeenCalled()
  })
})
