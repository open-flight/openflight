import { useEffect, useRef, useState } from 'react';
import { useDragScroll } from '../hooks/useDragScroll';
import { beginSessionOperation, endSessionOperation } from '../stores/useCheckpointStore';
import './NormalFacePhoto.css';

export function NormalFacePhoto({
  target,
  onComplete,
}: {
  target?: Record<string, unknown>;
  onComplete: (state: { paused?: { cause: string; photo_target?: Record<string, unknown> } | null }) => void;
}) {
  const [image, setImage] = useState('/api/free-play/view.jpg');
  const [busy, setBusy] = useState(false);
  const [previewReady, setPreviewReady] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(false);
  const body = useRef<HTMLDivElement>(null);
  const drag = useDragScroll(body);
  useEffect(() => {
    const timer = setInterval(() => setImage(`/api/free-play/view.jpg?sequence=${Date.now()}`), 1500);
    return () => clearInterval(timer);
  }, []);
  async function finish(action: 'capture' | 'skip') {
    if (pending.current || (action === 'capture' && (!target || !previewReady)) || !beginSessionOperation('face-photo'))
      return;
    pending.current = true;
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/free-play/photo', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, photo_target: target }),
        signal: AbortSignal.timeout(10000),
      });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.error || 'Could not save the face photo');
      onComplete(answer);
    } catch (failure) {
      setError(String(failure));
    } finally {
      pending.current = false;
      setBusy(false);
      endSessionOperation('face-photo');
    }
  }
  return (
    <div className="normal-photo">
      <section className="normal-photo__dialog" role="dialog" aria-modal="true" aria-labelledby="normal-photo-title">
        <header>
          <h2 id="normal-photo-title">Photograph the face</h2>
          <span>Capture paused</span>
        </header>
        <div className="normal-photo__body" ref={body} {...drag}>
          <p>Do not swing. Hold the club face in the camera view.</p>
          <img
            src={image}
            alt="Live camera view for the face photo"
            onLoad={() => setPreviewReady(true)}
            onError={() => setPreviewReady(false)}
          />
          {!previewReady ? <p role="status">Waiting for a camera view. You can skip the photo.</p> : null}
          <p>This saves a reference photo. Prepare a new capture afterward.</p>
          {error ? <p role="alert">{error}</p> : null}
        </div>
        <footer>
          <button type="button" disabled={busy} onClick={() => void finish('skip')}>
            Skip photo
          </button>
          <button type="button" disabled={busy || !target || !previewReady} onClick={() => void finish('capture')}>
            {busy ? 'Please wait…' : 'Capture photo'}
          </button>
        </footer>
      </section>
    </div>
  );
}
