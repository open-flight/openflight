/* See l3_ball_track.h. */
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#include "l3_ball_track.h"
#include "l3_text.h"

static const char *const kWhyNames[L3_BALL_TRACK_WHY_COUNT] = {
    "none", "unarmed", "nocandidate", "acquired", "confirmed", "tooslow", "toofast", "tracked",
    "coasted", "lost", "searching", "stalled"
};

static void l3_ball_track_trim_head(l3_ball_track_t *track);

void l3_ball_track_cfg_defaults(l3_ball_track_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    l3_track_cfg_defaults(&cfg->core);
    cfg->core.gateBins = 6.0F;        /* a 70 m/s ball moves ~4.5 bins per 3 ms frame */
    /* A departing ball smears within a frame: its first points read 0.04-0.13
     * on the labelled swings, and at the club's 0.2 the follow-through was
     * taken instead. The second point's range rate refuses slow returns. */
    cfg->core.minConfidence = 0.05F;
    /* A departing ball is weak: it drops below the floor on about a quarter
     * of its labelled frames (Max's 2026-12-03 swings), and one miss used to
     * end the flight for good. Three kept 3 more of 29 labelled balls. */
    cfg->core.maxMisses = 3U;
    /* The core is seeded one point at a time (a confirmed hypothesis, the
     * leave fallback's points) and must start on it: the ball's candidates
     * are its hypotheses (l3_ball_hyp), not the club's approach steps. */
    cfg->core.acquireMaxStepBins = 0.0F;
    /* The club rules (ascending bins, at most two per bin) describe the
     * approach; the ball tracker has its own departure tests. */
    cfg->core.ascendingOnly = 0U;
    cfg->core.maxSameBinPoints = 0U;
    cfg->core.approachMaxSameBinPoints = 0U;
    cfg->core.standingFrames = 0U;
    cfg->minDepartureMps = 10.0F;     /* the slowest chip leaves faster than this */
    cfg->maxSpeedMps = 100.0F;
    cfg->originGateBins = 8.0F;       /* the first post frame is at most ~5 bins out */
    cfg->minDepartureBins = 1.0F;     /* the impact echo sits at the origin itself */
    cfg->displaceConfidence = 0.2F;   /* a clean return, as the club tracker needs */
    cfg->launchPoints = 6U;
    /* 2.5x the floor frozen at impact (l3_scan_post_floor, the lower of the
     * median past the band and the trigger's pre-swing floor). At 1x that
     * lower floor let clutter in (Max's 2026-12-03 no-ball swings: 21 -> 66
     * false points); 2-3 scored alike on Max's labels and 12-11's OPS. */
    cfg->snr = 2.5F;
    cfg->useHypotheses = 0U;          /* decided by the recorded captures */
    cfg->skipClubClaim = 1U;
    cfg->gateTolUs = 15000U;          /* the gate is not the exact impact */
    cfg->anchorMaxSigmaUs = 3000.0F;
    /* Two frames: a still return seen once more after confirming is dropped
     * before it holds the post scan (Max and Mathijs's range sessions, #429). */
    cfg->stallFrames = 2U;
    cfg->stallToleranceBins = 0.5F;   /* the sub-bin peak's wander on a still return */
    /* The sub-bin peak's wander, as stallToleranceBins. Launches within
     * 5 mph of the reference: Max's 2026-12-03 TrackMan 9 -> 12 of 23,
     * Swisscanuck's 2026-12-10 OPS 2 -> 5 of 17; meiguopiwang's held-out
     * 2026-12-11 OPS 25 -> 32 of 47. 0.25 scored alike, 0.75-1.0 less.
     * Uncapped: capping the skips at 1-3 lost Swisscanuck's long bad heads
     * (5 -> 2-3 of 17). */
    cfg->launchHeadTolBins = 0.5F;
    l3_ball_fit_cfg_defaults(&cfg->fit);
#if L3_BALL_HYPOTHESES
    l3_ball_hyps_cfg_defaults(&cfg->hyps);
#endif
#if L3_BALL_RECOVER
    cfg->recover = 1U;
    cfg->historySnr = 0.0F;           /* the same as snr */
    l3_ball_recover_cfg_defaults(&cfg->rec);
#endif
}

