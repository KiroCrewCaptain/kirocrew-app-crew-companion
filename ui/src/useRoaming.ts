/**
 * useRoaming — the companion wanders to a random spot of its overlay now and then.
 *
 * It is driven entirely through
 * callbacks, so pet.tsx only needs one call site. It reuses `walkTo` (useWalking.ts:40),
 * so the walk animation, tilt and `handleWalkEnd` position saving are the existing ones.
 *
 * The settings live in the backend config next to the break interval: the settings
 * page POSTs them to `/reminders/config` (CrewCompanionPage.tsx `setReminderCfg`) and
 * the overlay reads them with `petBridge.getCrewCompanionConfig` (petBridge.ts:595,
 * the same read pet.tsx:384 does). The hook asks for them on every tick, so a change
 * made in the settings page reaches the overlay at the next tick, with no shared
 * browser storage between the two windows.
 */
import { useEffect, useRef } from 'react'
import { WALK_MIN_DIST } from './walkMath'
import { pickGesture } from './roamGestures'
import type { GhostAccessory } from './ghostAccessories'
import type { PetAnim } from './petAnim'
import type { PetMood } from './types'

export const ROAM_MIN_SEC = 10
export const ROAM_MAX_SEC = 3600
export const ROAM_DEFAULT_SEC = 120
/** Keeps the destination clear of the 40 px docking band (pet.tsx handleWalkEnd). */
export const ROAM_MARGIN_PX = 48
/** The avatar's box, same value as `PET_PX` in pet.tsx (not exported there). */
export const ROAM_PET_PX = 128
const JITTER = 0.3
const NIGHT_FACTOR = 4
/** How often a walk in progress re-checks its gates. */
const WALK_WATCH_MS = 400
/** While roaming is off, how often the hook looks again at the backend switch. */
const DISABLED_POLL_MS = 5_000

// ── pure helpers ───────────────────────────────────────────────────────────

/** Whole seconds inside [10, 3600]; anything that is not a number gives `fallback`. */
export function clampRoamSeconds(raw: unknown, fallback = ROAM_DEFAULT_SEC): number {
  const n = raw === null || raw === undefined || (typeof raw === 'string' && raw.trim() === '') ? NaN : Number(raw)
  if (!Number.isFinite(n)) return fallback
  return Math.min(ROAM_MAX_SEC, Math.max(ROAM_MIN_SEC, Math.round(n)))
}

/** True from 23:00 to 06:59, the same window as useIdleFidget.ts:66. */
export function isNightHour(hour: number): boolean {
  return hour >= 23 || hour < 7
}

/** Delay until the next tick: everySec ±30 % jitter, times 4 at night. `rand` is in [0, 1). */
export function nextRoamDelayMs(everySec: number, night: boolean, rand: number): number {
  const jitter = 1 - JITTER + rand * 2 * JITTER
  return Math.round(everySec * 1000 * jitter * (night ? NIGHT_FACTOR : 1))
}

/** A random point inside the overlay, or `null` when it is too small for the margins. */
export function pickRoamDestination(
  width: number,
  height: number,
  rand: () => number,
): { x: number; y: number } | null {
  const spanX = width - ROAM_PET_PX - 2 * ROAM_MARGIN_PX
  const spanY = height - ROAM_PET_PX - 2 * ROAM_MARGIN_PX
  if (spanX <= 0 || spanY <= 0) return null
  return {
    x: Math.round(ROAM_MARGIN_PX + rand() * spanX),
    y: Math.round(ROAM_MARGIN_PX + rand() * spanY),
  }
}

export interface RoamSettings { enabled: boolean; everySec: number }

/** The roaming settings out of a backend config payload; missing or invalid means off / 120. */
export function roamSettingsFromConfig(config: Record<string, unknown> | null | undefined): RoamSettings {
  return {
    enabled: config?.roamEnabled === true,
    everySec: clampRoamSeconds(config?.roamEverySec),
  }
}

// ── hook ───────────────────────────────────────────────────────────────────

