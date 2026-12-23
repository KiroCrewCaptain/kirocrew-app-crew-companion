/**
 * roamGestures — the small table of things the companion may do on arriving from an
 * autonomous walk. Pure (no React, no DOM) so the choice can be tested directly.
 */
import type { GhostAccessory } from './ghostAccessories'

/** Chance that an arrival plays a gesture at all. */
export const ARRIVAL_GESTURE_CHANCE = 0.35

export type RoamGestureId = 'sunglasses' | 'look' | 'coffee' | 'partyhat' | 'sleepy'

export interface RoamGesture {
  id: RoamGestureId
  /** How long the gesture is held before the companion goes back to normal. */
  holdMs: number
  /** Worn prop, for the accessory gestures. Skipped when the user already saved one. */
  prop?: Extract<GhostAccessory, 'sunglasses' | 'coffee' | 'partyhat'>
  nightOnly?: boolean
}

export const ROAM_GESTURES: ReadonlyArray<RoamGesture> = [
  { id: 'sunglasses', holdMs: 4_000, prop: 'sunglasses' },
  { id: 'look', holdMs: 2_500 },
  { id: 'coffee', holdMs: 5_000, prop: 'coffee' },
  { id: 'partyhat', holdMs: 5_000, prop: 'partyhat' },
  { id: 'sleepy', holdMs: 4_000, nightOnly: true },
]

export interface PickGestureInput {
  rand: () => number
  night: boolean
  /** Only the built-in ghost has props and an eye layer. */
  isDefaultPack: boolean
  /** The user already picked a prop in the gallery; do not override it visually. */
  hasSavedProp: boolean
}

/** The gestures allowed in this situation. */
export function eligibleGestures({ night, isDefaultPack, hasSavedProp }: Omit<PickGestureInput, 'rand'>): RoamGesture[] {
  if (!isDefaultPack) return []
  return ROAM_GESTURES.filter((g) => (!g.nightOnly || night) && !(g.prop && hasSavedProp))
}

/**
 * Decide what to do on arrival: `null` for nothing, else one eligible gesture.
 * Consumes one random number for the chance and one for the choice.
 */
export function pickGesture(input: PickGestureInput): RoamGesture | null {
  const pool = eligibleGestures(input)
  if (pool.length === 0) return null
  if (input.rand() >= ARRIVAL_GESTURE_CHANCE) return null
  return pool[Math.min(pool.length - 1, Math.floor(input.rand() * pool.length))]
}
