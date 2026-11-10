import { useEffect, useState } from 'react';
import { create } from 'zustand';
import { PanelAction } from './panel/PanelAction';
import { NativeCheckpoint } from './NativeCheckpoint';
import {
  beginSessionOperation,
  endSessionOperation,
  useCheckpointBlocked,
  useCheckpointStopBlocked,
} from '../stores/useCheckpointStore';
import { NativeSyncControls } from './NativeSyncControls';
import { NormalFacePhoto } from './NormalFacePhoto';
import { openTesterPage, returnToTesterPage } from '../utils/testerPage';
import './FreePlayControls.css';

// free play's exposure ladder, as the kiosk reports it (free_play_ladder.progress_from_state)
interface ExposureStudy {
  phase: string;
  text: string;
  changing?: boolean;
  rung?: { rung_id: string } | null;
}

interface FreePlayState {
  enabled: boolean;
  session_mode?: 'normal_native';
  tester_id?: string;
  run_id?: string;
  phase?: string;
  geometry_unverified?: boolean;
  bundle?: { name: string; path?: string; download_url?: string } | null;
  error?: string | null;
  exposure_study?: ExposureStudy | null;
  paused?: { cause: string; photo_target?: Record<string, unknown> } | null;
  tester_url?: string | null;
  native_sync_enabled?: boolean;
}

const useFreePlayStore = create<{ state: FreePlayState | null; revision: number }>(() => ({
  state: null,
  revision: 0,
}));
const setFreePlay = (update: (previous: FreePlayState | null) => FreePlayState | null) =>
  useFreePlayStore.setState((store) => ({ state: update(store.state), revision: store.revision + 1 }));

// decision 3 (19 Oct): the tester sends the package from the tester page, never from here
const SEND_FROM = 'send it from the tester page (step 8)';

export function FreePlayStatus({
  state,
  busy = false,
  onAction,
}: {
  state: FreePlayState | null;
  busy?: boolean;
  onAction: (action: 'stop' | 'close') => void;
}) {
  const checkpointBlocked = useCheckpointStopBlocked();
  if (!state?.enabled) return null;
  const ready = state.phase === 'ready';
  const waiting =
    (state.native_sync_enabled && checkpointBlocked) ||
    busy ||
    state.phase === 'stopping' ||
    state.phase === 'packaging';
  // once acquisition stops the ready light no longer describes anything: the
  // controls take its band, so "Package ready" and the file name read in full
  const finished = ['stopping', 'packaging', 'ready'].includes(state.phase ?? '');
  return (
    <div
      className={
        finished
          ? 'free-play free-play--finished'
          : state.native_sync_enabled
            ? 'free-play free-play--native'
            : 'free-play'
      }
      aria-label="Free play"
    >
      <div className="free-play__status" role="status" aria-live="polite">
        {!finished && state.native_sync_enabled ? (
          <NativeSyncControls paused={!!state.paused} />
        ) : (
          <>
            <strong className={ready ? 'free-play__ready' : undefined}>
              {ready
                ? state.bundle?.name
                  ? state.session_mode === 'normal_native'
                    ? `Session saved: ${state.bundle.name}`
                    : `Package ready: ${state.bundle.name} · ${SEND_FROM}`
                  : state.session_mode === 'normal_native'
                    ? 'Session saved'
                    : `Package ready · ${SEND_FROM}`
                : state.phase === 'recording'
                  ? state.paused
                    ? 'Free play: paused'
                    : 'Sound baseline'
                  : waiting
                    ? 'Stopping and packaging…'
                    : 'Free play needs attention'}
            </strong>
            {state.geometry_unverified && !finished ? <span>Geometry unverified</span> : null}
            {state.exposure_study?.text && !finished ? (
              <span className="free-play__study">{state.exposure_study.text}</span>
            ) : null}
            {state.error ? <span role="alert">{state.error}</span> : null}
            {ready && state.session_mode === 'normal_native' && state.bundle?.download_url ? (
              <a className="free-play__download" href={state.bundle.download_url} download>
                Save session
              </a>
            ) : null}
          </>
        )}
      </div>
      <button
        type="button"
        className={ready ? undefined : 'free-play__stop'}
        disabled={waiting}
        onClick={() => onAction(ready ? 'close' : 'stop')}
      >
        {busy ? 'Please wait…' : ready ? 'Done' : state.phase === 'error' ? 'Try again' : 'Stop & package'}
      </button>
    </div>
  );
}

/**
 * The face photo, in the Live header beside Change club. The way back to the tester
 * page (setup, a new aim) is the Tester button beside the ready light (TesterButton.tsx).
 */
export function FreePlayActionsView({
  state,
  busy = false,
  onPhoto,
  onResume,
  onNextExposure,
}: {
  state: FreePlayState | null;
  busy?: boolean;
  onPhoto: () => void;
  onResume: () => void;
  onNextExposure?: () => void;
}) {
  const checkpointBlocked = useCheckpointBlocked();
  if (!state?.enabled || state.phase !== 'recording') return null;
  return state.paused ? (
    <PanelAction
      variant="secondary"
      disabled={busy || (state.native_sync_enabled && checkpointBlocked)}
      onClick={onResume}
    >
      Resume
    </PanelAction>
  ) : (
    <>
      {state.exposure_study?.phase === 'ladder' && state.exposure_study.rung && onNextExposure ? (
        <PanelAction
          className="free-play__next"
          variant="secondary"
          disabled={busy || (state.native_sync_enabled && checkpointBlocked) || state.exposure_study.changing}
          onClick={onNextExposure}
        >
          Next exposure
        </PanelAction>
      ) : null}
      <PanelAction
        variant="secondary"
        disabled={busy || (state.native_sync_enabled && checkpointBlocked) || state.exposure_study?.changing}
        aria-label="Photograph the face"
        onClick={onPhoto}
      >
        Face photo
      </PanelAction>
    </>
  );
}

