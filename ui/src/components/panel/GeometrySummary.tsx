import { useI18n } from '../../i18n/useI18n';
import type { Iwr6843Geometry } from '../../stores/useGeometryStore';
import { GEOMETRY_FIELDS, formatMeasure, measuresFromGeometry } from './geometryFields';

interface GeometrySummaryProps {
  geometry: Iwr6843Geometry;
  onEdit: () => void;
}

/** The menu's Radar setup block: the taped measures in use. Hidden without a TI radar. */
export function GeometrySummary({ geometry, onEdit }: GeometrySummaryProps) {
  const { t } = useI18n();
  if (!geometry.available) return null;
  const measures = measuresFromGeometry(geometry);

  return (
    <section className="menu-sheet__section">
      <span className="menu-sheet__section-title">{t('geometry.title')}</span>
      {GEOMETRY_FIELDS.map((spec) => (
        <div className="menu-sheet__status-row" key={spec.field}>
          <span className="menu-sheet__status-label">{t(spec.label)}</span>
          <span className="menu-sheet__status-value">{formatMeasure(spec, measures[spec.field], t)}</span>
        </div>
      ))}
      {geometry.locked ? (
        <p className="menu-sheet__hint">{t('geometry.locked')}</p>
      ) : (
        <button type="button" className="menu-sheet__edit" onClick={onEdit}>
          {t('geometry.edit')}
        </button>
      )}
    </section>
  );
}
