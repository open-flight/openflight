import { useEffect, useRef, useState } from 'react';
import { useDragScroll } from '../hooks/useDragScroll';
import './NormalFacePhoto.css';

interface StartupState {
  enabled: boolean;
  phase: string;
  phase_token?: string;
  message?: string;
  setup_required?: boolean;
  can_accept_setup?: boolean;
}

const ACTIONS: Record<string, { action: string; label: string }> = {
  switches: { action: 'switches_set', label: 'Switches set' },
  reset: { action: 'reset_pressed', label: 'Reset pressed' },
  reassemble: { action: 'reassembled', label: 'Unit reassembled and positioned' },
};

export function NormalStartup({ setupOpen, onOpenSetup }: { setupOpen: boolean; onOpenSetup: () => void }) {
  const [state, setState] = useState<StartupState | null>(null);
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [consumed, setConsumed] = useState<Set<string>>(() => new Set());
  const pending = useRef(false);
  const received = useRef(0);
  const body = useRef<HTMLDivElement>(null);
  const drag = useDragScroll(body);
  useEffect(() => {
    let active = true;
    let polling = false;
    let unavailable = false;
    async function poll() {
      if (polling || unavailable) return;
      polling = true;
      try {
        const response = await fetch('/api/normal-native/startup', {
          cache: 'no-store',
          signal: AbortSignal.timeout(2000),
        });
        if (response.status === 404 && !received.current) {
          unavailable = true;
          return;
        }
        if (!response.ok) throw new Error('Startup status unavailable');
        const answer: StartupState = await response.json();
        if (active) {
          setState(answer);
          received.current = Date.now();
          setFresh(true);
        }
      } catch {
        if (active) setFresh(false);
      } finally {
        polling = false;
      }
    }
    void poll();
    const timer = setInterval(() => {
      if (Date.now() - received.current > 2500) setFresh(false);
      void poll();
    }, 1000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  if (!state?.enabled || (state.phase === 'ready' && !state.setup_required) || (setupOpen && state.phase === 'setup'))
    return null;
  const token = state.phase_token;
  const action =
    state.phase === 'setup' && state.can_accept_setup
      ? { action: 'accept_setup', label: 'Use measured setup and start session' }
      : ACTIONS[state.phase];
  const disabled = !fresh || busy || !token || consumed.has(token);
  async function confirm() {
    if (disabled || !action || !token || pending.current || Date.now() - received.current > 2500) return;
    pending.current = true;
    setConsumed((previous) => new Set(previous).add(token));
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/normal-native/startup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: action.action, phase_token: token }),
        signal: AbortSignal.timeout(10000),
      });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.error || 'Startup confirmation was refused');
      setFresh(false);
    } catch (failure) {
      setError(String(failure));
      setFresh(false);
      if (action.action === 'reassembled' || action.action === 'accept_setup') {
        setConsumed((previous) => {
          const next = new Set(previous);
          next.delete(token);
          return next;
        });
      }
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  return (
    <div className="normal-photo">
      <section className="normal-photo__dialog" role="dialog" aria-modal="true" aria-labelledby="normal-startup-title">
        <header>
          <h2 id="normal-startup-title">Start your session</h2>
        </header>
        <div className="normal-photo__body" ref={body} {...drag}>
          <p role="status">
            {fresh
              ? state.message || 'Preparing the sensors. Do not swing yet.'
              : 'Waiting for current sensor status. Do not swing yet.'}
          </p>
          {state.phase === 'setup' ? <p>Measure the hitting area in Setup before starting the session.</p> : null}
          {error ? <p role="alert">{error}</p> : null}
        </div>
        <footer>
          {state.phase === 'setup' ? (
            <button type="button" disabled={busy || !fresh} onClick={onOpenSetup}>
              Open setup
            </button>
          ) : (
            <span />
          )}
          {action ? (
            <button type="button" disabled={disabled} onClick={() => void confirm()}>
              {busy ? 'Please wait…' : action.label}
            </button>
          ) : null}
        </footer>
      </section>
    </div>
  );
}