void l3_ball_track_init(l3_ball_track_t *track, const l3_ball_track_cfg_t *cfg)
{
    memset(track, 0, sizeof(*track));
    track->cfg = *cfg;
    track->lastTargetIndex = L3_TRACK_NO_TARGET;
    l3_track_init(&track->core, &cfg->core);
#if L3_BALL_HYPOTHESES
    /* The hypotheses share the core's geometry: one source for both. */
    track->cfg.hyps.binWidthM = cfg->core.binWidthM;
    track->cfg.hyps.velocitySpanMps = cfg->core.velocitySpanMps;
    track->verdict.index = -1;
    l3_ball_hyps_init(&track->hyps, &track->cfg.hyps);
#endif
#if L3_BALL_RECOVER
    /* Recovery shares the core's geometry and the hypotheses' tolerances. */
    track->cfg.rec.binWidthM = cfg->core.binWidthM;
    track->cfg.rec.velocitySpanMps = cfg->core.velocitySpanMps;
    track->cfg.rec.maxResidualBins = track->cfg.hyps.maxResidualBins;
    track->cfg.rec.dopplerToleranceMps = track->cfg.hyps.dopplerToleranceMps;
    l3_ball_history_reset(&track->history);
#endif
}

void l3_ball_track_reset(l3_ball_track_t *track)
{
    l3_track_reset(&track->core);
    track->armed = 0U;
    track->confirmed = 0U;
    track->done = 0U;
    track->fromLine = 0U;
    track->why = L3_BALL_TRACK_WHY_NONE;
    track->impactTimestampUs = 0U;
    track->originBin = 0.0F;
    track->searchFromBin = 0.0F;
    track->lastTargetIndex = L3_TRACK_NO_TARGET;
    memset(&track->origin, 0, sizeof(track->origin));
    memset(&track->anchor, 0, sizeof(track->anchor));
#if L3_BALL_HYPOTHESES
    l3_ball_hyps_init(&track->hyps, &track->cfg.hyps);
    memset(&track->verdict, 0, sizeof(track->verdict));
    track->verdict.index = -1;
#endif
#if L3_BALL_RECOVER
    l3_ball_history_reset(&track->history);
#endif
}

void l3_ball_track_arm(l3_ball_track_t *track, const l3_ball_anchor_t *anchor,
                       const l3_vec3_t *origin)
{
    l3_ball_track_reset(track);
    track->armed = 1U;
    track->originBin = anchor->acceptFromBin;
    track->searchFromBin = anchor->acceptFromBin;
    track->origin = *origin;
    track->impactTimestampUs = anchor->gateUs;
    track->anchor = *anchor;
#if L3_BALL_HYPOTHESES
    l3_ball_hyps_arm(&track->hyps, anchor);
#endif
}

void l3_ball_track_anchor(const l3_ball_track_t *track, float teeBin, float acceptFromBin,
                          uint32_t gateUs, const l3_impact_fit_cfg_t *fitCfg,
                          const l3_club_track_t *club, l3_ball_anchor_t *out)
{
    l3_ball_anchor_make(teeBin, acceptFromBin, gateUs, track->cfg.gateTolUs, fitCfg, club,
                        track->cfg.anchorMaxSigmaUs, out);
}

static int32_t l3_ball_track_note(l3_ball_track_t *track, uint8_t why, int32_t appended)
{
    track->why = why;
    track->counters[why]++;
    return appended;
}

/* The second point's range rate must be a ball's; the core is reset when not. */
static int32_t l3_ball_track_confirm(l3_ball_track_t *track)
{
    l3_track_point_t newest;

    (void)l3_track_point(&track->core, track->core.count - 1U, &newest);
    if (newest.radialVelocityMps < track->cfg.minDepartureMps) {
        l3_track_reset(&track->core);
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_TOO_SLOW, 0);
    }
    if (newest.radialVelocityMps > track->cfg.maxSpeedMps) {
        l3_track_reset(&track->core);
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_TOO_FAST, 0);
    }
    track->confirmed = 1U;
    return l3_ball_track_note(track, L3_BALL_TRACK_WHY_CONFIRMED, 1);
}

int32_t l3_ball_track_seed(l3_ball_track_t *track, const l3_target_obs_t *first,
                           const l3_target_obs_t *second)
{
    const l3_target_obs_t *pair[2];
    float gateBins = track->core.cfg.gateBins;
    uint32_t k;

    if (!track->armed || track->done || track->confirmed) {
        return 0;
    }
    pair[0] = first;
    pair[1] = second;
    l3_track_reset(&track->core);
    /* Known to be the ball: neither the frame-counted gate nor the
     * acquisition's confidence may refuse the pair (as l3_ball_track_adopt). */
    track->core.cfg.gateBins = 1.0e9F;
    for (k = 0U; k < 2U; k++) {
        l3_target_obs_t point = *pair[k];

        point.confidence = 1.0F;
        if (!l3_track_update(&track->core, &point, 1U, point.frame, point.timestampUs)) {
            track->core.cfg.gateBins = gateBins;
            l3_track_reset(&track->core);
            return l3_ball_track_note(track, L3_BALL_TRACK_WHY_NO_CANDIDATE, 0);
        }
    }
    track->core.cfg.gateBins = gateBins;
    return l3_ball_track_confirm(track);
}

