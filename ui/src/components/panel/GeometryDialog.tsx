import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { GeometryDiagram } from './GeometryDiagram';
import { PanelAction } from './PanelAction';
import { useI18n } from '../../i18n/useI18n';
import type { MessageKey } from '../../i18n/en';
import type { Iwr6843Geometry, Iwr6843GeometryResult, Iwr6843GeometryRequest } from '../../stores/useGeometryStore';
import {
  GEOMETRY_FIELDS,
  editMeasure,
  editedMeasures,
  formatMeasure,
  geometryMarker,
  geometryUpdate,
  measuresFromGeometry,
  measuresProblem,
  stepGeometry,
  withoutConflicts,
  type MeasureEdits,
} from './geometryFields';

interface GeometryDialogProps {
  /** The geometry the server is using now; the dialog starts from it. */
  geometry: Iwr6843Geometry;
  /** Asked at start: the user confirms the measures, even unchanged, before shooting. */
  startup?: boolean;
  /** Open on the "how to measure" diagram instead of the measures. */
  initialHelpOpen?: boolean;
  onClose: () => void;
  /** Sends the changed values; resolves with the server's answer to this request. */
  onApply: (update: Iwr6843GeometryRequest) => Promise<Iwr6843GeometryResult>;
}

const PROBLEM_MESSAGES: Record<'netTooClose' | 'radarBelowMat' | 'outOfRange', MessageKey> = {
  netTooClose: 'geometry.netTooClose',
  radarBelowMat: 'geometry.radarBelowMat',
  outOfRange: 'geometry.outOfRange',
};

const CLIENT_ERRORS: Record<string, MessageKey> = {
  notConnected: 'geometry.notConnected',
  noAnswer: 'geometry.noAnswer',
  locked: 'geometry.locked',
  stale: 'geometry.stale',
};

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])';

/** Keep Tab inside the dialog: the screen behind it is covered. */
function trapTab(event: KeyboardEvent<HTMLDivElement>) {
  if (event.key !== 'Tab') return;
  const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(FOCUSABLE));
  if (items.length === 0) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

/**
 * The per-bay measures for the IWR6843, taped from the radar front and the
 * mat. They change with every mat or bay, so the kiosk sets them without a
 * restart; the start-up values return when OpenFlight restarts.
 */
