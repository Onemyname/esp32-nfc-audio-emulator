// The SD card of the firmware is a folder of the host.  File and FS front ends
// are the real ones of the Arduino core; this is the back end under them.
#include <algorithm>
#include <filesystem>
#include <string>
#include <vector>

#include "FS.h"
#include "FSImpl.h"
#include "SD.h"
#include "emu.h"

namespace {
namespace stdfs = std::filesystem;

stdfs::path host_path(const std::string &root, const char *path) {
    std::string full = root + (path ? path : "");
    return stdfs::path(std::u8string(full.begin(), full.end()));
}
std::string utf8(const stdfs::path &p) {
    auto s = p.generic_u8string();
    return std::string(s.begin(), s.end());
}
FILE *open_file(const stdfs::path &p, const char *mode) {
    std::string m(mode);
    if (m.find('b') == std::string::npos) m += 'b';
#ifdef _WIN32
    return _wfopen(p.wstring().c_str(), std::wstring(m.begin(), m.end()).c_str());
#else
    return fopen(p.c_str(), m.c_str());
#endif
}

class HostFile : public fs::FileImpl {
  public:
    HostFile(std::string root, std::string path, const char *mode) : _root(std::move(root)), _path(std::move(path)) {
        stdfs::path p = host_path(_root, _path.c_str());
        std::error_code ec;
        if (stdfs::is_directory(p, ec)) {
            _dir = true;
            for (auto &entry : stdfs::directory_iterator(p, ec)) _entries.push_back(utf8(entry.path().filename()));
            std::sort(_entries.begin(), _entries.end());   // a card lists in directory order; here it is by name
        } else {
            _f = open_file(p, mode);
        }
    }
    ~HostFile() override { close(); }
    size_t write(const uint8_t *buf, size_t size) override { return _f ? fwrite(buf, 1, size, _f) : 0; }
    size_t read(uint8_t *buf, size_t size) override { return _f ? fread(buf, 1, size, _f) : 0; }
    void flush() override { if (_f) fflush(_f); }
    bool seek(uint32_t pos, fs::SeekMode mode) override { return _f && fseek(_f, (long)pos, mode == fs::SeekSet ? SEEK_SET : mode == fs::SeekCur ? SEEK_CUR : SEEK_END) == 0; }
    size_t position() const override { return _f ? (size_t)ftell(_f) : 0; }
    size_t size() const override {
        if (!_f) return 0;
        fflush(_f);
        std::error_code ec;
        auto n = stdfs::file_size(host_path(_root, _path.c_str()), ec);
        return ec ? 0 : (size_t)n;
    }
    bool setBufferSize(size_t) override { return true; }
    void close() override { if (_f) fclose(_f); _f = nullptr; _dir = false; }
    time_t getLastWrite() override { return 0; }
    const char *path() const override { return _path.c_str(); }
    const char *name() const override { auto i = _path.rfind('/'); return _path.c_str() + (i == std::string::npos ? 0 : i + 1); }
    boolean isDirectory(void) override { return _dir; }
    fs::FileImplPtr openNextFile(const char *mode) override {
        if (!_dir || _next >= _entries.size()) return fs::FileImplPtr();
        return std::make_shared<HostFile>(_root, child(_entries[_next++]), mode);
    }
    boolean seekDir(long position) override { if (!_dir) return false; _next = (size_t)position; return true; }
    String getNextFileName(void) override { return getNextFileName(nullptr); }
    String getNextFileName(bool *isDir) override {
        if (!_dir || _next >= _entries.size()) return String();
        std::string c = child(_entries[_next++]);
        std::error_code ec;
        if (isDir) *isDir = stdfs::is_directory(host_path(_root, c.c_str()), ec);
        return String(c.c_str());
    }
    void rewindDirectory(void) override { _next = 0; }
    operator bool() override { return _dir || _f; }

  private:
    std::string child(const std::string &name) const { return (_path == "/" ? std::string() : _path) + "/" + name; }
    std::string _root, _path;
    FILE *_f = nullptr;
    bool _dir = false;
    std::vector<std::string> _entries;
    size_t _next = 0;
};

class HostFs : public fs::FSImpl {
  public:
    fs::FileImplPtr open(const char *path, const char *mode, const bool create) override {
        if (!_mountpoint || !path || path[0] != '/') return fs::FileImplPtr();
        std::error_code ec;
        stdfs::path p = host_path(_mountpoint, path);
        bool reading = mode && mode[0] == 'r' && !strchr(mode, '+');
        if (!stdfs::exists(p, ec)) {
            if (reading) return fs::FileImplPtr();
            if (create) stdfs::create_directories(p.parent_path(), ec);
        }
        auto file = std::make_shared<HostFile>(_mountpoint, path, mode);
        return *file ? file : fs::FileImplPtr();
    }
    bool exists(const char *path) override { std::error_code ec; return _mountpoint && stdfs::exists(host_path(_mountpoint, path), ec); }
    bool rename(const char *from, const char *to) override { std::error_code ec; stdfs::rename(host_path(_mountpoint, from), host_path(_mountpoint, to), ec); return !ec; }
    bool remove(const char *path) override { std::error_code ec; return stdfs::remove(host_path(_mountpoint, path), ec); }
    bool mkdir(const char *path) override { std::error_code ec; return stdfs::create_directory(host_path(_mountpoint, path), ec); }
    bool rmdir(const char *path) override { std::error_code ec; return stdfs::remove(host_path(_mountpoint, path), ec); }
};

bool g_mounted = false;
}  // namespace

fs::SDFS SD(fs::FSImplPtr(new HostFs()));
fs::SDFS SD_MMC(fs::FSImplPtr(new HostFs()));
fs::SDFS FFat(fs::FSImplPtr(new HostFs()));

bool fs::SDFS::begin(uint8_t, SPIClass &, uint32_t, const char *, uint8_t, bool) {
    if (this != &SD || !emu_sd_root()[0]) return false;
    _impl->mountpoint(emu_sd_root());
    g_mounted = true;
    return true;
}
void fs::SDFS::end() { g_mounted = false; }
sdcard_type_t fs::SDFS::cardType() { return g_mounted ? CARD_SDHC : CARD_NONE; }