/* 1 when the newest point is not far enough beyond the one stallFrames points
 * back for a ball still leaving at minDepartureMps (#429). */
static int32_t l3_ball_track_stalled(const l3_ball_track_t *track)
{
    const l3_ball_track_cfg_t *cfg = &track->cfg;
    l3_track_point_t newest;
    l3_track_point_t older;
    float seconds;
    float needBins;

    if (cfg->stallFrames == 0U || track->core.count <= cfg->stallFrames ||
        cfg->core.binWidthM <= 0.0F) {
        return 0;
    }
    if (!l3_track_point(&track->core, track->core.count - 1U, &newest) ||
        !l3_track_point(&track->core, track->core.count - 1U - cfg->stallFrames, &older)) {
        return 0;
    }
    seconds = (float)(newest.timestampUs - older.timestampUs) * 1.0e-6F;
    needBins = cfg->minDepartureMps * seconds / cfg->core.binWidthM - cfg->stallToleranceBins;
    return (newest.rangeBin - older.rangeBin) < needBins;
}

/* The most confident return in the origin gate at least displaceConfidence
 * and more confident than the unconfirmed first point, or -1: a smeared stray
 * taken first must not keep the ball, arriving behind it, from being offered
 * (20260916_184748). */
static int32_t l3_ball_track_displacer(const l3_ball_track_t *track,
                                       const l3_target_obs_t *targets, uint32_t n)
{
    l3_track_point_t first;
    int32_t best = -1;
    uint32_t i;

    if (!l3_track_point(&track->core, 0U, &first)) {
        return -1;
    }
    for (i = 0U; i < n; i++) {
        float beyond = targets[i].rangeBin - track->searchFromBin;

        if (beyond < track->cfg.minDepartureBins || beyond > track->cfg.originGateBins ||
            targets[i].confidence < track->cfg.displaceConfidence ||
            targets[i].confidence <= first.confidence) {
            continue;
        }
        if (best < 0 || targets[i].confidence > targets[best].confidence) {
            best = (int32_t)i;
        }
    }
    return best;
}

/* The core's gate around its prediction for this frame. */
static int32_t l3_ball_track_inGate(const l3_club_track_t *core, const l3_target_obs_t *target,
                                    uint32_t frame)
{
    float predicted = core->lastBin + core->velocityBinsPerFrame * (float)(frame - core->lastFrame);
    float error = target->rangeBin - predicted;

    return ((error < 0.0F) ? -error : error) <= core->cfg.gateBins;
}

