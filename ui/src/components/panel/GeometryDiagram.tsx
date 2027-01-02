import { useI18n } from '../../i18n/useI18n';
import { geometryMarker, type SetupMeasures } from './geometryFields';

// Side view, in viewBox units. Heights are exaggerated so the two small
// measures (mat and tee) stay readable on the kiosk screen.
const FLOOR_Y = 190;
const MAT_TOP_Y = 160;
const MAT_LEFT_X = 300;
const MAT_RIGHT_X = 560;
const FRONT_X = 140;
const BALL_X = 420;
const BALL_RADIUS = 12;
const BALL_BOTTOM_Y = 140;
const NET_X = 740;
const BALL_DIM_Y = 214;
const NET_DIM_Y = 238;
const MAT_DIM_X = 280;
const TEE_DIM_X = 452;
const CAP = 5;
// Text is part of the drawing: sized in viewBox units, so it scales with the diagram.
const TEXT_SIZE = 13;

function Marker({ field, x, y }: { field: keyof SetupMeasures; x: number; y: number }) {
  return (
    <g className="geometry-diagram__marker">
      <circle cx={x} cy={y} r={11} />
      <text x={x} y={y} fontSize={TEXT_SIZE} textAnchor="middle" dominantBaseline="central">
        {geometryMarker(field)}
      </text>
    </g>
  );
}

/** A dimension line with end caps, horizontal or vertical. */
function Dimension({ x1, y1, x2, y2 }: { x1: number; y1: number; x2: number; y2: number }) {
  const horizontal = y1 === y2;
  const cap = (x: number, y: number) =>
    horizontal ? <line x1={x} y1={y - CAP} x2={x} y2={y + CAP} /> : <line x1={x - CAP} y1={y} x2={x + CAP} y2={y} />;
  return (
    <g className="geometry-diagram__dimension">
      <line x1={x1} y1={y1} x2={x2} y2={y2} />
      {cap(x1, y1)}
      {cap(x2, y2)}
    </g>
  );
}

/**
 * Where each bay measure is taped: the unit on the surface it stands on, the
 * ball on the mat, and the net. The numbers match the dialog's rows.
 */
export function GeometryDiagram() {
  const { t } = useI18n();
  const ballNearX = BALL_X - BALL_RADIUS;
  return (
    <svg
      className="geometry-diagram"
      viewBox="0 0 800 252"
      role="img"
      aria-label={t('geometry.diagramAlt')}
      preserveAspectRatio="xMidYMid meet"
    >
      {/* The surface the unit stands on, and the mat. */}
      <line className="geometry-diagram__ground" x1={20} y1={FLOOR_Y} x2={780} y2={FLOOR_Y} />
      <rect
        className="geometry-diagram__mat"
        x={MAT_LEFT_X}
        y={MAT_TOP_Y}
        width={MAT_RIGHT_X - MAT_LEFT_X}
        height={FLOOR_Y - MAT_TOP_Y}
      />
      <text
        className="geometry-diagram__label"
        fontSize={TEXT_SIZE}
        x={(MAT_LEFT_X + MAT_RIGHT_X) / 2 + 60}
        y={180}
        textAnchor="middle"
      >
        {t('geometry.diagramMat')}
      </text>

      {/* The unit: its front leans back, so the bottom edge is the part nearest the ball. */}
      <polygon
        className="geometry-diagram__unit"
        points={`70,${FLOOR_Y} ${FRONT_X},${FLOOR_Y} ${FRONT_X - 13},116 70,116`}
      />
      <text className="geometry-diagram__label" fontSize={TEXT_SIZE} x={100} y={106} textAnchor="middle">
        OpenFlight
      </text>

      {/* The ball on its tee. */}
      <line className="geometry-diagram__tee" x1={BALL_X} y1={MAT_TOP_Y} x2={BALL_X} y2={BALL_BOTTOM_Y} />
      <circle className="geometry-diagram__ball" cx={BALL_X} cy={BALL_BOTTOM_Y - BALL_RADIUS} r={BALL_RADIUS} />

      {/* The net. */}
      <line className="geometry-diagram__net" x1={NET_X} y1={36} x2={NET_X} y2={FLOOR_Y} />
      <text className="geometry-diagram__label" fontSize={TEXT_SIZE} x={NET_X} y={26} textAnchor="middle">
        {t('geometry.diagramNet')}
      </text>

      {/* Where the tape starts and stops. */}
      <g className="geometry-diagram__extension">
        <line x1={FRONT_X} y1={FLOOR_Y} x2={FRONT_X} y2={NET_DIM_Y + CAP} />
        <line x1={ballNearX} y1={BALL_BOTTOM_Y - BALL_RADIUS} x2={ballNearX} y2={BALL_DIM_Y + CAP} />
        <line x1={NET_X} y1={FLOOR_Y} x2={NET_X} y2={NET_DIM_Y + CAP} />
        <line x1={MAT_LEFT_X} y1={MAT_TOP_Y} x2={MAT_DIM_X - CAP} y2={MAT_TOP_Y} />
        <line x1={BALL_X} y1={BALL_BOTTOM_Y} x2={TEE_DIM_X + CAP} y2={BALL_BOTTOM_Y} />
      </g>

      <Dimension x1={FRONT_X} y1={BALL_DIM_Y} x2={ballNearX} y2={BALL_DIM_Y} />
      <Dimension x1={MAT_DIM_X} y1={FLOOR_Y} x2={MAT_DIM_X} y2={MAT_TOP_Y} />
      <Dimension x1={TEE_DIM_X} y1={MAT_TOP_Y} x2={TEE_DIM_X} y2={BALL_BOTTOM_Y} />
      <Dimension x1={FRONT_X} y1={NET_DIM_Y} x2={NET_X} y2={NET_DIM_Y} />

      {/* The bottom edge of the radar front: both distances start here. */}
      <circle className="geometry-diagram__origin" cx={FRONT_X} cy={FLOOR_Y} r={4.5} />

      <Marker field="ballGap" x={(FRONT_X + ballNearX) / 2} y={BALL_DIM_Y} />
      <Marker field="matOffset" x={MAT_DIM_X - 22} y={(FLOOR_Y + MAT_TOP_Y) / 2} />
      <Marker field="teeHeight" x={TEE_DIM_X + 22} y={(MAT_TOP_Y + BALL_BOTTOM_Y) / 2} />
      <Marker field="netGap" x={600} y={NET_DIM_Y} />
    </svg>
  );
}
