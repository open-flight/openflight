/*
 * l3_fire.c - the self-trigger's fire record (see l3_fire.h). Pure C.
 */
#include <stdio.h>
#include <string.h>

#include "l3_fire.h"
#include "l3_text.h"

void l3_fire_record_clear(l3_fire_record_t *record)
{
    memset((void *)record, 0, sizeof(*record));
}

static uint16_t l3_fire_u16(uint32_t value)
{
    return (value > 0xFFFFU) ? 0xFFFFU : (uint16_t)value;
}

void l3_fire_record_take(l3_fire_record_t *record, uint8_t source, uint32_t frame,
                         uint32_t destBin, const l3_trig_t *trig,
                         const l3_club_track_t *track, const l3_impact_t *impact,
                         const l3_leave_t *leave, const l3_band_t *band)
{
    l3_track_point_t point;
    uint32_t i;
    uint32_t bins;

    l3_fire_record_clear(record);
    record->valid = 1U;
    record->source = source;
    /* Until l3_fire_record_set_aim says otherwise: the tee, no lock, no time. */
    record->destSource = (uint8_t)L3_TRIG_DEST_TEE;
    record->lockedBin = (uint16_t)L3_TRIG_NO_BIN;
    record->noticeUs = L3_FIRE_NO_TIME;
    record->cause = impact->cause;
    record->frame = frame;
    record->impactTimestampUs =
        (source == L3_FIRE_SOURCE_LEAVE) ? leave->impactTimestampUs : impact->impactTimestampUs;
    record->destBin = l3_fire_u16(destBin);
    record->teeBin = l3_fire_u16(trig->cfg.teeBin);
    record->approachBins = l3_fire_u16(trig->cfg.approachBins);
    record->pastBins = l3_fire_u16(trig->cfg.pastBins);
    record->stat = (uint8_t)trig->cfg.stat;
    record->bandValid = band->valid;
    record->trackWhy = track->why;
    record->leaveFired = leave->fired;
    record->floor = trig->floor;
    record->threshold = l3_trig_threshold(trig);
    record->snr = trig->cfg.snr;
    record->trigFrames = trig->frames;
    record->bandLoBin = band->loBin;
    record->bandHiBin = band->hiBin;
    record->offsetS = impact->offsetS;
    record->horizonS = impact->cfg.horizonS;
    record->endM = impact->cfg.endM;
    record->endMinMps = impact->cfg.endMinMps;
    record->leaveSpeedMps = leave->speedMps;
    record->leaveStartBin = leave->startBin;
    bins = (trig->maxBins <= L3_FIRE_MAX_BINS) ? trig->maxBins : L3_FIRE_MAX_BINS;
    record->maxFirstBin = l3_fire_u16(trig->maxFirstBin);
    record->maxBins = (uint16_t)bins;
    for (i = 0U; i < bins; i++) {
        record->maxStat[i] = trig->maxStat[i];
    }
    for (i = 0U; i < L3_FIRE_POINTS && l3_track_point(track, i, &point); i++) {
        record->point[i].frame = point.frame;
        record->point[i].timestampUs = point.timestampUs;
        record->point[i].rangeBin = point.rangeBin;
        record->point[i].radialVelocityMps = point.radialVelocityMps;
        record->point[i].energy = point.energy;
    }
    record->points = (uint8_t)i;
}

const char *l3_fire_source_name(uint8_t source)
{
    switch (source) {
    case L3_FIRE_SOURCE_RANGE:
        return "range";
    case L3_FIRE_SOURCE_LEAVE:
        return "leave";
    default:
        return "none";
    }
}

int32_t l3_fire_record_format(const l3_fire_record_t *record, char *out, uint32_t cap)
{
    char floorText[16];
    char thrText[16];
    char snrText[16];
    char offsetText[16];

    if (record->valid == 0U) {
        return snprintf(out, cap, "fire valid=0");
    }
    l3_text_fixed2(record->floor, floorText, sizeof(floorText));
    l3_text_fixed2(record->threshold, thrText, sizeof(thrText));
    l3_text_fixed2(record->snr, snrText, sizeof(snrText));
    l3_text_fixed2(record->offsetS * 1000.0F, offsetText, sizeof(offsetText));
    return snprintf(out, cap,
                    "fire valid=1 source=%s cause=%s frame=%u dest=%u tee=%u floor=%s thr=%s "
                    "snr=%s frames=%u offsetms=%s t=%u points=%u band=%u leave=%u",
                    l3_fire_source_name(record->source), l3_impact_cause_name(record->cause),
                    (unsigned)record->frame, (unsigned)record->destBin,
                    (unsigned)record->teeBin, floorText, thrText, snrText,
                    (unsigned)record->trigFrames, offsetText,
                    (unsigned)record->impactTimestampUs, (unsigned)record->points,
                    (unsigned)record->bandValid, (unsigned)record->leaveFired);
}

void l3_fire_record_set_aim(l3_fire_record_t *record, const l3_trig_dest_t *dest,
                            uint32_t noticeUs)
{
    record->destSource = dest->source;
    record->leadBins = dest->leadBins;
    record->lockedBin = l3_fire_u16(dest->lockedBin);
    record->noticeUs = noticeUs;
}

int32_t l3_fire_record_format_aim(const l3_fire_record_t *record, char *out, uint32_t cap)
{
    char lockedText[8];
    char noticeText[12];

    if (record->valid == 0U) {
        return 0;
    }
    if (record->lockedBin == (uint16_t)L3_TRIG_NO_BIN) {
        (void)snprintf(lockedText, sizeof(lockedText), "-");
    } else {
        (void)snprintf(lockedText, sizeof(lockedText), "%u", (unsigned)record->lockedBin);
    }
    if (record->noticeUs == L3_FIRE_NO_TIME) {
        (void)snprintf(noticeText, sizeof(noticeText), "-");
    } else {
        (void)snprintf(noticeText, sizeof(noticeText), "%u", (unsigned)record->noticeUs);
    }
    return snprintf(out, cap, "fireaim dest=%s locked=%s lead=%u noticeus=%s",
                    l3_trig_dest_name(record->destSource), lockedText,
                    (unsigned)record->leadBins, noticeText);
}

int32_t l3_fire_record_format_point(const l3_fire_record_t *record, uint32_t index, char *out,
                                    uint32_t cap)
{
    const l3_fire_point_t *point;
    char binText[16];
    char vrText[16];
    char energyText[24];

    if (record->valid == 0U || index >= record->points) {
        return 0;
    }
    point = &record->point[index];
    l3_text_fixed2(point->rangeBin, binText, sizeof(binText));
    l3_text_fixed2(point->radialVelocityMps, vrText, sizeof(vrText));
    l3_text_fixed2(point->energy, energyText, sizeof(energyText));
    return snprintf(out, cap, "firept i=%u frame=%u t=%u bin=%s vr=%s energy=%s",
                    (unsigned)index, (unsigned)point->frame, (unsigned)point->timestampUs,
                    binText, vrText, energyText);
}

uint32_t l3_fire_record_size(void)
{
    return (uint32_t)sizeof(l3_fire_record_t);
}