static int32_t l3_ball_track_step(l3_ball_track_t *track, const l3_target_obs_t *targets,
                                  uint32_t n, uint32_t frame, uint32_t timestampUs,
                                  uint32_t skipIndex)
{
    l3_target_obs_t candidates[L3_OBS_MAX_TARGETS];
    uint32_t indices[L3_OBS_MAX_TARGETS];  /* candidate -> targets index */
    uint32_t kept = 0U;
    uint32_t i;
    int32_t appended;

    memset(candidates, 0, sizeof(candidates));
    track->lastTargetIndex = L3_TRACK_NO_TARGET;
    if (!track->armed) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_UNARMED, 0);
    }
    if (track->done) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_LOST, 0);
    }
    /* A ball never comes back toward the radar: nothing behind the last point
     * (or, before acquisition, at or short of the origin) can be it. Before
     * acquisition every candidate in the departure band is offered and the
     * core takes the most confident; the ball does not reliably outrun the
     * club's follow-through at once (the hypothesis search handles that). */
    if (track->core.active && track->confirmed) {
        uint8_t otherInGate = 0U;

        for (i = 0U; i < n && kept < L3_OBS_MAX_TARGETS; i++) {
            if (targets[i].rangeBin < track->core.lastBin - 0.5F || i == skipIndex) {
                continue;
            }
            otherInGate |= (uint8_t)l3_ball_track_inGate(&track->core, &targets[i], frame);
            indices[kept] = i;
            candidates[kept++] = targets[i];
        }
        if (skipIndex < n && !otherInGate && kept < L3_OBS_MAX_TARGETS &&
            targets[skipIndex].rangeBin >= track->core.lastBin - 0.5F) {
            /* Only the club's return is in the gate: the two share a bin. */
            indices[kept] = skipIndex;
            candidates[kept++] = targets[skipIndex];
        }
    } else {
        /* Acquiring, or confirming from a single point (whose prediction is
         * the point itself): only candidates in the departure band beyond the
         * reference (the origin, then the first point) are offered, which
         * excludes the impact echo, the resting club and the follow-through
         * behind the ball; the core then takes the most confident. */
        float reference = track->core.active ? track->core.lastBin : track->searchFromBin;
        float span = track->core.active ? track->cfg.core.gateBins : track->cfg.originGateBins;

        for (i = 0U; i < n && kept < L3_OBS_MAX_TARGETS; i++) {
            float beyond = targets[i].rangeBin - reference;

            if (beyond < track->cfg.minDepartureBins || beyond > span) {
                continue;
            }
            indices[kept] = i;
            candidates[kept++] = targets[i];
        }
    }
    if (kept == 0U && !track->core.active) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_NO_CANDIDATE, 0);
    }
    appended = l3_track_update(&track->core, candidates, kept, frame, timestampUs);
    if (!appended && !track->confirmed && track->core.count == 1U) {
        /* Nothing confirmed the first point: a confident departure replaces it. */
        int32_t displacer = l3_ball_track_displacer(track, targets, n);

        if (displacer >= 0) {
            l3_track_reset(&track->core);
            appended = l3_track_update(&track->core, &targets[displacer], 1U, frame,
                                       timestampUs);
            if (appended) {
                track->lastTargetIndex = (uint32_t)displacer;
                return l3_ball_track_note(track, L3_BALL_TRACK_WHY_ACQUIRED, 1);
            }
        }
    }
    if (appended && track->core.lastTargetIndex < kept) {
        track->lastTargetIndex = indices[track->core.lastTargetIndex];
    }
    if (!appended) {
        if (!track->core.active) {
            if (track->confirmed) {
                track->done = 1U;
                return l3_ball_track_note(track, L3_BALL_TRACK_WHY_LOST, 0);
            }
            return l3_ball_track_note(track, L3_BALL_TRACK_WHY_NO_CANDIDATE, 0);
        }
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_COASTED, 0);
    }
    if (track->core.count == 1U) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_ACQUIRED, 1);
    }
    if (!track->confirmed) {
        return l3_ball_track_confirm(track);
    }
    if (l3_ball_track_stalled(track)) {
        /* Not a flight: forget it and search again (not done), beyond its
         * furthest point. The golfer stands beside the tee and the ball flies
         * past them; from the tee the next still return would be taken again. */
        l3_track_point_t point;
        uint32_t k;

        for (k = 0U; k < track->core.count; k++) {
            if (l3_track_point(&track->core, k, &point) && point.rangeBin > track->searchFromBin) {
                track->searchFromBin = point.rangeBin;
            }
        }
        l3_track_reset(&track->core);
        track->confirmed = 0U;
        track->lastTargetIndex = L3_TRACK_NO_TARGET;
        (void)l3_ball_track_note(track, L3_BALL_TRACK_WHY_STALLED, 0);
        /* A ball already beyond it is taken on this frame: by the next, with
         * nothing tracked, the post scan covers only the bins just beyond the
         * band and the ball has flown past them. Recurses at most once: the
         * new acquisition is unconfirmed, so it cannot stall. */
        for (i = 0U; i < n; i++) {
            float beyond = targets[i].rangeBin - track->searchFromBin;

            if (beyond >= track->cfg.minDepartureBins && beyond <= track->cfg.originGateBins) {
                return l3_ball_track_step(track, targets, n, frame, timestampUs, skipIndex);
            }
        }
        return 0;
    }
    l3_ball_track_trim_head(track);
    return l3_ball_track_note(track, L3_BALL_TRACK_WHY_TRACKED, 1);
}

#if L3_BALL_HYPOTHESES
/* Once the ball is chosen (or the search is over) the hypotheses claim no
 * target: nothing downstream estimates angles for them. */
static void l3_ball_track_quietHyps(l3_ball_track_t *track)
{
    uint32_t i;

    for (i = 0U; i < L3_BALL_HYP_MAX; i++) {
        track->hyps.hyp[i].lastTargetIndex = L3_BALL_HYP_NONE;
    }
}

/* The classified hypothesis becomes the track: its points (angles included)
 * seed the core in order, and tracking carries on from them. With recovery
 * the frames it missed are first recovered from the history and merged in. */
