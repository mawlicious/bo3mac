#pragma once
// Finds the player's Black Ops III folder. Shared by BO3 Mac.app and BO3 Mac Builder.app.
#include <pwd.h>
#include <stdlib.h>
#include <unistd.h>
#include <algorithm>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace bo3 {

namespace fs = std::filesystem;

inline constexpr const char *kGameFolder = "Call of Duty Black Ops III";
inline constexpr const char *kGameExe    = "CoDBlkOps3.app/Contents/MacOS/CoDBlkOps3_Exe";

inline std::string home_dir() {
    const char *h = getenv("HOME");
    if (h && h[0]) return std::string(h);
    struct passwd *pw = getpwuid(getuid());
    if (pw && pw->pw_dir && pw->pw_dir[0]) return std::string(pw->pw_dir);
    return std::string("/tmp");
}

inline bool file_exists(const std::string &p) {
    std::error_code ec;
    return !p.empty() && fs::is_regular_file(p, ec);
}

inline bool is_valid_bo3_dir(const std::string &dir) {
    return !dir.empty() && file_exists(dir + "/" + kGameExe);
}

// The "path" entries of Steam's libraryfolders.vdf.
inline std::vector<std::string> parse_steam_libraries(const std::string &vdf_path) {
    std::vector<std::string> libs;
    std::ifstream in(vdf_path);
    for (std::string line; std::getline(in, line);) {
        size_t key = line.find("\"path\"");
        if (key == std::string::npos) continue;
        size_t q1 = line.find('"', key + 6);
        if (q1 == std::string::npos) continue;
        std::string path;
        for (size_t i = q1 + 1; i < line.size() && line[i] != '"'; i++) {
            if (line[i] == '\\' && i + 1 < line.size()) i++;
            path.push_back(line[i]);
        }
        if (!path.empty()) libs.push_back(path);
    }
    return libs;
}

// The game folder for whatever the player pointed at: the folder itself, the app or file inside
// it, or a Steam library above it. Empty when Black Ops III for macOS is not there.
inline std::string resolve_game_dir(const std::string &chosen) {
    if (chosen.empty()) return "";
    fs::path p = fs::path(chosen).lexically_normal();
    if (!p.has_filename()) p = p.parent_path();  // trailing slash
    for (fs::path up = p; ; up = up.parent_path()) {
        if (is_valid_bo3_dir(up.string())) return up.string();
        if (up == up.parent_path()) break;
    }
    for (const char *sub : { "", "common", "steamapps/common", "SteamLibrary/steamapps/common" }) {
        fs::path cand = p / sub / kGameFolder;
        if (is_valid_bo3_dir(cand.string())) return cand.string();
    }
    return "";
}

// A folder (or BlackOps3.exe) of the Windows version, which has none of the code this port needs.
inline bool is_windows_copy(const std::string &chosen) {
    fs::path p(chosen);
    return p.filename() == "BlackOps3.exe" || file_exists((p / "BlackOps3.exe").string());
}

inline std::string autodetect_game_dir(const std::string &saved_dir) {
    if (is_valid_bo3_dir(saved_dir)) return saved_dir;
    if (const char *env = getenv("BO3_GAME_DIR"); env && is_valid_bo3_dir(env)) return env;

    const std::string steam_root = home_dir() + "/Library/Application Support/Steam";
    std::vector<std::string> roots = { steam_root };
    auto vdf_libs = parse_steam_libraries(steam_root + "/steamapps/libraryfolders.vdf");
    roots.insert(roots.end(), vdf_libs.begin(), vdf_libs.end());

    // Steam libraries on external drives, in a stable order
    std::vector<std::string> volumes;
    std::error_code ec;
    for (fs::directory_iterator it("/Volumes", ec), end; !ec && it != end; it.increment(ec)) {
        volumes.push_back(it->path().string());
    }
    std::sort(volumes.begin(), volumes.end());
    for (const auto &v : volumes) {
        for (const char *sub : { "/SteamLibrary", "/Steam", "/Games/SteamLibrary" }) roots.push_back(v + sub);
    }

    for (const auto &r : roots) {
        std::string cand = r + "/steamapps/common/" + kGameFolder;
        if (is_valid_bo3_dir(cand)) return cand;
    }
    return "";
}

}  // namespace bo3
