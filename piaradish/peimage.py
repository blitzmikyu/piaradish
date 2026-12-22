"""PE image access for the pia-radish lifter and oracle.

Wraps pefile with the virtual-address conveniences both the lifter and the
emulator harness need: image-base-relative reads, CP932 string extraction,
import/export resolution and relocation data.  Pure Python stdlib + pefile;
no game data is bundled.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pefile


class PEImage:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.pe = pefile.PE(self.path)
        self.base = self.pe.OPTIONAL_HEADER.ImageBase
        self.img = self.pe.get_memory_mapped_image()
        text = self.pe.sections[0]
        self.t0 = self.base + text.VirtualAddress
        self.t1 = self.t0 + text.Misc_VirtualSize
        self.imp = {}
        self.impdll = {}
        for entry in self.pe.DIRECTORY_ENTRY_IMPORT:
            dll = entry.dll.decode('ascii', 'replace')
            for x in entry.imports:
                name = (x.name or b'ord%d' % x.ordinal).decode('ascii', 'replace')
                self.imp[x.address] = name
                self.impdll[x.address] = (dll, name)
        self.exp = {}
        self.byname = {}
        if hasattr(self.pe, 'DIRECTORY_ENTRY_EXPORT'):
            for x in self.pe.DIRECTORY_ENTRY_EXPORT.symbols:
                if x.name:
                    self.exp.setdefault(self.base + x.address, x.name.decode('ascii', 'replace'))
                    self.byname[x.name.decode('ascii', 'replace')] = self.base + x.address

    def u32(self, addr: int):
        off = addr - self.base
        if 0 <= off <= len(self.img) - 4:
            return struct.unpack_from('<I', self.img, off)[0]
        return None

    def read(self, addr: int, size: int) -> bytes | None:
        off = addr - self.base
        if 0 <= off <= len(self.img):
            return self.img[off:off + size]
        return None

    def cstr(self, addr: int) -> str | None:
        off = addr - self.base
        if addr < self.t1 or off >= len(self.img) or off < 0:
            return None
        end = self.img.find(b'\0', off)
        raw = self.img[off:end]
        try:
            return raw.decode('cp932')
        except UnicodeDecodeError:
            return raw.decode('cp932', 'backslashreplace')

    def cstr_bytes(self, addr: int) -> bytes | None:
        off = addr - self.base
        if off < 0 or off >= len(self.img):
            return None
        end = self.img.find(b'\0', off)
        return self.img[off:end]

    def in_image(self, addr: int) -> bool:
        return self.base <= addr < self.base + len(self.img)

    def in_text(self, addr: int) -> bool:
        return self.t0 <= addr < self.t1


def demangle_short(name: str) -> str:
    """Compress an MSVC decorated name to Class.method for traces and ops."""
    import re
    m = re.match(r'\?(\w+)@(\w+)@@', name)
    if m:
        return m.group(2) + '.' + m.group(1)
    m = re.match(r'\?\?([01])(\w+)@@', name)
    if m:
        return m.group(2) + ('.ctor' if m.group(1) == '0' else '.dtor')
    m = re.match(r'\?(\w+)@@', name)
    if m:
        return m.group(1)
    return name
