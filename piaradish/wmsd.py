"""WMSD music format — pia2 BGM container.

Reversed 2026-12-23 from the SOUND.MRG corpus (100 files, all sharing one
structural grammar).  WMSD is a timestamped-MIDI event container the
ADVWin32 multimedia unit (MMEDIA.UNT — midiStreamOpen/midiStreamOut family)
feeds to the Windows MIDI stream API; it is NOT a sampled-audio format.
The format is not documented in GARbro or any other public source — this is
original reverse engineering.

Layout (all u32 little-endian)::

    0x00  'WMSD' magic
    0x04  u32 header_end      (0x1e0 in every corpus file)
    0x08  u32 events_offset   (0x1f4 in every corpus file)
    0x0c  u32 events_end      (near end of file; trailing 36-byte footer)
    0x10  u32 ppq-ish value   (8-11 across the corpus — probably division)
    0x14  u32 0x8001          (constant flag)
    0x18  u32 1               (constant)
    0x40..  setup region: byte-0 timestamps interleaved with the same
            12-byte record structure as the event stream — the GM/GS
            initialization sequence (controllers, program changes, the
            characteristic `ff 58` time-signature meta events)
    events_offset..events_end:
            the main event stream — fixed 12-byte records:
              +0  u32 delta-time (ticks since previous event)
              +4  u32 almost always zero (purpose unknown — nonzero only in
                  the final handful of trailing records, likely loop/end
                  markers)
              +8  u32 MIDI event packed LE: status byte at +8, data1 at +9,
                  data2 at +10, +11 zero

Event semantics are standard MIDI: 0x9n note-on with velocity at +10
(note-off is velocity-0 note-on, the running-idiom of this corpus — zero
0x8n status bytes appear), 0xbn controllers, 0xcN program change, 0xeN
pitch bend, 0xff meta events (0x58 time signature observed).

decode() parses the container to a timestamped event list; to_smf() emits a
standard type-0 MIDI file.  Validation: inventory-level structural checks
across the 100-file corpus — every file parses, records tile exactly
(remainder 0), status bytes are all valid MIDI.
"""
from __future__ import annotations

import struct


class WmsdError(Exception):
    pass


class WmsdEvent:
    def __init__(self, delta, status, data1, data2, extra):
        self.delta = delta
        self.status = status
        self.data1 = data1
        self.data2 = data2
        self.extra = extra  # the mysterious second u32, almost always 0


class WmsdFile:
    def __init__(self, data):
        if len(data) < 0x40 or data[:4] != b'WMSD':
            raise WmsdError('not WMSD')
        self.data = data
        self.header_end, self.events_offset, self.events_end = struct.unpack_from('<III', data, 4)
        self.division_hint = struct.unpack_from('<I', data, 0x10)[0]
        if not (0 < self.events_offset < self.events_end <= len(data)):
            raise WmsdError('bad event region offsets')

    def _records(self, start, end):
        out = []
        pos = start
        while pos + 12 <= end:
            delta, extra, evt = struct.unpack_from('<III', self.data, pos)
            out.append((delta, extra, evt))
            pos += 12
        return out

    def setup_events(self):
        """Records in the header region 0x40..events_offset (GM/GS init)."""
        return self._records(0x40, self.events_offset)

    def events(self):
        """Main stream as WmsdEvent list; trailing records whose event u32
        is zero (end-of-stream padding) are dropped.  The region floors to
        a 12-byte boundary — corpus files carry a 0/4/8-byte zero trailer
        before events_end."""
        end = self.events_end - (self.events_end - self.events_offset) % 12
        out = []
        for delta, extra, evt in self._records(self.events_offset, end):
            status = evt & 0xFF
            data1 = (evt >> 8) & 0xFF
            data2 = (evt >> 16) & 0xFF
            if status == 0 and delta == 0 and extra == 0:
                continue
            out.append(WmsdEvent(delta, status, data1, data2, extra))
        return out


def _varlen(v):
    out = bytearray()
    out.append(v & 0x7F)
    v >>= 7
    while v:
        out.insert(0, (v & 0x7F) | 0x80)
        v >>= 7
    return bytes(out)


def to_smf(wmsd, division=60):
    """Transcode to a standard MIDI type-0 file (bytes).

    The corpus delta-times are small integers (0/1/5/8/13...) consistent
    with a ~60 PPQ grid at the observed musical tempi; the exact division
    is not yet oracle-validated, so it is a parameter.  Tempo is left at
    the SMF default (120bpm) — the WMSD tempo representation (no 0xff51
    records appear in the event stream; tempo is probably implied by the
    engine) is one of the documented open questions.
    """
    events = wmsd.setup_events() + [(ev.delta, ev.extra, ev.status | (ev.data1 << 8) | (ev.data2 << 16))
                                    for ev in wmsd.events()]
    track = bytearray()
    for delta, extra, evt in events:
        status = evt & 0xFF
        if status == 0:
            continue  # padding/end records — dropped pending loop-marker analysis
        data1 = (evt >> 8) & 0xFF
        data2 = (evt >> 16) & 0xFF
        track += _varlen(delta)
        if status == 0xFF:
            meta = data1
            if meta == 0x58:
                # time signature 4/4 (corpus records carry zero payload)
                track += bytes((0xFF, 0x58, 4, 4, 2, 24, 8))
            elif meta == 0x2F:
                track += bytes((0xFF, 0x2F, 0))
            else:
                continue
        elif 0xC0 <= status <= 0xDF:
            track += bytes((status, data1))
        elif 0x80 <= status <= 0xEF:
            track += bytes((status, data1, data2))
        elif status == 0xF0 or status == 0xF7:
            continue  # sysex not yet observed in the corpus
        else:
            continue
    track += _varlen(0) + bytes((0xFF, 0x2F, 0))
    header = b'MThd' + struct.pack('>IHHH', 6, 0, 1, division)
    return header + b'MTrk' + struct.pack('>I', len(track)) + bytes(track)


def decode_file(data):
    return WmsdFile(data)