export function GeometryDialog({
  geometry,
  startup = false,
  initialHelpOpen = false,
  onClose,
  onApply,
}: GeometryDialogProps) {
  const { t } = useI18n();
  // The "i" button swaps the measures for a diagram of where to tape them.
  const [helpOpen, setHelpOpen] = useState(initialHelpOpen);
  // Only the measures edited here. The others follow the latest geometry, so
  // a change from another screen is not overwritten with an old value.
  const [edits, setEdits] = useState<MeasureEdits>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      // A late answer must not close a dialog opened after this one.
      mounted.current = false;
    };
  }, []);

  // On the document: focus leaves the dialog when its focused button is
  // removed (back from the diagram) or disabled (while saving).
  useEffect(() => {
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      // Back from the diagram first. At start the measures must be confirmed.
      if (helpOpen) setHelpOpen(false);
      else if (!startup) onClose();
    };
    document.addEventListener('keydown', onEscape);
    return () => document.removeEventListener('keydown', onEscape);
  }, [helpOpen, startup, onClose]);

  const current = measuresFromGeometry(geometry);
  const measures = editedMeasures(edits, current);
  const problem = measuresProblem(measures, geometry);
  const message = problem ? t(PROBLEM_MESSAGES[problem]) : error;

  const apply = async () => {
    // Another screen changed a measure edited here: show its value and ask
    // again, rather than overwrite it with one chosen before that change.
    const kept = withoutConflicts(edits, current);
    if (kept !== edits) {
      setEdits(kept);
      setError(t('geometry.stale'));
      return;
    }
    const update = geometryUpdate(measures, geometry);
    if (Object.keys(update).length === 0 && !startup) {
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    const result = await onApply(geometry.revision == null ? update : { ...update, base_revision: geometry.revision });
    if (!mounted.current) return;
    setSaving(false);
    if (result.ok) {
      onClose();
    } else {
      setError(CLIENT_ERRORS[result.error] ? t(CLIENT_ERRORS[result.error]) : result.error);
    }
  };

  const title = t(startup ? 'geometry.startTitle' : 'geometry.title');

  return (
    <div
      className="profile-name-modal geometry-modal"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onKeyDown={trapTab}
    >
      <div className="profile-name-modal__header">
        <span className="profile-name-modal__title">{title}</span>
        <div className="geometry-modal__header-actions">
          <button
            type="button"
            className="profile-name-modal__close geometry-modal__help"
            aria-label={t('geometry.help')}
            aria-pressed={helpOpen}
            onClick={() => setHelpOpen((open) => !open)}
          >
            i
          </button>
          {startup ? null : (
            <button
              type="button"
              className="profile-name-modal__close"
              aria-label={t('geometry.close')}
              onClick={onClose}
              autoFocus
            >
              ✕
            </button>
          )}
        </div>
      </div>
      {helpOpen ? (
        <GeometryHelp onBack={() => setHelpOpen(false)} />
      ) : (
        <>
          <div className="geometry-modal__fields">
            {GEOMETRY_FIELDS.map((spec) => {
              const { shortcut } = spec;
              const [small, large] = spec.steps;
              const [smallLabel, largeLabel] = spec.stepLabels;
              const change = (step: number) =>
                setEdits((previous) =>
                  editMeasure(previous, spec.field, stepGeometry(measures[spec.field], step, spec), current)
                );
              const applyShortcut = (value: number) =>
                setEdits((previous) => editMeasure(previous, spec.field, value, current));
              return (
                <div className="geometry-modal__row" key={spec.field}>
                  <span className="geometry-modal__marker" aria-hidden="true">
                    {geometryMarker(spec.field)}
                  </span>
                  <div className="geometry-modal__text">
                    <span className="geometry-modal__label">{t(spec.label)}</span>
                    <span className="geometry-modal__hint">{t(spec.hint)}</span>
                  </div>
                  <div className="geometry-modal__stepper" role="group" aria-label={t(spec.label)}>
                    <button
                      type="button"
                      className="geometry-modal__step"
                      disabled={saving}
                      onClick={() => change(-large)}
                    >
                      −{largeLabel}
                    </button>
                    <button
                      type="button"
                      className="geometry-modal__step"
                      disabled={saving}
                      onClick={() => change(-small)}
                    >
                      −{smallLabel}
                    </button>
                    <span className="geometry-modal__reading">
                      <output className="geometry-modal__value">{formatMeasure(spec, measures[spec.field], t)}</output>
                      {shortcut && !(spec.atMax && measures[spec.field] >= spec.max) ? (
                        <button
                          type="button"
                          className="geometry-modal__shortcut"
                          disabled={saving || measures[spec.field] === shortcut.value}
                          onClick={() => applyShortcut(shortcut.value)}
                        >
                          {t(shortcut.label, { value: spec.format(shortcut.value) })}
                        </button>
                      ) : null}
                    </span>
                    <button
                      type="button"
                      className="geometry-modal__step"
                      disabled={saving}
                      onClick={() => change(small)}
                    >
                      +{smallLabel}
                    </button>
                    <button
                      type="button"
                      className="geometry-modal__step"
                      disabled={saving}
                      onClick={() => change(large)}
                    >
                      +{largeLabel}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          <p
            className={`geometry-modal__note${message ? ' geometry-modal__note--error' : ''}`}
            role={message ? 'alert' : undefined}
          >
            {message ?? t('geometry.note')}
          </p>
          <div className="profile-name-modal__actions">
            {startup ? null : (
              <PanelAction variant="secondary" onClick={onClose}>
                {t('geometry.cancel')}
              </PanelAction>
            )}
            <PanelAction
              disabled={problem !== null || saving}
              autoFocus={startup}
              onClick={() => {
                void apply();
              }}
            >
              {t(startup ? 'geometry.start' : 'geometry.apply')}
            </PanelAction>
          </div>
        </>
      )}
    </div>
  );
}

/** Where to tape each measure: the diagram, then the four measures by number. */
function GeometryHelp({ onBack }: { onBack: () => void }) {
  const { t } = useI18n();
  return (
    <>
      <div className="geometry-modal__help-view">
        <GeometryDiagram />
        <ol className="geometry-modal__legend">
          {GEOMETRY_FIELDS.map((spec) => (
            <li className="geometry-modal__legend-item" key={spec.field}>
              <span className="geometry-modal__marker" aria-hidden="true">
                {geometryMarker(spec.field)}
              </span>
              <span className="geometry-modal__text">
                <span className="geometry-modal__label">{t(spec.label)}</span>
                <span className="geometry-modal__hint">
                  {t(spec.hint)}
                  {spec.shortcut && !spec.atMax ? (
                    <span className="geometry-modal__tip">
                      {t(spec.shortcut.label, { value: spec.format(spec.shortcut.value) })}
                    </span>
                  ) : null}
                </span>
              </span>
            </li>
          ))}
        </ol>
      </div>
      <div className="profile-name-modal__actions">
        <PanelAction autoFocus onClick={onBack}>
          {t('geometry.helpBack')}
        </PanelAction>
      </div>
    </>
  );
}