static int32_t l3_ball_track_adopt(l3_ball_track_t *track, uint32_t index)
{
    const l3_ball_hyp_t *hyp = &track->hyps.hyp[index];
    const l3_ball_hyp_point_t *points = hyp->points;
    uint32_t count = hyp->count;
    float gateBins = track->core.cfg.gateBins;
    uint32_t k;
#if L3_BALL_RECOVER
    static l3_ball_hyp_point_t merged[L3_TRACK_POINTS];
    l3_ball_recover_result_t rec;

    if (track->cfg.recover) {
        count = l3_ball_recover(&track->cfg.rec, &track->history, hyp,
                                track->anchor.acceptFromBin, merged, L3_TRACK_POINTS, &rec);
        points = merged;
        track->verdict.recovered = rec.recovered;
        track->verdict.recoveredFirstFrame = rec.firstFrame;
        track->verdict.recoveredMask = rec.mask;
    }
#endif

    l3_track_reset(&track->core);
    /* The points were associated on timestamps by the hypothesis already;
     * the core's frame-counted gate must not refuse them on the way in. */
    track->core.cfg.gateBins = 1.0e9F;
    for (k = 0U; k < count; k++) {
        const l3_ball_hyp_point_t *p = &points[k];
        l3_target_obs_t seed;

        memset(&seed, 0, sizeof(seed));
        seed.frame = p->frame;
        seed.timestampUs = p->timestampUs;
        seed.peakBin = (uint8_t)(p->rangeBin + 0.5F);
        seed.rangeBin = p->rangeBin;
        seed.stat = p->stat;
        seed.peak = p->stat;
        seed.dopplerAliasMps = p->dopplerAliasMps;
        seed.coherence = p->coherence;
        seed.confidence = 1.0F;
        if (!l3_track_update(&track->core, &seed, 1U, p->frame, p->timestampUs)) {
            track->core.cfg.gateBins = gateBins;
            l3_track_reset(&track->core);
            return l3_ball_track_note(track, L3_BALL_TRACK_WHY_SEARCHING, 0);
        }
        if (p->anglesValid) {
            (void)l3_track_set_angles(&track->core, p->azimuthRad, p->elevationRad,
                                      p->anglesValid, p->angleConfidence);
        }
    }
    track->core.cfg.gateBins = gateBins;
    track->confirmed = 1U;
    track->lastTargetIndex = hyp->lastTargetIndex;
    l3_ball_track_quietHyps(track);
    return l3_ball_track_note(track, L3_BALL_TRACK_WHY_CONFIRMED,
                              (hyp->lastTargetIndex != L3_BALL_HYP_NONE) ? 1 : 0);
}
#endif /* L3_BALL_HYPOTHESES */

/* l3_ball_track_update_joint over the targets the track may use (the snr
 * filter already applied); indices it reports are into these targets. */
static int32_t l3_ball_track_joint(l3_ball_track_t *track, const l3_target_obs_t *targets,
                                   uint32_t n, uint32_t frame, uint32_t timestampUs,
                                   uint32_t clubIndex)
{
#if L3_BALL_HYPOTHESES
    uint32_t skip = track->cfg.skipClubClaim ? clubIndex : L3_TRACK_NO_TARGET;

    if (!track->cfg.useHypotheses) {
        return l3_ball_track_step(track, targets, n, frame, timestampUs, L3_TRACK_NO_TARGET);
    }
    track->lastTargetIndex = L3_TRACK_NO_TARGET;
    if (!track->armed || track->done || track->confirmed) {
        l3_ball_track_quietHyps(track);
    }
    if (!track->armed) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_UNARMED, 0);
    }
    if (track->done) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_LOST, 0);
    }
    if (track->confirmed) {
        return l3_ball_track_step(track, targets, n, frame, timestampUs, skip);
    }
    (void)l3_ball_hyps_update(&track->hyps, targets, n, frame, timestampUs, clubIndex);
    l3_ball_hyps_classify(&track->hyps, &track->verdict);
    if (track->verdict.index < 0) {
        return l3_ball_track_note(track, L3_BALL_TRACK_WHY_SEARCHING, 0);
    }
    return l3_ball_track_adopt(track, (uint32_t)track->verdict.index);
#else
    (void)clubIndex;
    return l3_ball_track_step(track, targets, n, frame, timestampUs, L3_TRACK_NO_TARGET);
#endif
}

#if L3_BALL_RECOVER
/* An index into the filtered targets back to the caller's list. */
static uint32_t l3_ball_track_original(const uint32_t *original, uint32_t kept, uint32_t index)
{
    return (index < kept) ? original[index] : index;
}
#endif

