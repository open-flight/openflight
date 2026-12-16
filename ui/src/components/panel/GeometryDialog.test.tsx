import { renderToString } from 'react-dom/server';
import { afterEach, describe, expect, it } from 'vitest';
import { GeometryDialog } from './GeometryDialog';
import {
  GEOMETRY_FIELDS,
  geometryFromMeasures,
  measuresFromGeometry,
  measuresProblem,
  stepGeometry,
} from './geometryFields';
import { useGeometryStore, type Iwr6843Geometry } from '../../stores/useGeometryStore';

const noop = () => {};

/** A unit standing on the mat: antenna 57 mm and camera 93 mm above it. */
const ON_THE_MAT: Iwr6843Geometry = {
  available: true,
  tee_m: 1.556,
  net_m: 10.035,
  ball_height_m: 0.021,
  radar_height_m: 0.057,
  mat_offset_m: 0,
  camera_height_m: 0.093,
};

function renderDialog(geometry: Iwr6843Geometry, error: string | null = null, saving = false) {
  return renderToString(
    <GeometryDialog geometry={geometry} error={error} saving={saving} onClose={noop} onApply={noop} />
  );
}

afterEach(() => {
  useGeometryStore.setState({ geometry: { available: false }, error: null, saving: false });
});

describe('stepGeometry', () => {
  const ball = GEOMETRY_FIELDS.find((spec) => spec.field === 'ballGap')!;
  const tee = GEOMETRY_FIELDS.find((spec) => spec.field === 'teeHeight')!;

  it('steps without floating-point drift', () => {
    expect(stepGeometry(1.5, 0.01, ball)).toBe(1.51);
    expect(stepGeometry(0.004, 0.001, tee)).toBe(0.005);
  });

  it('stays inside its limits', () => {
    expect(stepGeometry(0.15, -0.1, ball)).toBe(0.1);
    expect(stepGeometry(0.005, -0.01, tee)).toBe(0);
  });
});

describe('taped measures and server geometry', () => {
  it('turns the taped measures into antenna-center geometry', () => {
    const geometry = geometryFromMeasures({ ballGap: 1.5, matOffset: 0.011, teeHeight: 0.01, netGap: 10 }, ON_THE_MAT);

    // 35 mm front-to-antenna + 1.5 m + 21 mm ball radius, and the ball center
    // 31 mm above the mat against the antenna 46 mm above it.
    expect(geometry.tee_m).toBeCloseTo(Math.hypot(1.556, 0.031 - 0.046), 3);
    expect(geometry).toMatchObject({ net_m: 10.035, ball_height_m: 0.031, mat_offset_m: 0.011 });
  });

  it('reads back the measures that gave the geometry', () => {
    const measures = { ballGap: 1.42, matOffset: 0.02, teeHeight: 0.03, netGap: 6.5 };
    const applied = geometryFromMeasures(measures, ON_THE_MAT);
    const serverState = { ...ON_THE_MAT, ...applied, radar_height_m: 0.037, camera_height_m: 0.073 };

    expect(measuresFromGeometry(serverState)).toEqual(measures);
  });

  it('flags a net in front of the ball and a mat above the radar', () => {
    const fine = { ballGap: 1.5, matOffset: 0, teeHeight: 0, netGap: 10 };
    expect(measuresProblem(fine, ON_THE_MAT)).toBeNull();
    expect(measuresProblem({ ...fine, netGap: 1.5 }, ON_THE_MAT)).toBe('netTooClose');
    expect(measuresProblem({ ...fine, matOffset: 0.055 }, ON_THE_MAT)).toBe('radarBelowMat');
  });
});

describe('GeometryDialog', () => {
  it('starts from the measures behind the geometry in use', () => {
    const html = renderDialog(ON_THE_MAT);

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-label="Radar setup"');
    expect(html).toContain('>150 cm</output>');
    expect(html).toContain('>0 mm</output>');
    expect(html).toContain('>10.0 m</output>');
    expect(html).toContain('>+<!-- -->1 cm</button>');
    expect(html).toContain('>−<!-- -->10 mm</button>');
    expect(html).toContain('Bottom edge of the radar front to the near side of the ball');
    expect(html).toContain('Applies from the next shot.');
    expect(html).toMatch(/<button type="button" class="panel-action panel-action--primary">Apply</);
  });

  it('blocks a net that is not beyond the ball', () => {
    const html = renderDialog({ ...ON_THE_MAT, net_m: 1.5 });

    expect(html).toContain('role="alert"');
    expect(html).toContain('The net must be farther away than the ball.');
    expect(html).toMatch(/panel-action--primary" disabled="">Apply</);
  });

  it('shows the server error and lets the user try again', () => {
    const html = renderDialog(ON_THE_MAT, 'TI IWR6843 radar is not enabled');

    expect(html).toContain('TI IWR6843 radar is not enabled');
    expect(html).toMatch(/panel-action--primary">Apply</);
  });

  it('holds Apply while the server answers', () => {
    const html = renderDialog(ON_THE_MAT, null, true);

    expect(html).toMatch(/panel-action--primary" disabled="">Apply</);
  });
});

describe('useGeometryStore', () => {
  it('clears saving and errors when the server confirms the geometry', () => {
    const store = useGeometryStore.getState();
    store.setError('old');
    store.setSaving(true);
    expect(useGeometryStore.getState()).toMatchObject({ saving: true, error: null });

    store.setGeometry(ON_THE_MAT);

    expect(useGeometryStore.getState()).toMatchObject({ saving: false, error: null });
    expect(useGeometryStore.getState().geometry.tee_m).toBe(1.556);
  });

  it('stops saving when the server rejects the geometry', () => {
    useGeometryStore.getState().setSaving(true);
    useGeometryStore.getState().setError('bad');

    expect(useGeometryStore.getState()).toMatchObject({ saving: false, error: 'bad' });
  });
});
