#pragma once
#include "FS.h"
#include "SPI.h"
// The card is a folder of the host; file access goes through the real FS and VFS code of the core.
typedef enum { CARD_NONE, CARD_MMC, CARD_SD, CARD_SDHC, CARD_UNKNOWN } sdcard_type_t;
namespace fs {
class SDFS : public FS {
  public:
    SDFS(FSImplPtr impl) : FS(impl) {}
    bool begin(uint8_t ssPin = SS, SPIClass &spi = SPI, uint32_t frequency = 4000000, const char *mountpoint = "/sd", uint8_t max_files = 5, bool format_if_empty = false);
    void end();
    sdcard_type_t cardType();
    uint64_t cardSize() { return 16ULL << 30; }
    uint64_t totalBytes() { return 16ULL << 30; }
    uint64_t usedBytes() { return 0; }
};
}
extern fs::SDFS SD;
using namespace fs;
typedef fs::SDFS SDFileSystemClass;
