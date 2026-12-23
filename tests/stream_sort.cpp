// clang++ -std=c++20 -O2 -Iruntime tests/stream_sort.cpp -o build/stream_sort && build/stream_sort
// Checks runtime/stream_sort.cpp against the game's algorithm, transcribed from g_1015273cb and g_101527878.
#define STREAM_SORT_TEST
#include "../runtime/stream_sort.cpp"
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <random>
#include <vector>

static std::vector<uint8_t> g_images;
static std::vector<float> g_importance;

static uint32_t level(uint32_t id) {
    uint32_t v;
    memcpy(&v, &g_images[(id >> 2) * 0x108 + (id & 3) * 40 + 0x20], 4);
    return v & 0x3f;
}
static int64_t key(uint32_t id) {
    int64_t v;
    memcpy(&v, &g_images[(id >> 2) * 0x108 + (id & 3) * 40 + 0x10], 8);
    return v;
}
static bool game_less(uint32_t a, uint32_t b) {
    const bool low_a = 0.75f >= g_importance[a], low_b = 0.75f >= g_importance[b]; // false for NaN, like setae
    if (low_a != low_b) return low_b;
    const bool first_a = (a & 3) == 0, first_b = (b & 3) == 0;
    if (first_a != first_b) return first_b;
    if (level(a) != level(b)) return level(b) < level(a);
    return key(a) > key(b);
}
static void game_sort(uint32_t *first, uint32_t *last) {
    for (uint32_t *i = first + 1; i < last; i++) {
        if (!game_less(*i, i[-1])) continue;
        const uint32_t id = *i;
        uint32_t *to = i;
        do *to = to[-1]; while (--to > first && !game_less(to[-1], id)); // also passes entries that rank equal
        *to = id;
    }
}

int main() {
    constexpr uint32_t kIds = 4 * 12000;
    std::mt19937 rng(1);
    g_images.resize(kIds / 4 * 0x108);
    g_importance.resize(kIds);
    // Few distinct values, so that many parts rank equal.
    auto randomize = [&](uint32_t id) {
        const float values[] = {0, 0.5f, 0.75f, std::nextafter(0.75f, 1.0f), 2, NAN, INFINITY, -1};
        g_importance[id] = values[rng() % 8];
        const uint32_t lvl = (rng() % 3) | (rng() % 2) << 6; // bits above the mask must not matter
        const int64_t k = (int64_t)(rng() % 5) - 2;
        memcpy(&g_images[(id >> 2) * 0x108 + (id & 3) * 40 + 0x20], &lvl, 4);
        memcpy(&g_images[(id >> 2) * 0x108 + (id & 3) * 40 + 0x10], &k, 8);
    };
    int checks = 0;
    for (size_t count : {1, 2, 3, 7, 64, 500, 6000}) {
        for (int round = 0; round < 40; round++) {
            for (uint32_t id = 0; id < kIds; id++) randomize(id);
            std::vector<uint32_t> ids(kIds);
            for (uint32_t id = 0; id < kIds; id++) ids[id] = id;
            std::shuffle(ids.begin(), ids.end(), rng);
            ids.resize(count);
            for (size_t change : {count, count / 100, (size_t)0}) { // a new order, a similar one, the same one
                for (size_t i = 0; i < change; i++) randomize(ids[rng() % count]);
                std::vector<uint32_t> want = ids;
                game_sort(want.data(), want.data() + count);
                if (!stream_sort(ids.data(), count, g_images.data(), g_importance.data()) || ids != want) {
                    printf("FAILED: %zu parts, round %d, %zu changes\n", count, round, change);
                    return 1;
                }
                checks++;
            }
        }
    }
    printf("stream sort: %d lists in the same order as the game's\n", checks);

    std::vector<uint32_t> ids(kIds);
    for (uint32_t id = 0; id < kIds; id++) ids[id] = id;
    std::shuffle(ids.begin(), ids.end(), rng);
    auto ms = [&](auto sort, std::vector<uint32_t> list) {
        const auto t0 = std::chrono::steady_clock::now();
        sort(list);
        return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    };
    auto game = [](std::vector<uint32_t> &l) { game_sort(l.data(), l.data() + l.size()); };
    auto ours = [](std::vector<uint32_t> &l) { stream_sort(l.data(), l.size(), g_images.data(), g_importance.data()); };
    const double game_new = ms(game, ids), ours_new = ms(ours, ids);
    ours(ids);
    printf("%u parts in a new order: game %.1f ms, native %.2f ms; already sorted: game %.2f ms, native %.2f ms\n",
           kIds, game_new, ours_new, ms(game, ids), ms(ours, ids));
}
