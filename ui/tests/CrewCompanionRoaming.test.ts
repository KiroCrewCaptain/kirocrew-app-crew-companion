/**
 * autonomous roaming, tested at the pure-function layer (gesture table,
 * interval, clamp, destination, stored settings), like walkMath.
 */
import { describe, it, expect } from 'vitest'
import {
  ARRIVAL_GESTURE_CHANCE,
  ROAM_GESTURES,
  eligibleGestures,
  pickGesture,
} from '../src/roamGestures'
import {
  ROAM_DEFAULT_SEC,
  ROAM_MARGIN_PX,
  ROAM_MAX_SEC,
  ROAM_MIN_SEC,
  ROAM_PET_PX,
  clampRoamSeconds,
  isNightHour,
  nextRoamDelayMs,
  pickRoamDestination,
  roamSettingsFromConfig,
} from '../src/useRoaming'

const seq = (...values: number[]) => {
  let i = 0
  return () => values[Math.min(i++, values.length - 1)]
}

describe('roam gestures', () => {
  const base = { night: false, isDefaultPack: true, hasSavedProp: false }

  it('does nothing on a custom pack', () => {
    expect(eligibleGestures({ ...base, isDefaultPack: false })).toEqual([])
    expect(pickGesture({ ...base, isDefaultPack: false, rand: () => 0 })).toBeNull()
  })

  it('offers sleepy only at night', () => {
    expect(eligibleGestures(base).map((g) => g.id)).not.toContain('sleepy')
    expect(eligibleGestures({ ...base, night: true }).map((g) => g.id)).toContain('sleepy')
  })

  it('skips accessory gestures when the user saved a prop', () => {
    const ids = eligibleGestures({ ...base, night: true, hasSavedProp: true }).map((g) => g.id)
    expect(ids).toEqual(['look', 'sleepy'])
  })

  it('plays a gesture only under the arrival chance', () => {
    expect(pickGesture({ ...base, rand: seq(ARRIVAL_GESTURE_CHANCE, 0) })).toBeNull()
    expect(pickGesture({ ...base, rand: seq(ARRIVAL_GESTURE_CHANCE - 0.01, 0) })?.id).toBe('sunglasses')
  })

  it('picks within the pool even for rand close to 1', () => {
    const last = eligibleGestures(base).at(-1)
    expect(pickGesture({ ...base, rand: seq(0, 0.9999) })).toBe(last)
  })

  it('holds the prop gestures for the documented times', () => {
    const hold = Object.fromEntries(ROAM_GESTURES.map((g) => [g.id, g.holdMs]))
    expect(hold.sunglasses).toBe(4_000)
    expect(hold.coffee).toBe(5_000)
    expect(hold.partyhat).toBe(5_000)
  })
})

describe('clampRoamSeconds', () => {
  it('clamps to the range and rounds', () => {
    expect(clampRoamSeconds(5)).toBe(ROAM_MIN_SEC)
    expect(clampRoamSeconds(99999)).toBe(ROAM_MAX_SEC)
    expect(clampRoamSeconds('45.6')).toBe(46)
  })

  it('returns the fallback for anything that is not a number', () => {
    expect(clampRoamSeconds('abc')).toBe(ROAM_DEFAULT_SEC)
    expect(clampRoamSeconds('')).toBe(ROAM_DEFAULT_SEC)
    expect(clampRoamSeconds(null, 77)).toBe(77)
    expect(clampRoamSeconds(undefined)).toBe(ROAM_DEFAULT_SEC)
    expect(clampRoamSeconds(NaN, 30)).toBe(30)
  })
})

describe('nextRoamDelayMs', () => {
  it('spans -30 % to +30 % of the interval by day', () => {
    expect(nextRoamDelayMs(100, false, 0)).toBe(70_000)
    expect(nextRoamDelayMs(100, false, 0.5)).toBe(100_000)
    expect(nextRoamDelayMs(100, false, 1)).toBe(130_000)
  })

  it('multiplies by four at night', () => {
    expect(nextRoamDelayMs(100, true, 0.5)).toBe(400_000)
  })

  it('treats 23:00 to 06:59 as night', () => {
    expect([22, 23, 0, 6, 7].map(isNightHour)).toEqual([false, true, true, true, false])
  })
})

describe('pickRoamDestination', () => {
  it('stays inside the margins at both extremes', () => {
    const w = 1440
    const h = 900
    expect(pickRoamDestination(w, h, () => 0)).toEqual({ x: ROAM_MARGIN_PX, y: ROAM_MARGIN_PX })
    expect(pickRoamDestination(w, h, () => 1)).toEqual({
      x: w - ROAM_PET_PX - ROAM_MARGIN_PX,
      y: h - ROAM_PET_PX - ROAM_MARGIN_PX,
    })
  })

  it('returns null when the overlay is too small', () => {
    expect(pickRoamDestination(ROAM_PET_PX + 2 * ROAM_MARGIN_PX, 900, () => 0.5)).toBeNull()
  })
})

describe('roamSettingsFromConfig', () => {
  it('is off at 120 seconds when the backend sent nothing', () => {
    expect(roamSettingsFromConfig(null)).toEqual({ enabled: false, everySec: ROAM_DEFAULT_SEC })
    expect(roamSettingsFromConfig({})).toEqual({ enabled: false, everySec: ROAM_DEFAULT_SEC })
  })

  it('reads the two backend fields and clamps the seconds', () => {
    expect(roamSettingsFromConfig({ roamEnabled: true, roamEverySec: 45 })).toEqual({ enabled: true, everySec: 45 })
    expect(roamSettingsFromConfig({ roamEnabled: true, roamEverySec: 4 }).everySec).toBe(ROAM_MIN_SEC)
    expect(roamSettingsFromConfig({ roamEnabled: true, roamEverySec: 99999 }).everySec).toBe(ROAM_MAX_SEC)
  })

  it('only the boolean true turns it on', () => {
    expect(roamSettingsFromConfig({ roamEnabled: 'true' }).enabled).toBe(false)
    expect(roamSettingsFromConfig({ roamEnabled: 1 }).enabled).toBe(false)
  })
})