async function postFreePlay(path: string, body: object, failure: string): Promise<FreePlayState> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(10000),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error || failure);
  return answer;
}

export function FreePlayActions() {
  const state = useFreePlayStore((store) => store.state);
  const [busy, setBusy] = useState(false);
  async function nextExposure() {
    const rungId = state?.exposure_study?.rung?.rung_id;
    if (busy || !rungId || !beginSessionOperation('exposure')) return;
    setBusy(true);
    try {
      const answer = await postFreePlay(
        '/api/free-play/next-exposure',
        { rung_id: rungId, tester_id: state?.tester_id, run_id: state?.run_id },
        'Could not change exposure'
      );
      setFreePlay((previous) =>
        previous ? { ...previous, exposure_study: answer.exposure_study, error: null } : previous
      );
    } catch (error) {
      setFreePlay((previous) => (previous ? { ...previous, error: String(error) } : previous));
    } finally {
      endSessionOperation('exposure');
      setBusy(false);
    }
  }
  async function pause(action: 'pause' | 'resume') {
    if (busy || !beginSessionOperation(action)) return;
    setBusy(true);
    try {
      const answer = await postFreePlay(
        `/api/free-play/${action}`,
        action === 'pause' ? { cause: 'photo' } : {},
        'The kiosk did not answer'
      );
      setFreePlay((previous) => (previous ? { ...previous, paused: answer.paused ?? null, error: null } : previous));
      if (action === 'pause' && state?.session_mode !== 'normal_native')
        openTesterPage(state?.tester_url, '#free-play-photo');
    } catch (error) {
      setFreePlay((previous) => (previous ? { ...previous, error: String(error) } : previous));
    } finally {
      endSessionOperation(action);
      setBusy(false);
    }
  }
  return (
    <>
      {state?.session_mode === 'normal_native' && state.phase === 'recording' && state.paused?.cause === 'photo' ? (
        <NormalFacePhoto
          key={JSON.stringify(state.paused.photo_target)}
          target={state.paused.photo_target}
          onComplete={(answer) =>
            setFreePlay((previous) =>
              previous?.session_mode === 'normal_native' &&
              previous.phase === 'recording' &&
              previous.run_id === state.run_id &&
              previous.paused?.cause === 'photo' &&
              JSON.stringify(previous.paused.photo_target) === JSON.stringify(state.paused?.photo_target)
                ? { ...previous, paused: answer.paused ?? null, error: null }
                : previous
            )
          }
        />
      ) : null}
      {state?.enabled && state.phase === 'recording' && state.native_sync_enabled && state.run_id && state.tester_id ? (
        <NativeCheckpoint key={`${state.tester_id}:${state.run_id}`} testerId={state.tester_id} runId={state.run_id} />
      ) : null}
      <FreePlayActionsView
        state={state}
        busy={busy}
        onPhoto={() => void pause('pause')}
        onResume={() => void pause('resume')}
        onNextExposure={() => void nextExposure()}
      />
    </>
  );
}

export function FreePlayControls() {
  const state = useFreePlayStore((store) => store.state);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let controller: AbortController;
    async function poll() {
      const revision = useFreePlayStore.getState().revision;
      controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 5000);
      try {
        const response = await fetch('/api/free-play', { signal: controller.signal, cache: 'no-store' });
        const body: FreePlayState = await response.json();
        if (!active) return;
        if (!response.ok) throw new Error(body.error || 'Session status unavailable');
        if (useFreePlayStore.getState().revision === revision) setFreePlay(() => body);
        if (!body.enabled) return;
      } catch (error) {
        if (active) setFreePlay((previous) => (previous ? { ...previous, error: String(error) } : null));
      } finally {
        clearTimeout(timeout);
      }
      if (active) timer = setTimeout(() => void poll(), 1500);
    }
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
      controller?.abort();
    };
  }, []);
  async function action(action: 'stop' | 'close') {
    if (busy || !beginSessionOperation(action)) return;
    setBusy(true);
    try {
      const body = await postFreePlay('/api/free-play', { action }, 'Could not finish the session');
      if (action === 'stop' || state?.session_mode === 'normal_native') setFreePlay(() => body);
      // the tester page lent this window: it shows the packaging and step 8 from here, and
      // after Done the kiosk this window shows is gone
      if (state?.session_mode !== 'normal_native') returnToTesterPage(body.tester_url ?? state?.tester_url);
    } catch (error) {
      setFreePlay((previous) => (previous ? { ...previous, error: String(error) } : null));
    } finally {
      endSessionOperation(action);
      setBusy(false);
    }
  }
  return <FreePlayStatus state={state} busy={busy} onAction={(choice) => void action(choice)} />;
}
