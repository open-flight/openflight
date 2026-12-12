/* Stage-1c L3 burst-dump wire format.
 *
 * MUST stay byte-for-byte in sync with src/openflight/iwr6843/dump.py (HEADER =
 * struct.Struct("<4sHHHBBHBBHH")). Little-endian. 20-byte header, then payload:
 *   raw fmt:
 *     for each frame, each chirp, each rx: n_samples * (int16 Im, int16 Re).
 *   range-bin fmt 1:
 *     for each frame, each chirp, each rx: n_samples selected range bins *
 *     (int16 Im, int16 Re), where _pad carries the first range-bin index.
 *   range-bin fmt 2 (version 4+):
 *     n_frames uint8 start-bin values immediately follow this header, then
 *     the same frame/chirp/rx/IQ payload. Each frame can therefore retain a
 *     different contiguous range window without making the decoder guess.
 *   range-bin fmt 3 (version 5+):
 *     n_frames pairs of uint8 (start-bin, bin-count) follow this header.
 *     Frame payloads then follow in order, each containing only its declared
 *     bin count. n_samples is the maximum frame width, not a payload stride.
 *   range-bin fmt 4 (version 6+):
 *     n_frames packed descriptors (uint8 start-bin, uint8 bin-count,
 *     uint16 delta-us) follow this header. delta-us is elapsed time since the
 *     previous retained frame and is zero for the first descriptor. This
 *     represents dense pre-trigger and decimated post-trigger timing exactly.
 *   range-bin fmt 5 (version 6+):
 *     same descriptors as fmt 4, then n_frames uint16 frame scale values,
 *     then int8 Im/Re payload. Decoder expands each frame sample as
 *     int8_value * frame_scale. Capture cadence and range windows are unchanged.
 *   temperature extension (version 5 for fixed-width formats, version 7 for
 *     variable-width formats):
 *     a 24-byte temperature report immediately follows the fixed header.
 *   clutter extension (version 10: version 7 plus this): after the
 *     temperature report, l3_clutter_report_t, then count float32 means,
 *     count float32 spreads and count uint8 update counts -- the tee band's
 *     noise map (l3_band_noise_t) as it stood at the dump. A capture has too
 *     few idle frames for a replay to learn it (2026-10-01). The report also
 *     names the range window the HWA applied (l3_window.h).
 *   fire extension (version 11: version 10 plus this, firmware 1.0.5): after
 *     the clutter map's update counts, l3_fire_record_t (l3_fire.h, packed):
 *     the state the self-trigger fired from -- its running floor and
 *     threshold, the settings, the rule, the destination and band bins, the
 *     per-bin max-hold and the club track's points. valid=0 when the board
 *     did not fire since its last rearm (a GPIO edge). A replay starts from
 *     it instead of cold (#387).
 *   aim extension (version 12: version 11 plus this, firmware 1.0.6): the
 *     fire record grows a tail -- where the trigger aimed (tee, ball or the
 *     fallback), the locked ball's bin, the follow lead and how long after
 *     its frame was stored the Triggered notice was queued (#386). The rest
 *     of the record is laid out as in version 11.
 * Chirp order is TDM-interleaved: chirp c -> tx = c % n_tx, loop = c / n_tx.
 */
#ifndef L3_DUMP_FORMAT_H
#define L3_DUMP_FORMAT_H

#include <stdint.h>

#define L3_DUMP_MAGIC       "ILD1"
#define L3_DUMP_VERSION     3   /* v2: trigger_frame = oldest ring slot;
                                 * v3: frame_period_us populated */
