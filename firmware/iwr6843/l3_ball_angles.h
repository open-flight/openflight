/* IWR6843 ball angles settled at RESULT.
 *
 * A point's angles need its TDM phase undone, which needs the target's speed
 * to within half an alias step (l3_angle.h: 9 m/s at a 135 us loop). A ball
 * track's first points have no such speed: the range rate over two or three
 * points is off by more than that nearly as often as not, the estimate takes
 * another alias class, and the point's direction is thrown tens of degrees
 * off (on the 2026-11-01 and 2026-12-10 TrackMan sessions, 16 of the 38
 * angles on a ball track's first three points, 1 of the 78 after them).
 *
 * So every ball point's channels are kept, keyed by the point's timestamp and
 * range bin (two candidates can share a frame), and at RESULT each held
 * point's angles are estimated again with the speed the whole track gives.
 * A track's first point, which had no range rate at all when it was appended,
 * gets its angles here too.
 *
 * The report carries the settled points' median Doppler speed: the range
 * rate only names the alias, the Doppler it resolves is the finer speed.
 * (Dropping the angles of a point whose Doppler is 3 m/s off that median,
 * another mover in the ball's bin, was tried on the same sessions and on
 * meiguopiwang's 2026-12-11: 18 points dropped, no launch angle gained and
 * none improved, so nothing is dropped.)
 *
 * The store is a ring as deep as the track's (L3_TRACK_POINTS): the points a
 * track holds are its newest, so their channels are still in it. The two
 * points the ball-leave fallback seeds a track with were seen before impact,
 * when no channels are kept, so they stay as they were and count as missing.
 * Pure C, no hardware; 4.0 KB, which the board keeps in HS-RAM.
 */
#ifndef L3_BALL_ANGLES_H
#define L3_BALL_ANGLES_H

#include <stdint.h>

#include "l3_angle.h"
#include "l3_club_track.h"

#define L3_BALL_ANGLES_DEPTH L3_TRACK_POINTS
/* A kept slot is a point's when their range bins agree this closely: the
 * point's bin is a copy of the one kept, another target's is bins away. */
#define L3_BALL_ANGLES_SAME_BIN 0.01F

typedef struct {
    uint32_t timestampUs;          /* the track point's */
    float    rangeBin;             /* and its sub-bin range */
    l3_angle_snapshot_t snapshot;  /* its channels, taken while the frame was valid */
} l3_ball_angles_slot_t;

typedef struct {
    l3_ball_angles_slot_t slots[L3_BALL_ANGLES_DEPTH]; /* a ring; the oldest is overwritten */
    uint32_t next;                                     /* where the next one goes */
    uint32_t count;
} l3_ball_angles_t;

typedef struct {
    uint32_t held;       /* the track's points */
    uint32_t settled;    /* given angles from their kept channels */
    uint32_t realiased;  /* of those, estimated before with another alias class */
    uint32_t added;      /* of those, had no angles before (a track's first point) */
    uint32_t missing;    /* no kept channels: left as they were */
    float    dopplerMps; /* the settled points' median Doppler speed; 0 under three */
} l3_ball_angles_report_t;

uint32_t l3_ball_angles_size(void);
void l3_ball_angles_init(l3_ball_angles_t *kept);
/* Keep a point's channels. snapshot->radialVelocityMps is the velocity its
 * first estimate used (0 when it had none). */
void l3_ball_angles_keep(l3_ball_angles_t *kept, uint32_t timestampUs, float rangeBin,
                         const l3_angle_snapshot_t *snapshot);
/* The channels kept for the point with that timestamp and range bin, or NULL. */
const l3_ball_angles_slot_t *l3_ball_angles_find(const l3_ball_angles_t *kept,
                                                 uint32_t timestampUs, float rangeBin);
/* Estimate every held point of core again with radialSpeedMps resolving the
 * alias. Returns how many points now carry angles from here; report (may be
 * NULL) says what happened to the rest. */
uint32_t l3_ball_angles_settle(const l3_ball_angles_t *kept, const l3_radar_cal_t *cal,
                               float radialSpeedMps, l3_club_track_t *core,
                               l3_ball_angles_report_t *report);
/* "ballangles held=H settled=S realiased=R added=A missing=M doppler=D": the
 * report as a status line; snprintf semantics. */
int32_t l3_ball_angles_format(const l3_ball_angles_report_t *report, char *out, uint32_t cap);

#endif /* L3_BALL_ANGLES_H */
