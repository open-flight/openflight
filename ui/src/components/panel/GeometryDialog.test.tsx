import { renderToString } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { GeometryDialog } from './GeometryDialog';
import { GeometryDiagram } from './GeometryDiagram';
import {
  DRIVER_TEE_HEIGHT_M,
  GEOMETRY_FIELDS,
  changedGeometry,
  editMeasure,
  editedMeasures,
  geometryFromMeasures,
  geometryMarker,
  geometryUpdate,
  measuresFromGeometry,
  measuresProblem,
  stepGeometry,
  withoutConflicts,
} from './geometryFields';
import type { Iwr6843Geometry, Iwr6843GeometryResult } from '../../stores/useGeometryStore';

const noop = () => {};

/** A unit standing on the mat: antenna 57 mm and camera 93 mm above it. */
const ON_THE_MAT: Iwr6843Geometry = {
  available: true,
  tee_m: 1.556,
  net_m: 5.035,
  ball_height_m: 0.021,
  radar_height_m: 0.057,
  mat_offset_m: 0,
  camera_height_m: 0.093,
  front_to_antenna_m: 0.035,
};

const answer = (): Promise<Iwr6843GeometryResult> => Promise.resolve({ ok: true, geometry: ON_THE_MAT });

function renderDialog(geometry: Iwr6843Geometry, startup = false) {
  return renderToString(<GeometryDialog geometry={geometry} startup={startup} onClose={noop} onApply={answer} />);
}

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
  it("adds the server's front-to-antenna distance, not one of its own", () => {
    const otherFront = { ...ON_THE_MAT, front_to_antenna_m: 0.02 };
    const taped = { ballGap: 1.5, matOffset: 0, teeHeight: 0, netGap: 5 };
    expect(geometryFromMeasures(taped, otherFront).net_m).toBe(5.02);
    expect(measuresFromGeometry({ ...otherFront, ...geometryFromMeasures(taped, otherFront) })).toEqual(taped);
  });

  it('turns the taped measures into antenna-center geometry', () => {
    const geometry = geometryFromMeasures({ ballGap: 1.5, matOffset: 0.011, teeHeight: 0.01, netGap: 5 }, ON_THE_MAT);

    // 35 mm front-to-antenna + 1.5 m + 21 mm ball radius, and the ball center
    // 31 mm above the mat against the antenna 46 mm above it.
    expect(geometry.tee_m).toBeCloseTo(Math.hypot(1.556, 0.031 - 0.046), 3);
    expect(geometry).toMatchObject({ net_m: 5.035, ball_height_m: 0.031, mat_offset_m: 0.011 });
  });

  it('reads back the measures that gave the geometry', () => {
    const measures = { ballGap: 1.42, matOffset: 0.02, teeHeight: 0.03, netGap: 6.5 };
    const applied = geometryFromMeasures(measures, ON_THE_MAT);
    const serverState = { ...ON_THE_MAT, ...applied, radar_height_m: 0.037, camera_height_m: 0.073 };

    expect(measuresFromGeometry(serverState)).toEqual(measures);
  });

  it('flags a net in front of the ball and a mat above the radar', () => {
    const fine = { ballGap: 1.5, matOffset: 0, teeHeight: 0, netGap: 5 };
    expect(measuresProblem(fine, ON_THE_MAT)).toBeNull();
    expect(measuresProblem({ ...fine, netGap: 1.5 }, ON_THE_MAT)).toBe('netTooClose');
    expect(measuresProblem({ ...fine, matOffset: 0.055 }, ON_THE_MAT)).toBe('radarBelowMat');
  });

  it('flags measures the server would reject', () => {
    // A ball 10 cm from the front is 0.156 m from the antenna, under the 0.5 m minimum.
    expect(measuresProblem({ ballGap: 0.1, matOffset: 0, teeHeight: 0, netGap: 5 }, ON_THE_MAT)).toBe('outOfRange');
  });

  it('sends only the values that changed', () => {
    const baseline = geometryFromMeasures(measuresFromGeometry(ON_THE_MAT), ON_THE_MAT);
    const moved = geometryFromMeasures({ ...measuresFromGeometry(ON_THE_MAT), netGap: 6 }, ON_THE_MAT);

    expect(changedGeometry(baseline, baseline)).toEqual({});
    expect(changedGeometry(moved, baseline)).toEqual({ net_m: 6.035 });
  });

  it('does not block a net change over a rounded tee it does not send', () => {
    // tee_m 0.5 reads back as a 44 cm gap, which converts to 0.497 m.
    const nearTee = { ...ON_THE_MAT, tee_m: 0.5 };
    const measures = { ...measuresFromGeometry(nearTee), netGap: 6 };

    expect(geometryUpdate(measures, nearTee)).toEqual({ net_m: 6.035 });
    expect(measuresProblem(measures, nearTee)).toBeNull();
  });

  it('lets the start-up values be confirmed even outside the live limits', () => {
    // Started with --iwr6843-net-m 60, past the 50 m the dialog can set.
    const farNet = { ...ON_THE_MAT, net_m: 60 };

    expect(geometryUpdate(measuresFromGeometry(farNet), farNet)).toEqual({});
    expect(measuresProblem(measuresFromGeometry(farNet), farNet)).toBeNull();
  });

  it('lets a close net be confirmed when only its rounded gap looks too close', () => {
    // Shown as 1.56 m and 1.6 m, though the net is 3 cm beyond the ball centre.
    const closeNet = { ...ON_THE_MAT, tee_m: 1.62, net_m: 1.65 };
    const shown = measuresFromGeometry(closeNet);

    expect(measuresProblem(shown, closeNet)).toBeNull();
    expect(measuresProblem({ ...shown, ballGap: 1.57 }, closeNet)).toBe('netTooClose');
  });

  it('accepts float error at the minimum height, as the server does', () => {
    const raised = { ...ON_THE_MAT, radar_height_m: 0.257, camera_height_m: 0.293, mat_offset_m: -0.2 };
    const measures = measuresFromGeometry(raised);

    expect(measuresProblem({ ...measures, matOffset: 0.052 }, raised)).toBeNull();
    expect(measuresProblem({ ...measures, matOffset: 0.053 }, raised)).toBe('radarBelowMat');
  });

  it('builds a mat-only change on the latest ball distance', () => {
    // Another screen moved the ball to 2.5 m; this one edits only the mat.
    const moved = {
      ...ON_THE_MAT,
      ...geometryFromMeasures({ ...measuresFromGeometry(ON_THE_MAT), ballGap: 2.5 }, ON_THE_MAT),
    };
    const update = geometryUpdate({ ...measuresFromGeometry(moved), matOffset: -0.2 }, moved);

    expect(update.mat_offset_m).toBe(-0.2);
    expect(update.tee_m).toBeCloseTo(Math.hypot(2.556, 0.021 - 0.257), 3);
  });
});

