// Native replacement for the insertion sort in BO3's texture streamer (g_1015273cb, emitted as
// orig_g_1015273cb by bo3_lift --wrap-va).
//
// The streamer keeps two lists of image parts sorted by importance. When a list has as many entries as last
// time, the game assumes that it is almost sorted and repairs it with an insertion sort. But that sort moves an
// entry past all entries that rank equal, so it reverses them each time and the list never is almost sorted.
// On a large Workshop map this took 0.2 to 1 s per call while the main thread waited.
//
// The result is the game's, including the order of entries that rank equal (see stream_sort). Measurements are in
// docs/texture-streaming.md.

#include "shim_helpers.h"
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <memory>

namespace {
// An image has four parts (id & 3) of 40 bytes in a table entry of 0x108 bytes.
constexpr size_t kImageStride = 0x108, kPartStride = 40, kPartKey = 0x10, kPartLevel = 0x20;
constexpr uint64_t kImages = 0x117aa60e0, kImportance = 0x119d3d1c0 + 0x2c000;

struct Part {
    int64_t  key;   // descending
    uint32_t group; // ascending
    int32_t  tie;   // ascending
    uint32_t id;
    bool before(const Part &o) const { return group != o.group ? group < o.group : key > o.key; }
    bool operator<(const Part &o) const { return before(o) || (!o.before(*this) && tie < o.tie); }
};

// The game's comparison (g_101527878) looks these values up again each time. It puts important parts first,
// then parts 1 to 3 of an image, then higher levels, then higher keys.
Part load_part(uint32_t id, const uint8_t *images, const float *importance) {
    const uint8_t *part = images + (id >> 2) * kImageStride + (id & 3) * kPartStride;
    const uint32_t level = __atomic_load_n((const uint32_t *)(part + kPartLevel), __ATOMIC_RELAXED) & 63;
    float value;
    __atomic_load(importance + id, &value, __ATOMIC_RELAXED);
    return {__atomic_load_n((const int64_t *)(part + kPartKey), __ATOMIC_RELAXED),
            (uint32_t)(value <= 0.75f) << 7 | (uint32_t)((id & 3) == 0) << 6 | (63 - level), 0, id};
}

bool stream_sort(uint32_t *ids, size_t count, const uint8_t *images, const float *importance) {
    std::unique_ptr<Part[], decltype(&free)> parts((Part *)malloc(count * sizeof(Part)), free);
    if (!parts) return false;
    // The game appends an entry that doesn't rank before the last one so far. It inserts any other entry in front
    // of those that rank equal. Of these, the inserted ones therefore end up first, the newest leading, and then
    // the appended ones in their old order.
    for (size_t i = 0, last = 0; i < count; i++) {
        parts[i] = load_part(ids[i], images, importance);
        const bool inserted = parts[i].before(parts[last]);
        parts[i].tie = inserted ? -(int32_t)i : (int32_t)i;
        if (!inserted) last = i;
    }
    // Repair a list that is almost sorted, sort any other.
    size_t moves = 0;
    for (size_t i = 1; i < count; i++) {
        if (!(parts[i] < parts[i - 1])) continue;
        if (moves > count * 8) {
            std::sort(parts.get(), parts.get() + count);
            break;
        }
        const Part part = parts[i];
        size_t to = i;
        do parts[to] = parts[to - 1]; while (--to > 0 && part < parts[to - 1]);
        parts[to] = part;
        moves += i - to;
    }
    for (size_t i = 0; i < count; i++) ids[i] = parts[i].id;
    return true;
}
} // namespace

#ifndef STREAM_SORT_TEST
extern "C" GuestRet orig_g_1015273cb(SHIM_PARAMS);

// void sort(uint32_t *first, uint32_t *last)
extern "C" SHIM_DEF(g_1015273cb) {
    if (rsi > rdi && !stream_sort((uint32_t *)rdi, (rsi - rdi) / 4, (const uint8_t *)kImages, (const float *)kImportance)) {
        return orig_g_1015273cb(ctx, rsp, rdi, rsi, rdx, rcx, r8, r9, xmm0, xmm1, xmm2, xmm3, xmm4, xmm5, xmm6, xmm7);
    }
    return ret_void();
}
#endif
