# Texture streaming freezes

On Leviathan, a large Workshop map, the game froze for 0.2 to 1 second at a time, more than once a second while the view changed. Sampling all threads during the freezes showed one job thread in the game's own insertion sort while the main thread waited for it.

The texture streamer keeps its image parts, about 25,000 on this map, in a list sorted by importance. If the list has as many entries as last time, the game assumes that it is almost sorted and repairs it with an insertion sort. That sort also moves an entry past all entries of equal importance, which reverses them on every call. So the list never is almost sorted, and the time grows with the square of its length.

`runtime/stream_sort.cpp` replaces this one function. It returns the same order, including the reversal, but works it out in advance, so it can use a fast sort. In a test build that ran both on copies of every list of a Leviathan session, all 240 results were identical. The game's sort took 37.7 seconds in total and up to 1,021 ms per list. The replacement took 0.19 seconds in total and up to 3.8 ms.

41 seconds of play on Leviathan with the same scripted input and warm caches, one hidden session each on an Apple M5:

| | Before | Now |
| --- | ---: | ---: |
| Average FPS | 31 | 115 |
| Longest frame | 885 ms | 82 ms |
| Frames of 100 ms or longer | 77 | 0 |
| Time spent in those frames | 30.2 s | 0 s |
| Median frame | 8.7 ms | 8.5 ms |

Both builds also prepared shaders in the background, which is a separate change. Three later plays had longest frames of 90, 91 and 158 ms. Shadows of Evil and Der Eisendrache never had these freezes, so they gain nothing here.

`tests/stream_sort.cpp` checks the order against a transcription of the game's algorithm, with many equal entries, and measures both. Its first line shows how to build it.

The function is compiled into engine shard 75. `install.sh` rebuilds that shard when you update, and `tools/build_m3.sh` stops with a message if it is older.