#define L3_DUMP_VERSION_WINDOWED 4
#define L3_DUMP_VERSION_VARIABLE 5
#define L3_DUMP_VERSION_TIMED    6
#define L3_DUMP_VERSION_TEMPERATURE 5
#define L3_DUMP_VERSION_CAPTURE_TEMPERATURE 7
#define L3_DUMP_VERSION_CLUTTER 10
#define L3_DUMP_VERSION_FIRE 11
#define L3_DUMP_VERSION_AIM  12  /* v11 plus the fire record's aim and notice tail (firmware 1.0.6) */
#define L3_SAMPLE_INT16_IQ  0
#define L3_SAMPLE_RANGE_FFT_IQ16 1
#define L3_SAMPLE_RANGE_FFT_IQ16_WINDOWED 2
#define L3_SAMPLE_RANGE_FFT_IQ16_VARIABLE 3
#define L3_SAMPLE_RANGE_FFT_IQ16_VARIABLE_TIMED 4
#define L3_SAMPLE_RANGE_FFT_IQ8_VARIABLE_TIMED 5

/* l3sparse: the host's "cells N f b ..." request must fit this buffer,
 * including the terminating NUL. openflight.iwr6843.sparse mirrors it as
 * SPARSE_REQUEST_MAX_BYTES; tests/test_iwr6843_sparse.py checks they match. */
#define L3_SPARSE_REQUEST_MAX 768U
/* How long l3sparse waits for that request after streaming the power. */
#define L3_SPARSE_REQUEST_TIMEOUT_MS 5000U

typedef struct __attribute__((packed)) {
    char     magic[4];          /* "ILD1" */
    uint16_t version;           /* L3_DUMP_VERSION */
    uint16_t n_frames;          /* frames in this dump window */
    uint16_t chirps_per_frame;  /* n_tx * loops */
    uint8_t  n_tx;
    uint8_t  n_rx;
    uint16_t n_samples;         /* raw ADC count, or max stored snapshot width */
    uint8_t  sample_fmt;        /* one of L3_SAMPLE_* */
    uint8_t  _pad;              /* fmt 1: first range-bin index */
    uint16_t trigger_frame;     /* v2+: OLDEST ring slot = time-order start
                                 * (slots stream in memory order; rotate by
                                 * this to get chronological frames). 0 in v1. */
    uint16_t frame_period_us;   /* v3+: frame periodicity in microseconds
                                 * (self-describing timing for the range-walk
                                 * speed fit). 0 in v1/v2 dumps (was padding). */
} l3_dump_header_t;             /* sizeof == 20 */

typedef struct __attribute__((packed)) {
    uint32_t device_time_ms;    /* radarSS local time from powerup */
    /* TI mmWaveLink rlRfTempData_t temperature fields: signed, 1 LSB = 1 deg C. */
    int16_t  tmpRx0Sens;        /* RX0 temperature sensor reading */
    int16_t  tmpRx1Sens;        /* RX1 temperature sensor reading */
    int16_t  tmpRx2Sens;        /* RX2 temperature sensor reading */
    int16_t  tmpRx3Sens;        /* RX3 temperature sensor reading */
    int16_t  tmpTx0Sens;        /* TX0 temperature sensor reading */
    int16_t  tmpTx1Sens;        /* TX1 temperature sensor reading */
    int16_t  tmpTx2Sens;        /* TX2 temperature sensor reading */
    int16_t  tmpPmSens;         /* PM temperature sensor reading */
    int16_t  tmpDig0Sens;       /* Digital temperature sensor reading */
    int16_t  tmpDig1Sens;       /* Second digital temperature sensor reading */
} l3_temperature_report_t;      /* sizeof == 24 */

typedef struct __attribute__((packed)) {
    uint16_t firstBin;          /* global bin of the map's first entry */
    uint16_t count;             /* entries that follow, at most L3_BAND_NOISE_BINS */
    uint32_t updates;           /* idle frames the map has been fed */
    uint8_t  rangeWindow;       /* L3_RANGE_WINDOW_* the range FFT used */
    uint8_t  _reserved[3];      /* 0 */
} l3_clutter_report_t;          /* sizeof == 12 */

#endif /* L3_DUMP_FORMAT_H */