int32_t l3_ball_track_update_joint(l3_ball_track_t *track, const l3_target_obs_t *targets,
                                   uint32_t n, uint32_t frame, uint32_t timestampUs,
                                   uint32_t clubIndex)
{
#if L3_BALL_RECOVER
    static l3_target_obs_t usable[L3_OBS_MAX_TARGETS];
    static uint32_t original[L3_OBS_MAX_TARGETS];  /* usable index -> caller index */
    uint32_t kept = 0U;
    uint32_t keptClub = L3_TRACK_NO_TARGET;
    uint32_t i;
    int32_t appended;

    if (!track->cfg.recover) {
        return l3_ball_track_joint(track, targets, n, frame, timestampUs, clubIndex);
    }
    if (track->cfg.useHypotheses && track->armed && !track->done && !track->confirmed) {
        /* Searching: the history keeps the whole frame, weaker returns included. */
        l3_ball_history_push(&track->history, targets, n, frame, timestampUs, clubIndex);
    }
    if (!(track->cfg.historySnr > 0.0F && track->cfg.historySnr < track->cfg.snr)) {
        return l3_ball_track_joint(track, targets, n, frame, timestampUs, clubIndex);
    }
    /* Of this track, only the history holds the returns under snr: every
     * branch (legacy, search, confirmed) sees the caller's targets at snr, and
     * every index it reports is mapped back into the caller's list. (The
     * caller's club follow sees the lowered list: l3_ball_track_extract_snr.) */
    for (i = 0U; i < n && i < L3_OBS_MAX_TARGETS; i++) {
        if (targets[i].snr >= track->cfg.snr) {
            if (i == clubIndex) {
                keptClub = kept;
            }
            original[kept] = i;
            usable[kept++] = targets[i];
        }
    }
    appended = l3_ball_track_joint(track, usable, kept, frame, timestampUs, keptClub);
    track->lastTargetIndex = l3_ball_track_original(original, kept, track->lastTargetIndex);
    for (i = 0U; i < L3_BALL_HYP_MAX; i++) {
        track->hyps.hyp[i].lastTargetIndex =
            l3_ball_track_original(original, kept, track->hyps.hyp[i].lastTargetIndex);
    }
    return appended;
#else
    return l3_ball_track_joint(track, targets, n, frame, timestampUs, clubIndex);
#endif
}

int32_t l3_ball_track_update(l3_ball_track_t *track, const l3_target_obs_t *targets, uint32_t n,
                             uint32_t frame, uint32_t timestampUs)
{
    return l3_ball_track_update_joint(track, targets, n, frame, timestampUs, L3_TRACK_NO_TARGET);
}

void l3_ball_track_note_club(l3_ball_track_t *track, uint32_t frame, uint32_t clubIndex)
{
#if L3_BALL_RECOVER
    l3_ball_history_mark_club(&track->history, frame, clubIndex);
#else
    (void)track;
    (void)frame;
    (void)clubIndex;
#endif
}

float l3_ball_track_extract_snr(const l3_ball_track_cfg_t *cfg, float searchSnr)
{
#if L3_BALL_RECOVER
    /* Only the search fills the history: the legacy acquisition keeps snr. */
    if (cfg->recover && cfg->useHypotheses && cfg->historySnr > 0.0F &&
        cfg->historySnr < searchSnr) {
        return cfg->historySnr;
    }
#else
    (void)cfg;
#endif
    return searchSnr;
}

uint32_t l3_ball_track_struct_bytes(void)
{
    return (uint32_t)sizeof(l3_ball_track_t);
}

int32_t l3_ball_track_set_angles(l3_ball_track_t *track, float azimuthRad, float elevationRad,
                                 uint8_t anglesValid, float angleConfidence)
{
    return l3_track_set_angles(&track->core, azimuthRad, elevationRad, anglesValid,
                               angleConfidence);
}

/* Range (bins) of the line fitted over points [first, last) at
 * timestampUs, or the last point's bin when the line is degenerate. */
static float l3_ball_track_line_at(const l3_club_track_t *core, uint32_t first, uint32_t last,
                                   uint32_t timestampUs)
{
    l3_track_point_t p;
    float t0;
    float sumT = 0.0F;
    float sumB = 0.0F;
    float sumTT = 0.0F;
    float sumTB = 0.0F;
    float n = (float)(last - first);
    float denominator;
    float slope;
    uint32_t i;

    (void)l3_track_point(core, first, &p);
    t0 = (float)p.timestampUs;
    for (i = first; i < last; i++) {
        float t;

        (void)l3_track_point(core, i, &p);
        t = ((float)p.timestampUs - t0) * 1.0e-6F;
        sumT += t;
        sumB += p.rangeBin;
        sumTT += t * t;
        sumTB += t * p.rangeBin;
    }
    denominator = n * sumTT - sumT * sumT;
    if (denominator <= 0.0F) {
        return p.rangeBin;
    }
    slope = (n * sumTB - sumT * sumB) / denominator;
    return (sumB - slope * sumT) / n + slope * (((float)timestampUs - t0) * 1.0e-6F);
}

/* 1 when point first is more than launchHeadTolBins off the line through the
 * points after it, up to launchPoints of them (at least three). */
