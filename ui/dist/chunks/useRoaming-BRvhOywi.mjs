import { useEffect, useRef } from "react";
// src/walkMath.ts
/** Which way the art faces for a leg from `fromX` to `toX` (−1 = left, 1 = right). */
function walkDirFor(fromX, toX) {
	return toX < fromX ? -1 : 1;
}
/**
* Body tilt in degrees for a walk leg, clamped to ±6. Only diagonal legs tilt; a
* straight horizontal or vertical leg stays upright — the desktop app treats the
* 30–60° and 120–150° bands as diagonal.
*/
function walkTiltFor(fromX, fromY, toX, toY) {
	const angle = Math.atan2(toY - fromY, toX - fromX) * (180 / Math.PI);
	const absDeg = Math.abs(angle);
	return absDeg > 30 && absDeg < 60 || absDeg > 120 && absDeg < 150 ? Math.max(-6, Math.min(6, angle * .07)) : 0;
}
/** Walk duration in ms: 6ms per pixel of travel, never below 800ms. */
function walkDurationMs(fromX, fromY, toX, toY) {
	const dist = Math.hypot(toX - fromX, toY - fromY);
	return Math.max(800, dist * 6);
}
var ROAM_GESTURES = [
	{
		id: "sunglasses",
		holdMs: 4e3,
		prop: "sunglasses"
	},
	{
		id: "look",
		holdMs: 2500
	},
	{
		id: "coffee",
		holdMs: 5e3,
		prop: "coffee"
	},
	{
		id: "partyhat",
		holdMs: 5e3,
		prop: "partyhat"
	},
	{
		id: "sleepy",
		holdMs: 4e3,
		nightOnly: true
	}
];
/** The gestures allowed in this situation. */
function eligibleGestures({ night, isDefaultPack, hasSavedProp }) {
	if (!isDefaultPack) return [];
	return ROAM_GESTURES.filter((g) => (!g.nightOnly || night) && !(g.prop && hasSavedProp));
}
/**
* Decide what to do on arrival: `null` for nothing, else one eligible gesture.
* Consumes one random number for the chance and one for the choice.
*/
function pickGesture(input) {
	const pool = eligibleGestures(input);
	if (pool.length === 0) return null;
	if (input.rand() >= .35) return null;
	return pool[Math.min(pool.length - 1, Math.floor(input.rand() * pool.length))];
}
var ROAM_MAX_SEC = 3600;
var JITTER = .3;
var NIGHT_FACTOR = 4;
/** How often a walk in progress re-checks its gates. */
var WALK_WATCH_MS = 400;
/** While roaming is off, how often the hook looks again at the backend switch. */
var DISABLED_POLL_MS = 5e3;
/** Whole seconds inside [10, 3600]; anything that is not a number gives `fallback`. */
function clampRoamSeconds(raw, fallback = 120) {
	const n = raw === null || raw === void 0 || typeof raw === "string" && raw.trim() === "" ? NaN : Number(raw);
	if (!Number.isFinite(n)) return fallback;
	return Math.min(ROAM_MAX_SEC, Math.max(10, Math.round(n)));
}
/** True from 23:00 to 06:59, the same window as useIdleFidget.ts:66. */
function isNightHour(hour) {
	return hour >= 23 || hour < 7;
}
/** Delay until the next tick: everySec ±30 % jitter, times 4 at night. `rand` is in [0, 1). */
function nextRoamDelayMs(everySec, night, rand) {
	const jitter = .7 + rand * 2 * JITTER;
	return Math.round(everySec * 1e3 * jitter * (night ? NIGHT_FACTOR : 1));
}
/** A random point inside the overlay, or `null` when it is too small for the margins. */
function pickRoamDestination(width, height, rand) {
	const spanX = width - 128 - 96;
	const spanY = height - 128 - 96;
	if (spanX <= 0 || spanY <= 0) return null;
	return {
		x: Math.round(48 + rand() * spanX),
		y: Math.round(48 + rand() * spanY)
	};
}
/** The roaming settings out of a backend config payload; missing or invalid means off / 120. */
function roamSettingsFromConfig(config) {
	return {
		enabled: config?.roamEnabled === true,
		everySec: clampRoamSeconds(config?.roamEverySec)
	};
}
var ROAM_OFF = {
	enabled: false,
	everySec: 120
};
function useRoaming(opts) {
	const optsRef = useRef(opts);
	optsRef.current = opts;
	/** Set when a roam walk is requested; cleared on arrival or when it never started. */
	const roamingRef = useRef(false);
	/** True once `isWalking` was seen true for the walk in `roamingRef`. */
	const startedRef = useRef(false);
	const watchRef = useRef(null);
	const gestureTimer = useRef(null);
	const stopWatch = () => {
		if (watchRef.current !== null) clearInterval(watchRef.current);
		watchRef.current = null;
	};
	const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
	useEffect(() => {
		let alive = true;
		let timer;
		let settings = ROAM_OFF;
		const schedule = () => {
			const delay = settings.enabled ? nextRoamDelayMs(settings.everySec, isNightHour((/* @__PURE__ */ new Date()).getHours()), Math.random()) : DISABLED_POLL_MS;
			timer = setTimeout(() => {
				tick();
			}, delay);
		};
		const startWatch = () => {
			stopWatch();
			watchRef.current = setInterval(() => {
				const cur = optsRef.current;
				if (!startedRef.current && !cur.isWalking) {
					roamingRef.current = false;
					stopWatch();
					return;
				}
				if (cur.keepGoing() && !reducedMotion()) return;
				roamingRef.current = false;
				stopWatch();
				cur.cancelWalk();
			}, WALK_WATCH_MS);
		};
		const tick = async () => {
			try {
				settings = await optsRef.current.readSettings();
			} catch {
				settings = ROAM_OFF;
			}
			if (!alive) return;
			const o = optsRef.current;
			if (settings.enabled && !roamingRef.current && !reducedMotion() && o.canStart()) {
				const dest = pickRoamDestination(window.innerWidth, window.innerHeight, Math.random);
				const from = o.getPos();
				if (dest && Math.hypot(dest.x - from.x, dest.y - from.y) >= 5) {
					startedRef.current = false;
					roamingRef.current = true;
					o.walkTo(dest.x, dest.y);
					startWatch();
				}
			}
			schedule();
		};
		schedule();
		return () => {
			alive = false;
			clearTimeout(timer);
			stopWatch();
			if (gestureTimer.current !== null) clearTimeout(gestureTimer.current);
		};
	}, []);
	useEffect(() => {
		if (!roamingRef.current) return;
		if (opts.isWalking) {
			startedRef.current = true;
			return;
		}
		if (!startedRef.current) return;
		roamingRef.current = false;
		startedRef.current = false;
		stopWatch();
		const o = optsRef.current;
		if (!o.canStart() || reducedMotion()) return;
		const gesture = pickGesture({
			rand: Math.random,
			night: isNightHour((/* @__PURE__ */ new Date()).getHours()),
			isDefaultPack: o.getIsDefaultPack(),
			hasSavedProp: o.getSavedProp() !== "none"
		});
		if (!gesture) return;
		if (gestureTimer.current !== null) clearTimeout(gestureTimer.current);
		if (gesture.prop) {
			o.setCelebrateProp(gesture.prop);
			gestureTimer.current = setTimeout(() => optsRef.current.setCelebrateProp(null), gesture.holdMs);
		} else if (gesture.id === "look") {
			o.setMood("curious");
			o.playFidget("look", gesture.holdMs);
		} else {
			o.setMood("sleepy");
			gestureTimer.current = setTimeout(() => optsRef.current.setMood("neutral"), gesture.holdMs);
		}
	}, [opts.isWalking]);
}
export { walkDurationMs as a, walkDirFor as i, roamSettingsFromConfig as n, walkTiltFor as o, useRoaming as r, ROAM_MAX_SEC as t };
