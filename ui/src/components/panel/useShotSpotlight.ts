import { useEffect, useState } from 'react';
import type { LiveViewMode } from '../../stores/useLiveViewStore';

/**
 * The shot whose spotlight has already been shown and closed. It lives outside
 * the hook because LivePanel unmounts when another tab opens: without it,
 * coming back to Live while the shot still counts as new would open the same
 * spotlight again, and Timed would run its full duration a second time.
 * Only the latest shot can be new, so one key is enough.
 */
let closedShotKey: string | null = null;

export function rememberSpotlightClosed(shotKey: string | null): void {
  if (shotKey !== null) {
    closedShotKey = shotKey;
  }
}

export function isSpotlightClosed(shotKey: string | null): boolean {
  return shotKey !== null && shotKey === closedShotKey;
}

/** A new shot whose spotlight has not been shown and closed yet. */
export function isFreshShot(isNewShot: boolean, shotKey: string | null): boolean {
  return isNewShot && !isSpotlightClosed(shotKey);
}

/**
 * An open spotlight shows only while the shot on screen is the one it opened
 * for. The panel stays mounted when that shot is deleted elsewhere, and the
 * spotlight would otherwise show the previous shot's numbers.
 */
export function isSpotlightShowing(open: boolean, openedFor: string | null, shotKey: string | null): boolean {
  return open && shotKey === openedFor;
}

/** Test hook: forget the closed shot. */
export function resetSpotlightMemory(): void {
  closedShotKey = null;
}

export function shouldOpenSpotlight(mode: LiveViewMode, isNewShot: boolean): boolean {
  return isNewShot && mode !== 'tiles';
}

export function createSpotlightController(
  mode: LiveViewMode,
  durationMs: number,
  isNewShot: boolean,
  hide: () => void
): { openInitially: boolean; start: () => () => void } {
  const openInitially = shouldOpenSpotlight(mode, isNewShot);
  return {
    openInitially,
    start: () => {
      if (!openInitially || mode !== 'timed') {
        return () => {};
      }
      const timer = setTimeout(hide, durationMs);
      return () => clearTimeout(timer);
    },
  };
}

/**
 * @param shotKey Identity of the shot on screen (its timestamp), or null when
 *   there is none. A shot's spotlight is shown once: after a tap, the timer or
 *   leaving Live, the same shot does not open it again.
 */
export function useShotSpotlight(mode: LiveViewMode, durationMs: number, isNewShot: boolean, shotKey: string | null) {
  // Freeze mode, duration and the shot for this hook instance. LivePanel
  // remounts on a new shot, so menu changes apply then; an overlay already on
  // screen is left alone.
  const [instanceShotKey] = useState(shotKey);
  const [fresh] = useState(() => isFreshShot(isNewShot, shotKey));
  const [open, setOpen] = useState(() => shouldOpenSpotlight(mode, fresh));
  const close = () => {
    rememberSpotlightClosed(instanceShotKey);
    setOpen(false);
  };
  const [controller] = useState(() => createSpotlightController(mode, durationMs, fresh, close));

  useEffect(() => {
    const stop = controller.start();
    return () => {
      stop();
      // Leaving Live (or a newer shot replacing this panel) ends this spotlight.
      if (controller.openInitially) {
        rememberSpotlightClosed(instanceShotKey);
      }
    };
  }, [controller, instanceShotKey]);

  return { open: isSpotlightShowing(open, instanceShotKey, shotKey), dismiss: close };
}
