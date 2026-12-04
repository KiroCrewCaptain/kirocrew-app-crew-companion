/**
 * The Santa hat the default ghost wears on its own in December.
 * Dates are built in local time, so the boundaries hold in any time zone.
 */
import { describe, it, expect } from 'vitest'
import { effectiveAccessory, msUntilNextMidnight, seasonalAccessory } from '../src/seasonalAccessory'

describe('seasonalAccessory', () => {
  it('starts at 1 December 00:00 and ends at 1 January 00:00, local time', () => {
    expect(seasonalAccessory(new Date(2026, 10, 30, 23, 59, 59))).toBeNull()
    expect(seasonalAccessory(new Date(2026, 11, 1, 0, 0, 0))).toBe('santahat')
    expect(seasonalAccessory(new Date(2026, 11, 31, 23, 59, 59))).toBe('santahat')
    expect(seasonalAccessory(new Date(2027, 0, 1, 0, 0, 0))).toBeNull()
  })

  it('is off the rest of the year', () => {
    for (const month of [0, 3, 6, 10]) expect(seasonalAccessory(new Date(2027, month, 15))).toBeNull()
  })
})

describe('effectiveAccessory', () => {
  const december = new Date(2026, 11, 4, 13, 0)
  const july = new Date(2027, 6, 4, 13, 0)

  it('wears the Santa hat in December when the user picked nothing', () => {
    expect(effectiveAccessory(null, 'none', december)).toBe('santahat')
  })

  it('wears nothing outside December when the user picked nothing', () => {
    expect(effectiveAccessory(null, 'none', july)).toBe('none')
  })

  it("always lets the user's own choice win", () => {
    expect(effectiveAccessory(null, 'coffee', december)).toBe('coffee')
  })

  it('lets a temporary prop (celebration or gesture) override both', () => {
    expect(effectiveAccessory('partyhat', 'none', december)).toBe('partyhat')
    expect(effectiveAccessory('popper', 'coffee', december)).toBe('popper')
  })
})

describe('msUntilNextMidnight', () => {
  it('counts to the next local midnight', () => {
    expect(msUntilNextMidnight(new Date(2026, 11, 31, 23, 59, 0))).toBe(60_000)
    expect(msUntilNextMidnight(new Date(2026, 11, 31, 0, 0, 0))).toBe(24 * 3_600_000)
  })
})
