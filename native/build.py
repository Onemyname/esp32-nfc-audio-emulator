"""Builds an Arduino sketch and its libraries for the host as a shared library.

    python native/build.py --sketch path/to/sketch.ino --libdeps path/to/libdeps/env \
        --arduino-core path/to/framework-arduinoespressif32 [--out build/native]

Nothing of the sketch, the libraries or the Arduino core is stored in this
repository: the paths are parameters.  A few core files (String, Print, Stream,
FS) are copied into the build folder so that they are compiled against the
stub headers in ``native/hoststubs`` instead of the real core.

The compiler is ``python -m ziglang c++`` (``pip install ziglang``) unless
``--cxx`` names another one, for example ``g++``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Sequence

HERE = Path(__file__).resolve().parent
STUBS = HERE / "hoststubs"

CORE_FILES = ["WString.h", "WString.cpp", "Print.h", "Print.cpp", "Printable.h", "Stream.h", "Stream.cpp",
              "pgmspace.h", "stdlib_noniso.h", "stdlib_noniso.c", "binary.h", "WCharacter.h", "Client.h",
              "esp_arduino_version.h", "libb64/cencode.h", "libb64/cencode.c", "libb64/cdecode.h", "libb64/cdecode.c"]
FS_FILES = ["FS.h", "FS.cpp", "FSImpl.h"]
LIBRARIES = {
    "Adafruit PN532": ["Adafruit_PN532.cpp"],
    "Adafruit BusIO": ["Adafruit_I2CDevice.cpp", "Adafruit_SPIDevice.cpp"],
    "ESP32-audioI2S/src": ["Audio.cpp", "*/*.cpp", "*/*/*.cpp"],
}
# Lines of ESP32-audioI2S 3.4.7 that GCC for the ESP32 accepts and Clang for the host
# rejects.  The library is not touched: the build compiles copies with these
# replacements and stops if a line is not found, so a silent mismatch is impossible.
SOURCE_FIXES = {
    "Audio.cpp": [
        # initialiser of a variable-length array
        ("    float band[m_fft_items.BANDS] = {0};", "    float band[m_fft_items.BANDS]; memset(band, 0, sizeof(band));"),
        ("    int   bins[m_fft_items.BANDS] = {0};", "    int   bins[m_fft_items.BANDS]; memset(bins, 0, sizeof(bins));"),
        # strstr/strchr of a const string return const char* in a conforming C++ library
        ("    char* pos = strstr(p, str);", "    const char* pos = strstr(p, str);"),
        ("    char* pos = strchr(p, ch);", "    const char* pos = strchr(p, ch);"),
    ],
    "neaacdec.cpp": [
        # declared as long, defined as int32_t: the same type on the ESP32 only
        ("int32_t NeaacDecoder::NeAACDecInit(", "long NeaacDecoder::NeAACDecInit("),
    ],
}


def find_compiler(explicit: Optional[str] = None) -> Optional[List[str]]:
    """Command prefix of a C++ compiler, or None when there is none."""
    if explicit:
        return explicit.split()
    if os.environ.get("EMU_CXX"):
        return os.environ["EMU_CXX"].split()
    if importlib.util.find_spec("ziglang"):
        return [sys.executable, "-m", "ziglang", "c++"]
    venv = HERE.parent / ".venv-zig"
    for candidate in (venv / "Scripts" / "python.exe", venv / "bin" / "python"):
        if candidate.exists():
            return [str(candidate), "-m", "ziglang", "c++"]
    for name in ("g++", "clang++"):
        if shutil.which(name):
            return [name]
    return None


def library_name() -> str:
    return "firmware.dll" if os.name == "nt" else "firmware.so"


def build(sketch: Path, libdeps: Path, core: Path, out: Path, cxx: Sequence[str], *, verbose: bool = False,
          extra_flags: Sequence[str] = ()) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    core_copy = out / "core"
    for name in CORE_FILES:
        _copy(core / "cores" / "esp32" / name, core_copy / name)
    for name in FS_FILES:
        _copy(core / "libraries" / "FS" / "src" / name, core_copy / name)

    wrapper = out / "sketch.cpp"
    wrapper.write_text('#include <Arduino.h>\n#include "%s"\n' % sketch.resolve().as_posix(), encoding="utf-8")

    sources = [wrapper, STUBS / "emu_runtime.cpp", STUBS / "emu_fs.cpp"]
    sources += [core_copy / n for n in CORE_FILES + FS_FILES if n.endswith((".cpp", ".c"))]
    includes = [STUBS, core_copy]
    for folder, patterns in LIBRARIES.items():
        root = libdeps / folder
        if not root.is_dir():
            raise SystemExit(f"library folder not found: {root}")
        includes.append(root)
        for pattern in patterns:
            sources += sorted(root.glob(pattern))

    flags = ["-O2", "-fPIC", "-fno-sanitize=undefined", "-w", "-Wno-error=non-pod-varargs", "-fexceptions", "-DARDUINO=10812", "-DESP32=1",
             "-DARDUINO_ARCH_ESP32=1", "-DCORE_DEBUG_LEVEL=0", *extra_flags]
    for path in includes:
        flags += ["-I", str(path)]
    objects, jobs = [], []
    for src in sources:
        own_flags = []
        if src.name in SOURCE_FIXES and libdeps in src.parents:
            own_flags = ["-I", str(src.parent)]
            src = _fixed_copy(src, out)
        key = hashlib.sha1(str(src).encode()).hexdigest()[:10]
        obj = out / "obj" / f"{src.stem}-{key}.o"
        objects.append(obj)
        # the libraries rely on GCC accepting unused template code that does not compile
        std = ["-std=gnu17"] if src.suffix == ".c" else ["-std=gnu++23", "-fdelayed-template-parsing"]
        lang = ["-x", "c"] if src.suffix == ".c" else ["-x", "c++"]
        command = [*cxx, *lang, *std, *flags, *own_flags, "-MMD", "-c", str(src), "-o", str(obj)]
        if _stale(obj, src, command):
            jobs.append((src, obj, command))
    (out / "obj").mkdir(exist_ok=True)

    def compile_one(job):
        src, obj, command = job
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode == 0:
            obj.with_suffix(".cmd").write_text(json.dumps(command), encoding="utf-8")
        return src, result

    failed = False
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        for src, result in pool.map(compile_one, jobs):
            if verbose or result.returncode:
                print(f"--- {src.name}: {'ok' if result.returncode == 0 else 'FAILED'}")
            if result.returncode:
                failed = True
                print(result.stderr[-6000:])
    if failed:
        raise SystemExit("compilation failed")

    library = out / library_name()
    link = [*cxx, "-shared", "-o", str(library), *map(str, objects)]
    result = subprocess.run(link, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        print(result.stderr[-6000:])
        raise SystemExit("link failed")
    return library


def _fixed_copy(src: Path, out: Path) -> Path:
    text = src.read_text(encoding="utf-8")
    for old, new in SOURCE_FIXES[src.name]:
        if text.count(old) != 1:
            raise SystemExit(f"{src.name}: expected one occurrence of {old.strip()!r}; another library version?")
        text = text.replace(old, new)
    dst = out / "patched" / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.read_text(encoding="utf-8") != text:
        dst.write_text(text, encoding="utf-8", newline="")
    return dst


def _copy(src: Path, dst: Path) -> None:
    if not src.exists():
        raise SystemExit(f"Arduino core file not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.read_bytes() != src.read_bytes():
        shutil.copyfile(src, dst)


def _stale(obj: Path, src: Path, command: Sequence[str]) -> bool:
    stamp = obj.with_suffix(".cmd")
    if not obj.exists() or not stamp.exists() or stamp.read_text(encoding="utf-8") != json.dumps(list(command)):
        return True
    built = obj.stat().st_mtime
    deps = [src]
    dep_file = obj.with_suffix(".d")
    if dep_file.exists():
        text = dep_file.read_text(encoding="utf-8", errors="replace").replace("\\\n", " ")
        deps += [Path(p.replace("\\ ", " ")) for p in text.split(":", 1)[-1].split() if p.strip()]
    return any(not d.exists() or d.stat().st_mtime > built for d in deps)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a sketch for the host")
    parser.add_argument("--sketch", required=True, type=Path)
    parser.add_argument("--libdeps", required=True, type=Path, help="folder with the libraries of the sketch")
    parser.add_argument("--arduino-core", required=True, type=Path, help="framework-arduinoespressif32 folder")
    parser.add_argument("--out", type=Path, default=HERE.parent / "build" / "native")
    parser.add_argument("--cxx", help="compiler command, default: python -m ziglang c++")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    cxx = find_compiler(args.cxx)
    if not cxx:
        raise SystemExit("no C++ compiler: pip install ziglang, or pass --cxx")
    print(build(args.sketch, args.libdeps, args.arduino_core, args.out, cxx, verbose=args.verbose))
    return 0


if __name__ == "__main__":
    sys.exit(main())
