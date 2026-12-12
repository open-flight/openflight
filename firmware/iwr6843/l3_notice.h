/*
 * l3_notice.h - the CLI notice queue (#386 step 9, firmware 1.0.6).
 *
 * The detect task runs above the CLI task and must not write the CLI UART
 * itself: a line it starts can be cut by a CLI reply. It queues lines here,
 * and the notice task writes them whole at the CLI task's priority.
 *
 * "Triggered" must reach the host before anything else the board says, so it
 * is pushed urgent: it goes to the front of the queue, ahead of debug lines
 * already waiting, and a full queue drops its newest ordinary line to make
 * room rather than dropping the notice. Ordinary lines keep their order.
 *
 * The caller serialises access (the firmware disables interrupts around
 * push and pop). Pure C: no TI headers, built on the host for tests.
 */
#ifndef L3_NOTICE_H
#define L3_NOTICE_H

#include <stdint.h>

#define L3_NOTICE_LINES      4U
#define L3_NOTICE_LINE_BYTES 160U

typedef struct {
    char     line[L3_NOTICE_LINES][L3_NOTICE_LINE_BYTES];
    uint32_t head;     /* the next line out */
    uint32_t count;    /* lines held */
    uint32_t dropped;  /* lines lost: an ordinary line on a full queue, or one an urgent line displaced */
    uint32_t urgent;   /* urgent lines queued */
} l3_notice_queue_t;

void l3_notice_init(l3_notice_queue_t *queue);

/* Queue text (cut to L3_NOTICE_LINE_BYTES - 1). Returns 1 when queued, 0 when
 * an ordinary line met a full queue (counted in dropped). An urgent line is
 * always queued: at the front, displacing the newest ordinary line if full. */
int32_t l3_notice_push(l3_notice_queue_t *queue, const char *text, uint8_t urgent);

/* Copy the next line into out (cap bytes, terminated) and remove it.
 * Returns 1 with a line, 0 when the queue is empty. */
int32_t l3_notice_pop(l3_notice_queue_t *queue, char *out, uint32_t cap);

#endif /* L3_NOTICE_H */