static int32_t l3_ball_track_head_off(const l3_ball_track_t *track, uint32_t first)
{
    const l3_club_track_t *core = &track->core;
    float tol = track->cfg.launchHeadTolBins;
    l3_track_point_t head;
    float off;
    uint32_t last = first + 1U + track->cfg.launchPoints;

    if (last > core->count) {
        last = core->count;
    }
    (void)l3_track_point(core, first, &head);
    off = head.rangeBin - l3_ball_track_line_at(core, first + 1U, last, head.timestampUs);
    return off > tol || off < -tol;
}

/* Index of the first point the launch fits: the oldest points more than
 * launchHeadTolBins off the line through the launchPoints points after them
 * are skipped, as long as three remain (l3_ball_track_cfg_t). The line is
 * local, so a long flight's drag does not bend it away from its own start. */
uint32_t l3_ball_track_launch_first(const l3_ball_track_t *track)
{
    uint32_t first = 0U;

    if (track->cfg.launchHeadTolBins <= 0.0F) {
        return 0U;
    }
    /* first + 1 .. count must hold three points to fit the line, and the
     * launch three after skipping. */
    while (first + 4U <= track->core.count && l3_ball_track_head_off(track, first)) {
        first++;
    }
    return first;
}

/* Drop the head points that are not on the ball's line, each judged with all
 * launchPoints points after it (l3_ball_track_cfg_t.launchHeadTolBins). */
static void l3_ball_track_trim_head(l3_ball_track_t *track)
{
    uint32_t need = track->cfg.launchPoints + 1U;

    if (track->cfg.launchHeadTolBins <= 0.0F || track->cfg.launchPoints < 3U) {
        return;
    }
    while (track->core.count >= need && l3_ball_track_head_off(track, 0U)) {
        l3_track_drop_oldest(&track->core, 1U);
    }
}

uint32_t l3_ball_track_launch(const l3_ball_track_t *track, l3_launch_t *out)
{
    l3_delivery_t fit;
    uint32_t used;

    memset(out, 0, sizeof(*out));
    if (!track->confirmed) {
        return 0U;
    }
    if (track->fromLine) {
        /* The outward line's points: all of them are the ball's. */
        used = l3_track_delivery_range(&track->core, 0U, track->core.count,
                                       track->core.count, &fit);
    } else {
        used = l3_track_delivery_range(&track->core, l3_ball_track_launch_first(track),
                                       track->cfg.launchPoints, track->cfg.launchPoints,
                                       &fit);
    }
    if (used == 0U) {
        return 0U;
    }
    l3_launch_from_delivery(&fit, track->impactTimestampUs, out);
    if (out->speedMps > track->cfg.maxSpeedMps) {
        /* Faster than any ball: a walk through noise, not a flight (#429). */
        memset(out, 0, sizeof(*out));
        return 0U;
    }
    /* The direction is l3_ball_track_reconstruct's, once per shot. */
    out->hlaValid = 0U;
    out->vlaValid = 0U;
    out->hlaRad = 0.0F;
    out->vlaRad = 0.0F;
    return used;
}

uint32_t l3_ball_track_adopt_line(l3_ball_track_t *track, const l3_ball_line_t *line)
{
    uint32_t i;

    if (!track->armed || line->why != L3_BALL_LINE_WHY_ADOPT || line->count == 0U) {
        return 0U;
    }
    l3_track_reset(&track->core);
    for (i = 0U; i < line->count && i < L3_TRACK_POINTS; i++) {
        const l3_ball_line_point_t *from = &line->points[i];
        l3_track_point_t point;

        if (!from->coherent) {
            continue;
        }
        memset(&point, 0, sizeof(point));
        point.frame = from->frame;
        point.timestampUs = from->timestampUs;
        point.rangeBin = from->rangeBin;
        point.rangeM = from->rangeBin * track->core.cfg.binWidthM;
        point.radialVelocityMps = line->speedMps;
        point.dopplerAliasMps = from->dopplerAliasMps;
        point.energy = from->energy;
        point.coherence = from->coherence;
        point.confidence = from->confidence;
        l3_track_append_point(&track->core, &point);
    }
    track->confirmed = 1U;
    track->done = 1U;
    track->fromLine = 1U;
    track->why = L3_BALL_TRACK_WHY_TRACKED;
    track->lastTargetIndex = L3_TRACK_NO_TARGET;
    return track->core.count;
}

uint32_t l3_ball_track_settle_angles(l3_ball_track_t *track, const l3_ball_angles_t *kept,
                                     const l3_radar_cal_t *cal, const l3_launch_t *launch,
                                     l3_ball_angles_report_t *report)
{
    if (report != NULL) {
        memset(report, 0, sizeof(*report));
        report->held = track->core.count;
    }
    if (!track->confirmed || !launch->speedValid || !(launch->radialSpeedMps > 0.0F)) {
        return 0U;
    }
    return l3_ball_angles_settle(kept, cal, launch->radialSpeedMps, &track->core, report);
}

