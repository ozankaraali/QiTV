"""Writing MPEG-TS: program tables and PES in packets, for the remuxers that make TS of what
is not TS: fragmented MP4 (`services.live.fmp4`), packed HLS audio (`services.live.hls_audio`)
and a radio station's raw sound (`services.live.raw_audio`).

Each PID's continuity counter runs on in a `Counters`; a section goes in one packet after its
pointer field, the rest filled with 0xFF; a PES is cut into packets whose first carries the PCR
and the random access indicator, when given, in its adaptation field, and whose last is
stuffed by its own. Pure logic.
"""

from __future__ import annotations

import struct

from services.live.ts import PACKET, SYNC, _crc32

PAYLOAD = PACKET - 4
PTS_MODULO = 1 << 33
PCR_LEAD = 63000  # the PCR runs 0.7 s before the timestamp it comes with (ffmpeg's mux delay)
_PACK_STAMP = struct.Struct(">BBBBB").pack
_STUFF = tuple(b"\xff" * n for n in range(PAYLOAD + 1))
_ZERO_FILL = tuple(bytes([n, 0]) + b"\xff" * (n - 1) if n > 0 else b"\x00" for n in range(PAYLOAD))
_HEADER_CACHE: dict[tuple[int, bool, int], tuple[bytes, ...]] = {}


def _headers_for(pid: int, start: bool, control: int) -> tuple[bytes, ...]:
    key = (pid, start, control)
    cached = _HEADER_CACHE.get(key)
    if cached is None:
        b1 = (0x40 if start else 0) | (pid >> 8)
        b2 = pid & 0xFF
        cached = tuple(bytes((SYNC, b1, b2, control | cc)) for cc in range(16))
        _HEADER_CACHE[key] = cached
    return cached


def section(table: int, number: int, version: int, body: bytes) -> bytes:
    """A PSI section (PAT or PMT) with its CRC."""
    length = 5 + len(body) + 4
    head = bytes([table, 0xB0 | length >> 8, length & 0xFF]) + number.to_bytes(2, "big")
    out = head + bytes([0xC1 | version << 1, 0, 0]) + body
    return out + _crc32(out).to_bytes(4, "big")


def stamp(prefix: int, value: int) -> bytes:
    """A PES timestamp field: `prefix` (2: PTS alone, 3: PTS before a DTS, 1: DTS)."""
    value %= PTS_MODULO
    return _PACK_STAMP(
        (prefix << 4) | ((value >> 29) & 0x0E) | 1,
        (value >> 22) & 0xFF,
        ((value >> 14) & 0xFE) | 1,
        (value >> 7) & 0xFF,
        ((value << 1) & 0xFE) | 1,
    )


class Counters:
    """Each PID's continuity counter, run on by every packet written with it."""

    def __init__(self) -> None:
        self.values: dict[int, int] = {}

    def head(self, pid: int, start: bool, control: int) -> bytes:
        """A packet's four header bytes on `pid` (`control`: its adaptation field control)."""
        counter = self.values.get(pid, 0)
        self.values[pid] = (counter + 1) & 0x0F
        return _headers_for(pid, start, control)[counter]


def psi_packet(counters: Counters, pid: int, data: bytes) -> bytes:
    """A section in one packet after its pointer field, the rest filled with 0xFF."""
    pad = PAYLOAD - 1 - len(data)
    if pad < 0:
        raise ValueError("PSI section exceeds one TS packet")
    return counters.head(pid, True, 0x10) + b"\x00" + data + _STUFF[pad]


def pes_packets(
    counters: Counters, pid: int, pes: bytes, pcr: int | None = None, key: bool = False
) -> list[bytes]:
    """A PES in TS packets on `pid`: the first with the PCR (its 90 kHz base) and the random
    access indicator in its adaptation field, the last stuffed by its own."""
    total = len(pes)
    if not total:
        return []
    packets: list[bytes] = []
    append = packets.append
    cc = counters.values.get(pid, 0)
    h_cont_plain = _headers_for(pid, False, 0x10)
    flags = b""
    if pcr is not None or key:
        flags = bytes([(0x40 if key else 0) | (0x10 if pcr is not None else 0)])
        if pcr is not None:
            flags += ((pcr % PTS_MODULO) << 15 | 0x7E00).to_bytes(6, "big")
    at = 0
    # First packet (start=True)
    if flags:
        room = PAYLOAD - 1 - len(flags)
        chunk = pes[:room]
        at = len(chunk)
        fill = PAYLOAD - 1 - at
        field = bytes([fill]) + flags + _STUFF[fill - len(flags)]
        append(_headers_for(pid, True, 0x30)[cc] + field + chunk)
        cc = (cc + 1) & 0x0F
    elif total < PAYLOAD:
        fill = PAYLOAD - 1 - total
        append(_headers_for(pid, True, 0x30)[cc] + _ZERO_FILL[fill] + pes)
        counters.values[pid] = (cc + 1) & 0x0F
        return packets
    else:
        append(_headers_for(pid, True, 0x10)[cc] + pes[:PAYLOAD])
        cc = (cc + 1) & 0x0F
        at = PAYLOAD
    # Middle full-payload packets
    full_end = total - PAYLOAD
    while at <= full_end:
        append(h_cont_plain[cc] + pes[at : at + PAYLOAD])
        cc = (cc + 1) & 0x0F
        at += PAYLOAD
    # Final partial packet, if any
    if at < total:
        rem = total - at
        fill = PAYLOAD - 1 - rem
        append(_headers_for(pid, False, 0x30)[cc] + _ZERO_FILL[fill] + pes[at:])
        cc = (cc + 1) & 0x0F
    counters.values[pid] = cc
    return packets


def audio_pes(stream_id: int, pts: int, payload: bytes, *, aligned: bool = True) -> bytes:
    """One audio PES: its header with the PTS alone (`aligned`: the data alignment indicator
    set, the payload starting with a frame), then `payload`."""
    header = (b"\x84" if aligned else b"\x80") + b"\x80\x05" + stamp(2, pts)
    length = len(header) + len(payload)
    size = length if length <= 0xFFFF else 0
    return b"\x00\x00\x01" + bytes([stream_id]) + size.to_bytes(2, "big") + header + payload
