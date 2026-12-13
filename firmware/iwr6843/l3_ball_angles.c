/* IWR6843 ball angles settled at RESULT. See l3_ball_angles.h. */
#include "l3_ball_angles.h"

#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#include "l3_ball_fit.h"
#include "l3_observation.h"
#include "l3_text.h"

/* Two estimates took the same alias when their per-chirp phases agree: one
 * alias step apart they differ by 2 pi / ntx. */
#define L3_BALL_ANGLES_SAME_PHASE_RAD 0.01F

uint32_t l3_ball_angles_size(void)
{
    return (uint32_t)sizeof(l3_ball_angles_t);
}

void l3_ball_angles_init(l3_ball_angles_t *kept)
{
    memset(kept, 0, sizeof(*kept));
}

void l3_ball_angles_keep(l3_ball_angles_t *kept, uint32_t timestampUs, float rangeBin,
                         const l3_angle_snapshot_t *snapshot)
{
    l3_ball_angles_slot_t *slot = &kept->slots[kept->next];

    slot->timestampUs = timestampUs;
    slot->rangeBin = rangeBin;
    slot->snapshot = *snapshot;
    kept->next = (kept->next + 1U) % L3_BALL_ANGLES_DEPTH;
    if (kept->count < L3_BALL_ANGLES_DEPTH) {
        kept->count++;
    }
}

const l3_ball_angles_slot_t *l3_ball_angles_find(const l3_ball_angles_t *kept,
                                                 uint32_t timestampUs, float rangeBin)
{
    uint32_t i;

    /* Newest first: a point kept twice reads its latest channels. */
    for (i = 0U; i < kept->count; i++) {
        const l3_ball_angles_slot_t *slot =
            &kept->slots[(kept->next + L3_BALL_ANGLES_DEPTH - 1U - i) % L3_BALL_ANGLES_DEPTH];

        if (slot->timestampUs == timestampUs &&
            fabsf(slot->rangeBin - rangeBin) < L3_BALL_ANGLES_SAME_BIN) {
            return slot;
        }
    }
    return NULL;
}

/* The median of n values (the upper of the two middle ones when n is even);
 * sorts a copy by insertion, n at most L3_TRACK_POINTS. */
static float l3_ball_angles_median(const float *values, uint32_t n)
{
    float sorted[L3_TRACK_POINTS];
    uint32_t i;

    for (i = 0U; i < n; i++) {
        uint32_t j = i;

        while (j > 0U && sorted[j - 1U] > values[i]) {
            sorted[j] = sorted[j - 1U];
            j--;
        }
        sorted[j] = values[i];
    }
    return sorted[n / 2U];
}

uint32_t l3_ball_angles_settle(const l3_ball_angles_t *kept, const l3_radar_cal_t *cal,
                               float radialSpeedMps, l3_club_track_t *core,
                               l3_ball_angles_report_t *report)
{
    l3_ball_angles_report_t local;
    float doppler[L3_TRACK_POINTS];   /* of the points settled, in order */
    uint32_t i;

    memset(&local, 0, sizeof(local));
    local.held = core->count;
    for (i = 0U; i < core->count; i++) {
        l3_track_point_t point;
        const l3_ball_angles_slot_t *slot;
        l3_angle_snapshot_t snapshot;
        l3_angle_obs_t obs;
        float firstPhase;
        uint8_t flags = 0U;

        if (!l3_track_point(core, i, &point)) {
            continue;
        }
        slot = l3_ball_angles_find(kept, point.timestampUs, point.rangeBin);
        if (slot == NULL) {
            local.missing++;
            continue;
        }
        snapshot = slot->snapshot;
        firstPhase = l3_angle_chirp_phase(snapshot.lag1PhaseRad, snapshot.ntx,
                                          snapshot.radialVelocityMps, snapshot.chirpPeriodS);
        snapshot.radialVelocityMps = radialSpeedMps;
        if (!l3_angle_estimate(cal, &snapshot, &obs)) {
            local.missing++;
            continue;
        }
        if (obs.azimuthValid) {
            flags |= L3_OBS_ANGLE_AZIMUTH;
        }
        if (obs.elevationValid) {
            flags |= L3_OBS_ANGLE_ELEVATION;
        }
        if (point.anglesValid == 0U) {
            local.added++;
        } else if (fabsf(obs.chirpPhaseRad - firstPhase) > L3_BALL_ANGLES_SAME_PHASE_RAD) {
            local.realiased++;
        }
        (void)l3_track_set_point_angles(core, i, obs.azimuthRad, obs.elevationRad, flags,
                                        obs.confidence);
        doppler[local.settled] = l3_angle_doppler_mps(obs.chirpPhaseRad, snapshot.chirpPeriodS);
        local.pointDopplerMps[i] = doppler[local.settled];
        local.settledMask |= (uint32_t)1U << i;
        local.settled++;
    }
    if (local.settled >= L3_BALL_ANGLES_MEDIAN_MIN) {
        local.dopplerMps = l3_ball_angles_median(doppler, local.settled);
    }
    if (report != NULL) {
        *report = local;
    }
    return local.settled;
}

uint32_t l3_ball_angles_speed(const l3_ball_angles_report_t *report,
                              const l3_club_track_t *core, const l3_vec3_t *tee,
                              const l3_vec3_t *u, float *speedMps)
{
    float speed[L3_TRACK_POINTS];
    uint32_t n = 0U;
    uint32_t i;

    for (i = 0U; i < core->count && i < L3_TRACK_POINTS; i++) {
        l3_track_point_t point;
        float value = report->pointDopplerMps[i];

        if (!((report->settledMask >> i) & 1U) || !l3_track_point(core, i, &point)) {
            continue;
        }
        if (tee != NULL && u != NULL) {
            float range = sqrtf(point.position.x * point.position.x +
                                point.position.y * point.position.y +
                                point.position.z * point.position.z);
            float cosine = l3_ball_fit_radial_cosine(tee, u, range);

            if (cosine < L3_BALL_ANGLES_MIN_COSINE) {
                continue;
            }
            value /= cosine;
        }
        speed[n++] = value;
    }
    if (n < L3_BALL_ANGLES_MEDIAN_MIN) {
        return 0U;
    }
    *speedMps = l3_ball_angles_median(speed, n);
    return n;
}

int32_t l3_ball_angles_format(const l3_ball_angles_report_t *report, char *out, uint32_t cap)
{
    char dopplerText[16];

    l3_text_fixed2(report->dopplerMps, dopplerText, sizeof(dopplerText));
    return snprintf(out, cap, "ballangles held=%u settled=%u realiased=%u added=%u missing=%u "
                              "doppler=%s",
                    (unsigned)report->held, (unsigned)report->settled,
                    (unsigned)report->realiased, (unsigned)report->added,
                    (unsigned)report->missing, dopplerText);
}
