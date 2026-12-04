/**
 * seasonalAccessory — the prop the default ghost wears on its own at certain times
 * of year, when the user has not picked one. Pure so the date boundaries can be
 * tested with an injected date.
 */
import type { GhostAccessory } from './ghostAccessories'

const DECEMBER = 11

/** The Santa hat all of December (local time); nothing from 1 January 00:00. */
export function seasonalAccessory(now: Date): Extract<GhostAccessory, 'santahat'> | null {
  return now.getMonth() === DECEMBER ? 'santahat' : null
}

/**
 * What the ghost wears: a temporary prop (celebration or roaming gesture) first,
 * then the one the user picked, then the seasonal one, else none.
 */
export function effectiveAccessory(
  celebrateProp: GhostAccessory | null,
  savedProp: GhostAccessory,
  now: Date,
): GhostAccessory {
  return celebrateProp ?? (savedProp !== 'none' ? savedProp : seasonalAccessory(now)) ?? 'none'
}

/** Milliseconds from *now* to the next local midnight, when the season can change. */
export function msUntilNextMidnight(now: Date): number {
  const next = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1)
  return next.getTime() - now.getTime()
}
