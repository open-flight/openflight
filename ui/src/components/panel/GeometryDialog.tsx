import { useEffect, useState } from 'react';
import { PanelAction } from './PanelAction';
import { useI18n } from '../../i18n/useI18n';
import type { Iwr6843Geometry, Iwr6843GeometryUpdate } from '../../stores/useGeometryStore';
import {
  GEOMETRY_FIELDS,
  geometryFromMeasures,
  measuresFromGeometry,
  measuresProblem,
  stepGeometry,
  type SetupMeasures,
} from './geometryFields';

interface GeometryDialogProps {
  /** The geometry the server is using now; the dialog starts from it. */
  geometry: Iwr6843Geometry;
  /** The server's last rejection, shown until the next Apply. */
  error: string | null;
  /** True between Apply and the server's answer. */
  saving: boolean;
  onClose: () => void;
  onApply: (geometry: Required<Iwr6843GeometryUpdate>) => void;
}

/**
 * The per-bay measures for the IWR6843, taped from the radar front and the
 * mat. They change with every mat or bay, so the kiosk sets them without a
 * restart; the start-up values return when OpenFlight restarts.
 */
export function GeometryDialog({ geometry, error, saving, onClose, onApply }: GeometryDialogProps) {
  const { t } = useI18n();
  const [submitted, setSubmitted] = useState(false);
  const [draft, setDraft] = useState<SetupMeasures>(() => measuresFromGeometry(geometry));

  useEffect(() => {
    if (submitted && !saving && !error) onClose();
  }, [submitted, saving, error, onClose]);

  const problem = measuresProblem(draft, geometry);
  const message = problem ? t(problem === 'netTooClose' ? 'geometry.netTooClose' : 'geometry.radarBelowMat') : error;

  return (
    <div className="profile-name-modal geometry-modal" role="dialog" aria-modal="true" aria-label={t('geometry.title')}>
      <div className="profile-name-modal__header">
        <span className="profile-name-modal__title">{t('geometry.title')}</span>
        <button type="button" className="profile-name-modal__close" aria-label={t('geometry.close')} onClick={onClose}>
          ✕
        </button>
      </div>
      <div className="geometry-modal__fields">
        {GEOMETRY_FIELDS.map((spec) => {
          const [small, large] = spec.steps;
          const [smallLabel, largeLabel] = spec.stepLabels;
          const change = (step: number) =>
            setDraft((current) => ({ ...current, [spec.field]: stepGeometry(current[spec.field], step, spec) }));
          return (
            <div className="geometry-modal__row" key={spec.field}>
              <div className="geometry-modal__text">
                <span className="geometry-modal__label">{t(spec.label)}</span>
                <span className="geometry-modal__hint">{t(spec.hint)}</span>
              </div>
              <div className="geometry-modal__stepper" role="group" aria-label={t(spec.label)}>
                <button type="button" className="geometry-modal__step" onClick={() => change(-large)}>
                  −{largeLabel}
                </button>
                <button type="button" className="geometry-modal__step" onClick={() => change(-small)}>
                  −{smallLabel}
                </button>
                <output className="geometry-modal__value">{spec.format(draft[spec.field])}</output>
                <button type="button" className="geometry-modal__step" onClick={() => change(small)}>
                  +{smallLabel}
                </button>
                <button type="button" className="geometry-modal__step" onClick={() => change(large)}>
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
        <PanelAction variant="secondary" onClick={onClose}>
          {t('geometry.cancel')}
        </PanelAction>
        <PanelAction
          disabled={problem !== null || saving}
          onClick={() => {
            setSubmitted(true);
            onApply(geometryFromMeasures(draft, geometry));
          }}
        >
          {t('geometry.apply')}
        </PanelAction>
      </div>
    </div>
  );
}