export interface RoamingOptions {
  /** `isWalking` from useWalking; its fall back to false is how arrival is noticed. */
  isWalking: boolean
  /** Reads the current settings from the backend config; a failure means "off". */
  readSettings: () => Promise<RoamSettings>
  /** Whole gate for starting: the upstream `free` (docked is fine) plus no bubble / panel / gallery. */
  canStart: () => boolean
  /** The same gate without the walking term, re-checked while a roam walk is running. */
  keepGoing: () => boolean
  getPos: () => { x: number; y: number }
  walkTo: (x: number, y: number) => void
  cancelWalk: () => void
  setMood: (m: PetMood) => void
  playFidget: (anim: PetAnim, holdMs: number) => void
  setCelebrateProp: (p: GhostAccessory | null) => void
  getIsDefaultPack: () => boolean
  getSavedProp: () => GhostAccessory
}

const ROAM_OFF: RoamSettings = { enabled: false, everySec: ROAM_DEFAULT_SEC }

export function useRoaming(opts: RoamingOptions): void {
  const optsRef = useRef(opts); optsRef.current = opts
  /** Set when a roam walk is requested; cleared on arrival or when it never started. */
  const roamingRef = useRef(false)
  /** True once `isWalking` was seen true for the walk in `roamingRef`. */
  const startedRef = useRef(false)
  const watchRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const gestureTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const stopWatch = () => {
    if (watchRef.current !== null) clearInterval(watchRef.current)
    watchRef.current = null
  }

  const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false

  useEffect(() => {
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let settings: RoamSettings = ROAM_OFF

    const schedule = () => {
      const delay = settings.enabled
        ? nextRoamDelayMs(settings.everySec, isNightHour(new Date().getHours()), Math.random())
        : DISABLED_POLL_MS
      timer = setTimeout(() => { void tick() }, delay)
    }
    const startWatch = () => {
      stopWatch()
      watchRef.current = setInterval(() => {
        const cur = optsRef.current
        // The walk never began (walkTo returned without moving): forget it.
        if (!startedRef.current && !cur.isWalking) {
          roamingRef.current = false
          stopWatch()
          return
        }
        if (cur.keepGoing() && !reducedMotion()) return
        roamingRef.current = false
        stopWatch()
        cur.cancelWalk()
      }, WALK_WATCH_MS)
    }
    const tick = async () => {
      try {
        settings = await optsRef.current.readSettings()
      } catch {
        settings = ROAM_OFF
      }
      if (!alive) return
      const o = optsRef.current
      if (settings.enabled && !roamingRef.current && !reducedMotion() && o.canStart()) {
        const dest = pickRoamDestination(window.innerWidth, window.innerHeight, Math.random)
        const from = o.getPos()
        if (dest && Math.hypot(dest.x - from.x, dest.y - from.y) >= WALK_MIN_DIST) {
          startedRef.current = false
          roamingRef.current = true
          o.walkTo(dest.x, dest.y)
          startWatch()
        }
      }
      schedule()
    }
    schedule()
    return () => {
      alive = false
      clearTimeout(timer)
      stopWatch()
      if (gestureTimer.current !== null) clearTimeout(gestureTimer.current)
    }
  }, [])

  // The walk we started: first it is seen walking, then it ends (finished or cancelled).
  useEffect(() => {
    if (!roamingRef.current) return
    if (opts.isWalking) { startedRef.current = true; return }
    if (!startedRef.current) return
    roamingRef.current = false
    startedRef.current = false
    stopWatch()
    const o = optsRef.current
    if (!o.canStart() || reducedMotion()) return
    const gesture = pickGesture({
      rand: Math.random,
      night: isNightHour(new Date().getHours()),
      isDefaultPack: o.getIsDefaultPack(),
      hasSavedProp: o.getSavedProp() !== 'none',
    })
    if (!gesture) return
    if (gestureTimer.current !== null) clearTimeout(gestureTimer.current)
    if (gesture.prop) {
      o.setCelebrateProp(gesture.prop)
      gestureTimer.current = setTimeout(() => optsRef.current.setCelebrateProp(null), gesture.holdMs)
    } else if (gesture.id === 'look') {
      // No curious mood here: its own motion outranks a fidget (petAnim.ts activeAnimFor).
      o.playFidget('look', gesture.holdMs)
    } else {
      o.setMood('sleepy')
      gestureTimer.current = setTimeout(() => optsRef.current.setMood('neutral'), gesture.holdMs)
    }
  }, [opts.isWalking])
}
