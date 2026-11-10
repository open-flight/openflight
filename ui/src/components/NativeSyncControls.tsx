import { useEffect, useRef, useState } from 'react';
import { beginSessionOperation, endSessionOperation, useCheckpointBlocked } from '../stores/useCheckpointStore';
import { useSystemStore } from '../stores/useSystemStore';

interface NativeState {
  enabled?: boolean;
  phase?: string;
  phase_token?: string;
  command_pending?: boolean;
  message?: string;
  manual_available?: boolean;
  paused?: unknown;
  trigger_policy?: { label: string };
}

export function NativeSyncControls({ paused = false }: { paused?: boolean }) {
  const checkpointBlocked = useCheckpointBlocked();
  const light = useSystemStore((store) => store.readyLight);
  const fault = light?.state === 'red' ? light.cause : null;
  const [state, setState] = useState<NativeState>({});
  const [busy, setBusy] = useState(false);
  const [fresh, setFresh] = useState(false);
  const [error, setError] = useState('');
  const [consumed, setConsumed] = useState<Set<string>>(() => new Set());
  const authority = useRef({ received: 0, busy: false, revision: 0, consumed: new Set<string>() });
  useEffect(() => {
    let active = true;
    let refreshing = false;
    async function refresh() {
      if (refreshing) return;
      refreshing = true;
      const revision = authority.current.revision;
      try {
        const response = await fetch('/api/native-sync', { cache: 'no-store', signal: AbortSignal.timeout(2000) });
        if (!response.ok) throw new Error('Native status unavailable');
        const answer: NativeState = await response.json();
        if (active && revision === authority.current.revision) {
          authority.current.received = Date.now();
          setState(answer);
          setFresh(true);
        }
      } catch {
        if (active) {
          authority.current.received = 0;
          setFresh(false);
        }
      } finally {
        refreshing = false;
      }
    }
    void refresh();
    const timer = setInterval(() => {
      if (Date.now() - authority.current.received > 2500) setFresh(false);
      void refresh();
    }, 1000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  if (!state.enabled) return null;
  const token = state.phase_token;
  const disabled =
    checkpointBlocked ||
    busy ||
    !fresh ||
    paused ||
    !!state.paused ||
    !!state.command_pending ||
    !token ||
    consumed.has(token);
  async function capture(action: 'next' | 'manual') {
    if (
      disabled ||
      authority.current.busy ||
      Date.now() - authority.current.received > 2500 ||
      !token ||
      authority.current.consumed.has(token)
    )
      return;
    if (!beginSessionOperation('native-capture')) return;
    authority.current.busy = true;
    authority.current.consumed.add(token);
    setConsumed(new Set(authority.current.consumed));
    setBusy(true);
    try {
      const response = await fetch(`/api/native-sync/${action}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ phase_token: token }),
        signal: AbortSignal.timeout(3000),
      });
      if (!response.ok) {
        if (response.status === 400 || response.status === 409) {
          // A refusal did not queue this request; only a later poll may authorize retry.
          authority.current.revision++;
          authority.current.received = 0;
          authority.current.consumed.delete(token);
          setConsumed(new Set(authority.current.consumed));
          setFresh(false);
        }
        throw new Error((await response.json()).error || 'Could not prepare capture');
      }
      setError('');
    } catch (failure) {
      setError(String(failure));
    } finally {
      endSessionOperation('native-capture');
      authority.current.busy = false;
      setBusy(false);
    }
  }
  return (
    <div className="native-sync" aria-label="Native capture controls">
      <span role={fault ? 'alert' : undefined} className={fault ? 'native-sync__fault' : undefined}>
        {fault ? (
          `Not ready: ${fault}`
        ) : (
          <>
            {state.trigger_policy?.label ? `${state.trigger_policy.label}: ` : ''}
            {paused || state.paused
              ? 'Paused; resume before capture.'
              : !fresh
                ? 'Native status unavailable; waiting for fresh status.'
                : state.message}
          </>
        )}
      </span>
      {state.phase === 'next' ? (
        <>
          <button
            type="button"
            disabled={disabled}
            onClick={() => void capture('next')}
            aria-label="Area empty; prepare next attempt"
          >
            Prepare capture
          </button>
          {state.manual_available === true ? (
            <button
              type="button"
              disabled={disabled}
              onClick={() => void capture('manual')}
              aria-label="No-swing diagnostic capture; self-trigger disabled"
            >
              No-swing diagnostic
            </button>
          ) : null}
        </>
      ) : null}
      {error ? <span role="alert">{error}</span> : null}
    </div>
  );
}