describe('edits while another screen changes the measures', () => {
  const start = measuresFromGeometry(ON_THE_MAT);
  const edits = editMeasure(editMeasure({}, 'ballGap', 1.51, start), 'ballGap', 1.6, start);

  it('keeps an edit when the other screen changed another measure', () => {
    const current = { ...start, netGap: 6 };

    expect(withoutConflicts(edits, current)).toBe(edits);
    expect(editedMeasures(edits, current)).toEqual({ ...start, ballGap: 1.6, netGap: 6 });
  });

  it('drops only the edit of the measure both screens changed', () => {
    const both = editMeasure(edits, 'teeHeight', 0.01, start);
    const current = { ...start, ballGap: 2 };
    const kept = withoutConflicts(both, current);

    expect(kept).not.toBe(both);
    expect(editedMeasures(kept, current)).toEqual({ ...start, ballGap: 2, teeHeight: 0.01 });
  });

  it('sees no conflict when both screens chose the same value', () => {
    expect(withoutConflicts(edits, { ...start, ballGap: 1.6 })).toBe(edits);
  });
});

describe('GeometryDialog', () => {
  it('starts from the measures behind the geometry in use', () => {
    const html = renderDialog(ON_THE_MAT);

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-label="Radar setup"');
    expect(html).toContain('>150 cm</output>');
    expect(html).toContain('>0 mm</output>');
    expect(html).toContain('>5.0 m</output>');
    expect(html).toContain('>+<!-- -->1 cm</button>');
    expect(html).toContain('>−<!-- -->10 mm</button>');
    expect(html).toContain('Bottom edge of the radar front to the near side of the ball');
    expect(html).toContain('Used for every shot of this session.');
    expect(html).toMatch(/<button type="button" class="panel-action panel-action--primary">Apply</);
  });

  it('blocks a net that is not beyond the ball', () => {
    const html = renderDialog({ ...ON_THE_MAT, net_m: 1.5 });

    expect(html).toContain('role="alert"');
    expect(html).toContain('The net must be farther away than the ball.');
    expect(html).toMatch(/panel-action--primary" disabled="">Apply</);
  });

  it('asks for the measures at start without a way to skip them', () => {
    const html = renderDialog(ON_THE_MAT, true);

    expect(html).toContain('aria-label="Measure the bay"');
    expect(html).toContain('Use these measures');
    expect(html).not.toContain('Cancel');
    expect(html).not.toContain('Close radar setup');
  });

  it('offers the how-to-measure button, also at start, and numbers the measures', () => {
    for (const startup of [false, true]) {
      const html = renderDialog(ON_THE_MAT, startup);

      expect(html).toContain('aria-label="How to measure" aria-pressed="false"');
      for (const spec of GEOMETRY_FIELDS) {
        expect(html).toContain(`aria-hidden="true">${geometryMarker(spec.field)}</span>`);
      }
      expect(html).not.toContain('geometry-diagram');
    }
  });

  it('shows the diagram and all four measures instead of the steppers', () => {
    const html = renderToString(
      <GeometryDialog geometry={ON_THE_MAT} startup initialHelpOpen onClose={noop} onApply={answer} />
    );

    expect(html).toContain('aria-label="How to measure" aria-pressed="true"');
    expect(html).toContain('<svg class="geometry-diagram"');
    expect(html).toContain('Numbers 1 to 4 mark where each measure is taped.');
    expect(html).toContain('Radar front → ball');
    expect(html).toContain('Bottom edge of the radar front to the near side of the ball');
    expect(html).toContain('How far the mat sits above where the unit stands (negative if lower)');
    expect(html).toContain('How far the tee sticks out of the mat; 0 for a ball on the mat');
    expect(html).toContain('Bottom edge of the radar front to the net');
    expect(html).toContain('Back to the measures');
    expect(html).not.toContain('geometry-modal__stepper');
    expect(html).not.toContain('Use these measures');
  });
});

describe('the one-tap shortcuts', () => {
  const net = GEOMETRY_FIELDS.find((spec) => spec.field === 'netGap')!;

  it('are offered on the tee and net rows, with the value each sets', () => {
    expect(GEOMETRY_FIELDS.filter((spec) => spec.shortcut).map((spec) => spec.field)).toEqual(['teeHeight', 'netGap']);

    const html = renderDialog(ON_THE_MAT).replace(/<!-- -->/g, '');
    expect(html).toContain('class="geometry-modal__shortcut">No net</button>');
    expect(html).toContain('class="geometry-modal__shortcut">Driver tee: 38 mm</button>');
    expect(html.match(/geometry-modal__shortcut/g)).toHaveLength(2);
  });

  it('are switched off once the measure has that value', () => {
    const farNet = geometryFromMeasures({ ...measuresFromGeometry(ON_THE_MAT), netGap: net.max }, ON_THE_MAT);
    const html = renderDialog({ ...ON_THE_MAT, ...farNet }).replace(/<!-- -->/g, '');
    const teed = renderDialog({ ...ON_THE_MAT, ball_height_m: 0.059 }).replace(/<!-- -->/g, '');

    expect(teed).toContain('class="geometry-modal__shortcut" disabled="">Driver tee: 38 mm</button>');
    // The value already says it: no distance the radar cannot reach, no second "No net".
    expect(html).toContain('geometry-modal__value">No net</output>');
    expect(html).not.toContain('>No net</button>');
  });

  it('reads a start-up net past the reach of the radar as no net, and leaves it alone', () => {
    const farNet = { ...ON_THE_MAT, net_m: 40.635 };
    const measures = measuresFromGeometry(farNet);

    expect(measures.netGap).toBe(net.max);
    expect(geometryUpdate(measures, farNet)).toEqual({});
    expect(stepGeometry(measures.netGap, -1, net)).toBe(6);
  });

  it('sets a net the server accepts', () => {
    const measures = { ...measuresFromGeometry(ON_THE_MAT), netGap: net.max };

    expect(measuresProblem(measures, ON_THE_MAT)).toBeNull();
    expect(geometryUpdate(measures, ON_THE_MAT)).toEqual({ net_m: 7.035 });
  });

  it('raises the ball to a driver tee without moving it along the floor', () => {
    const measures = { ...measuresFromGeometry(ON_THE_MAT), teeHeight: DRIVER_TEE_HEIGHT_M };
    const update = geometryUpdate(measures, ON_THE_MAT);

    expect(measuresProblem(measures, ON_THE_MAT)).toBeNull();
    expect(update.ball_height_m).toBe(0.059);
    expect(measuresFromGeometry({ ...ON_THE_MAT, ...update })).toEqual(measures);
  });

  it('are explained next to their measures in the diagram view', () => {
    const html = renderToString(
      <GeometryDialog geometry={ON_THE_MAT} initialHelpOpen onClose={noop} onApply={answer} />
    ).replace(/<!-- -->/g, '');

    expect(html).toContain('to the net; past 7 m, use No net');
    expect(html).toContain('<span class="geometry-modal__tip">Driver tee: 38 mm</span>');
    expect(html).not.toContain('geometry-modal__shortcut');
  });
});

describe('GeometryDiagram', () => {
  it('numbers each measure as the dialog rows do', () => {
    expect(GEOMETRY_FIELDS.map((spec) => geometryMarker(spec.field))).toEqual([1, 2, 3, 4]);

    const html = renderToString(<GeometryDiagram />);
    const numbers = [...html.matchAll(/<text[^>]*dominant-baseline="central"[^>]*>(\d)<\/text>/g)].map((m) => m[1]);
    expect(numbers.sort()).toEqual(['1', '2', '3', '4']);
    expect(html).toContain('>Mat</text>');
    expect(html).toContain('>Net</text>');
  });
});
