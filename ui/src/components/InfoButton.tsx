import { useEffect, useId, useRef, useState } from 'react';
import type { DocExcerpt, DocFigure, InfoTopic } from './debugInfoTopics';

/** A docs figure. Tapping it enlarges it: the figures are wide and the kiosk screen is small. */
function Figure({ figure }: { figure: DocFigure }) {
  const [enlarged, setEnlarged] = useState(false);
  return (
    <figure className="info-dialog__figure">
      <div className="info-dialog__figure-scroll">
        <button
          type="button"
          className={`info-dialog__figure-button${enlarged ? ' info-dialog__figure-button--enlarged' : ''}`}
          aria-pressed={enlarged}
          aria-label={`${enlarged ? 'Shrink' : 'Enlarge'} the diagram: ${figure.alt}`}
          onClick={() => setEnlarged((value) => !value)}
        >
          <img src={figure.src} alt={figure.alt} data-figure={figure.file} />
        </button>
      </div>
      <figcaption>
        {figure.alt} · tap to {enlarged ? 'shrink' : 'enlarge'}
      </figcaption>
    </figure>
  );
}

function Excerpt({ excerpt }: { excerpt: DocExcerpt }) {
  return (
    <section className="info-dialog__excerpt" data-doc={excerpt.path}>
      {excerpt.figures.map((figure) => (
        <Figure key={figure.file} figure={figure} />
      ))}
      {excerpt.quotes.map((quote) => (
        <blockquote key={quote} className="info-dialog__quote">
          {quote}
        </blockquote>
      ))}
      <p className="info-dialog__source">
        {excerpt.page} → {excerpt.heading} <span className="info-dialog__path">({excerpt.path})</span>
      </p>
    </section>
  );
}

/** What an info dialog says about one topic: how to read it, then the documentation. */
export function InfoTopicBody({ topic }: { topic: InfoTopic }) {
  return (
    <div className="info-dialog__body">
      <h5 className="info-dialog__heading">In this panel</h5>
      <ul className="info-dialog__reading">
        {topic.reading.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      <h5 className="info-dialog__heading">How it works, from the documentation</h5>
      {topic.docs.map((excerpt) => (
        <Excerpt key={`${excerpt.path}#${excerpt.heading}`} excerpt={excerpt} />
      ))}
    </div>
  );
}

function InfoDialog({ topic, onClose }: { topic: InfoTopic; onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      className="info-dialog"
      aria-labelledby={titleId}
      onClose={onClose}
      // A tap on the backdrop lands on the dialog element itself.
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="info-dialog__panel">
        <header className="info-dialog__header">
          <h4 id={titleId} className="info-dialog__title">
            {topic.title}
          </h4>
          <button type="button" className="info-dialog__close" aria-label="Close" onClick={onClose}>
            <span aria-hidden="true">✕</span>
          </button>
        </header>
        <InfoTopicBody topic={topic} />
      </div>
    </dialog>
  );
}

/**
 * A round "i" button that opens what the documentation says about the thing
 * beside it, with the documentation's own diagrams.
 */
export function InfoButton({ topic }: { topic: InfoTopic }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="info-button"
        aria-haspopup="dialog"
        aria-label={`How it works: ${topic.title}`}
        onClick={() => setOpen(true)}
      >
        <span aria-hidden="true">i</span>
      </button>
      {open ? <InfoDialog topic={topic} onClose={() => setOpen(false)} /> : null}
    </>
  );
}