uint32_t l3_ball_track_reconstruct(l3_ball_track_t *track, l3_launch_t *launch)
{
    l3_ball_fit_t fit;
    l3_vec3_t u;

    launch->hlaValid = 0U;
    launch->vlaValid = 0U;
    launch->hlaRad = 0.0F;
    launch->vlaRad = 0.0F;
    launch->anglesAccepted = 0U;
    launch->angleRmsRad = 0.0F;
    launch->angleWhy = L3_BALL_FIT_WHY_NONE;
    launch->angleEdges = 0U;
    if (!track->confirmed) {
        l3_track_unfilter_all(&track->core);
        return 0U;
    }
    (void)l3_ball_fit_run(&track->cfg.fit, &track->origin, &track->core, &fit);
    launch->anglesAccepted = (uint8_t)((fit.accepted > 0xFFU) ? 0xFFU : fit.accepted);
    launch->angleRmsRad = fit.rmsRad;
    launch->angleWhy = fit.why;
    launch->angleEdges = fit.edges;
    if (!fit.valid) {
        return 0U;
    }
    /* The VLA is pinned; the HLA only when its own sigma says so, and the
     * velocity then lies on the flight line (HLA 0). */
    launch->hlaRad = fit.hlaValid ? fit.hlaRad : 0.0F;
    launch->vlaRad = fit.vlaRad;
    launch->hlaValid = fit.hlaValid;
    launch->vlaValid = 1U;
    launch->launchPosition = fit.tee;
    if (launch->speedValid) {
        l3_ball_fit_direction(launch->hlaRad, fit.vlaRad, &u);
        launch->velocity.x = launch->speedMps * u.x;
        launch->velocity.y = launch->speedMps * u.y;
        launch->velocity.z = launch->speedMps * u.z;
    }
    return fit.accepted;
}

uint32_t l3_ball_track_doppler_speed(const l3_ball_track_t *track,
                                     const l3_ball_angles_report_t *report,
                                     l3_launch_t *launch)
{
    l3_vec3_t u;
    float speed = 0.0F;
    uint32_t used;

    launch->dopplerPoints = 0U;
    if (!track->confirmed || !launch->speedValid) {
        return 0U;
    }
    if (launch->vlaValid) {
        l3_ball_fit_direction(0.0F, launch->vlaRad, &u);
        used = l3_ball_angles_speed(report, &track->core, &launch->launchPosition, &u, &speed);
    } else {
        used = l3_ball_angles_speed(report, &track->core, NULL, NULL, &speed);
    }
    if (used == 0U || speed > track->cfg.maxSpeedMps) {
        return 0U;
    }
    launch->speedMps = speed;
    launch->dopplerPoints = (uint8_t)used;
    if (launch->vlaValid) {
        l3_ball_fit_direction(launch->hlaRad, launch->vlaRad, &u);
        launch->velocity.x = speed * u.x;
        launch->velocity.y = speed * u.y;
        launch->velocity.z = speed * u.z;
    }
    return used;
}

const char *l3_ball_track_why_name(uint8_t why)
{
    return (why < L3_BALL_TRACK_WHY_COUNT) ? kWhyNames[why] : "?";
}

int32_t l3_ball_track_format_status(const l3_ball_track_t *track, char *out, uint32_t cap)
{
    char originText[16];
    char binText[16];
#if L3_BALL_HYPOTHESES
    unsigned recovered = (unsigned)track->verdict.recovered;
#else
    unsigned recovered = 0U;
#endif

    l3_text_fixed2(track->originBin, originText, sizeof(originText));
    l3_text_fixed2(track->core.lastBin, binText, sizeof(binText));
    return snprintf(out, cap,
                    "balltrack armed=%u confirmed=%u done=%u why=%s count=%u origin=%s bin=%s "
                    "impact=%u acq=%u slow=%u fast=%u lost=%u rec=%u",
                    (unsigned)track->armed, (unsigned)track->confirmed, (unsigned)track->done,
                    l3_ball_track_why_name(track->why), (unsigned)track->core.count, originText,
                    binText, (unsigned)track->impactTimestampUs,
                    (unsigned)track->counters[L3_BALL_TRACK_WHY_ACQUIRED],
                    (unsigned)track->counters[L3_BALL_TRACK_WHY_TOO_SLOW],
                    (unsigned)track->counters[L3_BALL_TRACK_WHY_TOO_FAST],
                    (unsigned)track->counters[L3_BALL_TRACK_WHY_LOST], recovered);
}

