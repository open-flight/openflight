import { useEffect, useRef, useState } from 'react';
import { PanelAction } from './panel/PanelAction';
import { useDragScroll } from '../hooks/useDragScroll';
import {
  beginSessionOperation,
  endSessionOperation,
  useCheckpointStore,
  type CheckpointState,
} from '../stores/useCheckpointStore';
import './NativeCheckpoint.css';

export function NativeCheckpoint({ testerId, runId }: { testerId: string; runId: string }) {
  const { status, fresh, operation } = useCheckpointStore();
  const [open, setOpen] = useState(false);
  const [pollError, setPollError] = useState('');
  const [error, setError] = useState('');
  const [consumed, setConsumed] = useState<string[]>([]);
  const consumedRef = useRef(new Set<string>());
  const body = useRef<HTMLDivElement>(null);
  const drag = useDragScroll(body);
  useEffect(() => {
    let active = true;
    let polling = false;
    let owner: string | null = null;
    useCheckpointStore.setState({ enabled: true, fresh: false, status: null, received: 0 });
    async function refresh() {
      if (polling) return;
      polling = true;
      const version = useCheckpointStore.getState().revision;
      try {
        const response = await fetch(
          `/api/free-play/checkpoint?${new URLSearchParams({ tester_id: testerId, run_id: runId, ...(owner ? { owner_id: owner } : {}) })}`,
          { cache: 'no-store', signal: AbortSignal.timeout(2000) }
        );
        if (!response.ok) throw new Error('Checkpoint status unavailable');
        const answer: CheckpointState = await response.json();
        if (
          answer.run_id !== runId ||
          answer.tester_id !== testerId ||
          !answer.owner_id ||
          !answer.phase_token ||
          (owner && owner !== answer.owner_id)
        )
          throw new Error('Checkpoint identity changed; wait for the current run');
        if (
          answer.report &&
          (answer.report.run_id !== runId ||
            answer.report.owner_id !== answer.owner_id ||
            answer.report.checkpoint_id !== answer.checkpoint_id)
        )
          throw new Error('Report identity mismatch; waiting for the matching checkpoint');
        if (active && version === useCheckpointStore.getState().revision) {
          owner = answer.owner_id;
          setPollError('');
          useCheckpointStore.setState({ status: answer, fresh: true, received: Date.now() });
        }
      } catch (failure) {
        if (active && version === useCheckpointStore.getState().revision) {
          useCheckpointStore.setState({ fresh: false, received: 0 });
          setPollError(String(failure));
        }
      } finally {
        polling = false;
      }
    }
    void refresh();
    const timer = setInterval(() => {
      if (Date.now() - useCheckpointStore.getState().received > 2500) useCheckpointStore.setState({ fresh: false });
      void refresh();
    }, 1000);
    return () => {
      active = false;
      clearInterval(timer);
      useCheckpointStore.setState({ enabled: false, status: null, fresh: false, received: 0 });
    };
  }, [testerId, runId]);
  async function action(resume = false) {
    const current = useCheckpointStore.getState();
    const state = current.status;
    if (
      !state ||
      state.run_id !== runId ||
      state.tester_id !== testerId ||
      consumedRef.current.has(state.phase_token) ||
      (resume ? state.resume_available : state.checkpoint_available) !== true
    )
      return;
    const operationName = resume ? 'checkpoint-resume' : 'checkpoint-create';
    if (!beginSessionOperation(operationName, true)) return;
    consumedRef.current.add(state.phase_token);
    setConsumed([...consumedRef.current]);
    useCheckpointStore.setState({ fresh: false, received: 0 });
    setOpen(true);
    setError('');
    try {
      const response = await fetch(`/api/free-play/checkpoint${resume ? '/resume' : ''}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          tester_id: testerId,
          run_id: runId,
          owner_id: state.owner_id,
          phase_token: state.phase_token,
          ...(resume ? {} : { action: 'create', request_id: crypto.randomUUID() }),
        }),
        signal: AbortSignal.timeout(10000),
      });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.error || 'Checkpoint request refused');
    } catch (failure) {
      setError(String(failure));
    } finally {
      useCheckpointStore.setState({ fresh: false, received: 0 });
      endSessionOperation(operationName);
    }
  }
  const disabled = !fresh || !!operation || !status || consumed.includes(status.phase_token);
  const report = status?.report;
  const boundReport =
    report &&
    report.run_id === runId &&
    report.owner_id === status.owner_id &&
    report.checkpoint_id === status.checkpoint_id;
  const active = status && status.phase !== 'idle';
  function artifactUrl(kind: 'snapshot' | 'report') {
    const path = status?.artifacts?.[kind];
    if (!path || !fresh || !status?.snapshot_sealed || (kind === 'report' && !boundReport)) return null;
    try {
      const url = new URL(path, window.location.origin);
      const file = kind === 'snapshot' ? 'snapshot.zip' : 'report.json';
      if (
        url.origin !== window.location.origin ||
        url.pathname !== `/api/free-play/checkpoint/artifact/${file}` ||
        url.searchParams.get('tester_id') !== testerId ||
        url.searchParams.get('run_id') !== runId ||
        url.searchParams.get('owner_id') !== status.owner_id ||
        url.searchParams.get('checkpoint_id') !== status.checkpoint_id
      )
        return null;
      return url.href;
    } catch {
      return null;
    }
  }
  const snapshotUrl = artifactUrl('snapshot');
  const reportUrl = artifactUrl('report');

  return (
    <>
      <PanelAction
        className="native-checkpoint__launch"
        aria-label={active ? 'View checkpoint report' : 'Create session checkpoint'}
        variant="secondary"
        disabled={!!operation || (!active && (disabled || !status?.checkpoint_available))}
        onClick={() => (active ? setOpen(true) : void action())}
      >
        Checkpoint
      </PanelAction>
      {open ? (
        <div className="native-checkpoint" role="presentation">
          <section
            className="native-checkpoint__dialog"
            role="dialog"
            aria-modal="true"
            aria-label="Native session checkpoint"
          >
            <header>
              <h2>Session checkpoint</h2>
              <button type="button" onClick={() => setOpen(false)}>
                Back to shots
              </button>
            </header>
            <div className="native-checkpoint__body" ref={body} {...drag}>
              <p role="status">
                {!fresh
                  ? 'Waiting for fresh checkpoint status.'
                  : status?.phase === 'idle' || status?.paused === false
                    ? 'Session resumed. Prepare a fresh capture when ready.'
                    : `Checkpoint: ${status?.phase}. The sensors stay connected.`}
              </p>
              {error || pollError || status?.error ? <p role="alert">{error || pollError || status?.error}</p> : null}
              {status?.snapshot_sealed ? (
                <p>Immutable snapshot sealed. Replay uses the saved snapshot.</p>
              ) : status?.phase === 'snapshotting' ? (
                <p>Freezing writers and saving the snapshot; wait before other actions.</p>
              ) : status?.phase === 'failed' ? (
                <p>Snapshot could not be sealed. Saved captures remain in this session.</p>
              ) : null}
              {report && !boundReport ? (
                <p role="alert">Report identity mismatch. Waiting for the matching checkpoint report.</p>
              ) : null}
              {snapshotUrl || reportUrl ? (
                <nav className="native-checkpoint__downloads" aria-label="Checkpoint exports">
                  {snapshotUrl ? (
                    <a href={snapshotUrl} download>
                      Save snapshot
                    </a>
                  ) : null}
                  {reportUrl ? (
                    <a href={reportUrl} download>
                      Save report
                    </a>
                  ) : null}
                </nav>
              ) : null}
              {boundReport ? (
                <>
                  <p>{report.summary || 'Retained evidence report'}</p>
                  <p>
                    Captures: {report.counts?.captures ?? 'unknown'} | Self-triggered:{' '}
                    {report.counts?.self_triggered ?? 'unknown'} | Accepted shots:{' '}
                    {report.counts?.accepted ?? 'unknown'}
                  </p>
                  <p>Structural support is not physical synchronization or metric accuracy.</p>
                  <details>
                    <summary>Transport and coverage details</summary>
                    <dl>
                      {report.sections?.map((row, index) => (
                        <div key={`${row.label}-${index}`}>
                          <dt>
                            {row.label}: {row.status}
                          </dt>
                          <dd>{row.detail}</dd>
                        </div>
                      ))}
                    </dl>
                  </details>
                  <h3>Needed actions and unknowns</h3>
                  <ul>
                    {(report.needed_actions?.length
                      ? report.needed_actions
                      : ['No additional action was supplied; unresolved physical timing remains unknown.']
                    ).map((item, index) => (
                      <li key={index}>{item}</li>
                    ))}
                  </ul>
                </>
              ) : (
                <p>No matching completed report yet. Missing inputs and failed replay do not qualify the session.</p>
              )}
            </div>
            <footer>
              {status?.checkpoint_available === true ? (
                <button type="button" disabled={disabled} onClick={() => void action()}>
                  Save new checkpoint
                </button>
              ) : null}
              <span>Resume keeps this session open. Prepare a capture afterward.</span>
              <button type="button" disabled={disabled || !status?.resume_available} onClick={() => void action(true)}>
                Resume session
              </button>
            </footer>
          </section>
        </div>
      ) : null}
    </>
  );
}
