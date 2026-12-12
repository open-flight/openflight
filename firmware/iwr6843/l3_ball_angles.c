/* IWR6843 ball angles settled at RESULT. See l3_ball_angles.h. */
#include "l3_ball_angles.h"

#include <math.h>
#include <stddef.h>
#include <string.h>

#include "l3_observation.h"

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

void l3_ball_angles_keep(l3_ball_angles_t *kept, uint32_t timestampUs,
                         const l3_angle_snapshot_t *snapshot)
{
    l3_angle_job_t *job = &kept->jobs[kept->next];

    job->timestampUs = timestampUs;
    job->snapshot = *snapshot;
    kept->next = (kept->next + 1U) % L3_BALL_ANGLES_DEPTH;
    if (kept->count < L3_BALL_ANGLES_DEPTH) {
        kept->count++;
    }
}

const l3_angle_job_t *l3_ball_angles_find(const l3_ball_angles_t *kept, uint32_t timestampUs)
{
    uint32_t i;

    /* Newest first: a timestamp kept twice (a point re-appended) reads its
     * latest channels. */
    for (i = 0U; i < kept->count; i++) {
        const l3_angle_job_t *job =
            &kept->jobs[(kept->next + L3_BALL_ANGLES_DEPTH - 1U - i) % L3_BALL_ANGLES_DEPTH];

        if (job->timestampUs == timestampUs) {
            return job;
        }
    }
    return NULL;
}

uint32_t l3_ball_angles_settle(const l3_ball_angles_t *kept, const l3_radar_cal_t *cal,
                               float radialSpeedMps, float dopplerTolMps,
                               l3_club_track_t *core, l3_ball_angles_report_t *report)
{
    l3_ball_angles_report_t local;
    uint32_t i;

    memset(&local, 0, sizeof(local));
    local.held = core->count;
    for (i = 0U; i < core->count; i++) {
        l3_track_point_t point;
        const l3_angle_job_t *job;
        l3_angle_snapshot_t snapshot;
        l3_angle_obs_t obs;
        float firstPhase;
        uint8_t flags = 0U;

        if (!l3_track_point(core, i, &point)) {
            continue;
        }
        job = l3_ball_angles_find(kept, point.timestampUs);
        if (job == NULL) {
            local.missing++;
            continue;
        }
        snapshot = job->snapshot;
        firstPhase = l3_angle_chirp_phase(snapshot.lag1PhaseRad, snapshot.ntx,
                                          snapshot.radialVelocityMps, snapshot.chirpPeriodS);
        snapshot.radialVelocityMps = radialSpeedMps;
        if (!l3_angle_estimate(cal, &snapshot, &obs)) {
            local.missing++;
            continue;
        }
        if (dopplerTolMps > 0.0F &&
            fabsf(l3_angle_doppler_mps(obs.chirpPhaseRad, snapshot.chirpPeriodS) -
                  radialSpeedMps) > dopplerTolMps) {
            (void)l3_track_set_point_angles(core, i, 0.0F, 0.0F, 0U, 0.0F);
            local.dropped++;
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
        local.settled++;
    }
    if (report != NULL) {
        *report = local;
    }
    return local.settled;
}
