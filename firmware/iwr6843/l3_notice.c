/*
 * l3_notice.c - the CLI notice queue; see l3_notice.h.
 */
#include "l3_notice.h"

#include <string.h>

static void l3_notice_copy(char *dst, uint32_t cap, const char *src)
{
    if (cap == 0U) {
        return;
    }
    strncpy(dst, (src != NULL) ? src : "", cap - 1U);
    dst[cap - 1U] = '\0';
}

void l3_notice_init(l3_notice_queue_t *queue)
{
    memset(queue, 0, sizeof(*queue));
}

int32_t l3_notice_push(l3_notice_queue_t *queue, const char *text, uint8_t urgent)
{
    uint32_t slot;

    if (!urgent) {
        if (queue->count == L3_NOTICE_LINES) {
            queue->dropped++;
            return 0;
        }
        slot = (queue->head + queue->count) % L3_NOTICE_LINES;
        l3_notice_copy(queue->line[slot], L3_NOTICE_LINE_BYTES, text);
        queue->count++;
        return 1;
    }
    if (queue->count == L3_NOTICE_LINES) {
        queue->count--; /* the newest line makes room */
        queue->dropped++;
    }
    queue->head = (queue->head + L3_NOTICE_LINES - 1U) % L3_NOTICE_LINES;
    l3_notice_copy(queue->line[queue->head], L3_NOTICE_LINE_BYTES, text);
    queue->count++;
    queue->urgent++;
    return 1;
}

int32_t l3_notice_pop(l3_notice_queue_t *queue, char *out, uint32_t cap)
{
    if (queue->count == 0U) {
        return 0;
    }
    l3_notice_copy(out, cap, queue->line[queue->head]);
    queue->head = (queue->head + 1U) % L3_NOTICE_LINES;
    queue->count--;
    return 1;
}
