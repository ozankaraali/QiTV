"""Weaving a separate HLS audio rendition into the video variant's MPEG-TS (2.2).

About one public HLS channel in eight names its audio in a playlist of its own, its video
variant's TS carrying none. The time-shift helper used to fetch only the variant and leave such
a channel to direct play (no rewind). `HlsSource` now fetches both: it queues the audio
segments (`AudioWeaver.add`) and has each video segment take the audio due before its end
(`AudioWeaver.weave_due`), so the renditions are matched by time, not by media sequence number
(one packager numbers and cuts its audio segments unlike its video's). Each video segment comes
out as one TS: the video's packets as they came, the audio's PES on a PID of their own listed
in the video's PMT, each woven in once the video's clock (its PCR) is within `_LEAD_TICKS` of
the audio's PTS, so VLC always holds the sound before it is due. (`AudioWeaver.weave` weaves
one audio segment whole.) Both kinds of audio segment the
public channels use are read: MPEG-TS (its audio stream's packets, under its own stream type
and descriptors) and packed ADTS AAC (raw frames after an ID3 tag whose PRIV
com.apple.streaming.transportStreamTimestamp dates the first one; each frame becomes a PES).
The renditions share the video's timestamps (HLS requires it), so nothing is re-timed. fMP4
(CMAF) audio comes here remuxed to TS (`HlsSource`, `services.live.fmp4`). Anything
unreadable leaves the video segment as it came; a video whose PMT has no room for the audio
plays as it came until a break (`AudioWeaver.refused`: no audio is fetched meanwhile). A capture (``QITV_CAPTURE_DIR``) keeps the
audio segments in a pair of their own; `weave_capture` weaves them in again, so it replays
with sound.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging

from services.live.raw_audio import adts_header, packed_start
from services.live.ts import (
    PACKET,
    SYNC,
    _crc32,
    _pcr_base,
    _pes_times,
    _section_at,
    pts_delta,
)
from services.live.ts_mux import Counters, audio_pes, pes_packets

logger = logging.getLogger(__name__)

_LEAD_TICKS = 90000  # audio is woven in up to a second before the video's clock reaches it
_AUDIO_TYPES = (0x03, 0x04, 0x0F, 0x11, 0x81, 0x87)  # MPEG audio, AAC, LATM, AC-3, E-AC-3
_DVB_AUDIO = (0x6A, 0x7A, 0x7C)  # private PES (0x06) with an AC-3, E-AC-3 or AAC descriptor
_PTS_MODULO = 1 << 33
_TIMELINE_TICKS = 60 * 90000  # audio this far back from the queue's is a new timeline

Unit = tuple[int, list[bytes]]  # (PTS, the TS packets of one audio PES, on the audio's own PID)


class AudioWeaver:
    """Weaves an audio rendition into video segments (see the module)."""

    def __init__(self) -> None:
        self._pid: int | None = None  # the audio's PID in the woven TS, kept once chosen
        self._type = 0  # its stream type ...
        self._info = b""  # ... and ES descriptors in the PMT
        self._stream: tuple[int, bytes, int] | None = None  # (type, descriptors, PID) as read
        self._counters = Counters()  # the packets built from packed audio (on PID 0)
        self._woven_cc = 0  # the next counter on the audio's PID in the woven TS
        self._next_pts: int | None = None  # packed audio: where its last segment ended
        self._queue: list[Unit] = []  # audio added and not woven yet, in PTS order
        self._tables: tuple[int, set[int]] | None = None  # the last video's (PMT PID, PIDs)
        self._last: int | None = None  # the PTS of the last unit queued
        self._pmt_cache: tuple[bytes, bytes | None] | None = None
        self.woven = 0  # segments woven so far
        # The video's PMT has no room for the audio: segments pass as they came, and the
        # source fetches no audio for them, until a break (`reset`) brings tables anew.
        self.refused = False

    def weave(self, video: bytes, audio: bytes) -> bytes:
        """`video` with all of `audio`'s sound in it; `video` as it came when either is
        unreadable, or its PMT cannot take the audio (`refused`)."""
        tables = _program(video)
        if tables is None or self.refused:
            return video
        read = self._read(audio)
        if read is None or not read[0]:
            return video
        units, stream_type, info, own_pid = read
        return self._weave(video, tables, units, (stream_type, info, own_pid))

    def add(self, audio: bytes) -> bool:
        """Queue an audio segment's sound after what is queued; False when it is unreadable.
        A unit at or before the last one queued (where segments overlap) is left out, unless it
        is so far before it that it starts a new timeline."""
        read = self._read(audio)
        if read is None or not read[0]:
            return False
        units, stream_type, info, own_pid = read
        self._stream = self._stream or (stream_type, info, own_pid)
        for unit in units:
            if self._last is not None and -_TIMELINE_TICKS < pts_delta(self._last, unit[0]) <= 0:
                continue
            self._queue.append(unit)
            self._last = unit[0]
        return True

    def peek(self, audio: bytes) -> tuple[int, int] | None:
        """(first PTS, last PTS) of an audio segment, without queueing it; None when it is
        unreadable."""
        kept = dict(self._counters.values), self._next_pts
        try:
            read = self._read(audio)
        finally:
            self._counters.values, self._next_pts = kept
        if read is None or not read[0]:
            return None
        return read[0][0][0], read[0][-1][0]

    def reaches(self, end: int) -> bool:
        """Whether the audio queued reaches `end` (a video segment's), give or take a frame:
        its last frame ends no more than one frame before it (a frame across `end` is woven
        with the next video segment, a frame late at most)."""
        if not self._queue:
            return False
        last = self._queue[-1][0]
        step = max(0, pts_delta(self._queue[-2][0], last)) if len(self._queue) > 1 else 0
        return pts_delta(end, (last + 2 * step) % _PTS_MODULO) >= 0

    def covered(self, video: bytes, since: int = 0) -> tuple[int, int | None]:
        """How much of `video` the audio queued covers: the bytes before the first packet at
        or after `since` whose clock (its PCR; before one, the first picture's time) comes
        within `_LEAD_TICKS` of the queued audio's end (its sound may not be queued yet), and
        that clock plus `_LEAD_TICKS` (the audio due before it); (all of it, None) when no such
        packet comes."""
        end: int | None = None
        if self._queue:
            last = self._queue[-1][0]
            step = max(0, pts_delta(self._queue[-2][0], last)) if len(self._queue) > 1 else 0
            end = (last + step) % _PTS_MODULO
        clock: int | None = None
        due: int | None = None
        checked_at_since = False
        for at in range(0, len(video) - PACKET + 1, PACKET):
            if video[at] != SYNC:
                continue
            updated = False
            if video[at + 3] & 0x20 and video[at + 4] >= 7 and video[at + 5] & 0x10:
                clock = _pcr_base(video, at + 6)
                updated = True
            elif clock is None and video[at + 1] & 0x40:
                clock = _pes_times(video, at)[0]
                updated = clock is not None
            if at < since or clock is None:
                continue
            if updated or not checked_at_since:
                checked_at_since = True
                due = (clock + _LEAD_TICKS) % _PTS_MODULO
                if end is None or pts_delta(end, due) > 0:
                    return at, due
        return len(video), None

    def drop(self, before: int) -> None:
        """Leave out the queued audio due before `before` (a video segment's start: VLC would
        throw it away as late)."""
        queue = self._queue
        k = 0
        n = len(queue)
        while k < n and pts_delta(before, queue[k][0]) < 0:
            k += 1
        if k:
            del queue[:k]

    def reset(self) -> None:
        """Forget the queued audio (a break: the audio is found again by time, and the
        video's tables, which may take it now, are tried again)."""
        self._queue.clear()
        self._last = self._next_pts = None
        self._pmt_cache = None
        self.refused = False

    def weave_due(self, video: bytes, until: int) -> bytes:
        """`video` with the queued audio due before `until` (its end) in it; the rest stays
        queued. Its PMT lists the audio once there is any, even when none is due; `video` as
        it came once its PMT could not take the audio (`refused`)."""
        tables = _program(video) or self._tables  # a held tail has none of its own
        if tables is None or self._stream is None or self.refused:
            return video
        queue = self._queue
        k = 0
        n = len(queue)
        while k < n and pts_delta(queue[k][0], until) > 0:
            k += 1
        due = queue[:k]
        if k:
            del queue[:k]
        return self._weave(video, tables, due, self._stream)

    def _read(self, audio: bytes) -> tuple[list[Unit], int, bytes, int] | None:
        return _ts_audio(audio) if audio[:1] == bytes([SYNC]) else self._packed(audio)

    def _weave(
        self,
        video: bytes,
        tables: tuple[int, set[int]],
        units: list[Unit],
        stream: tuple[int, bytes, int],
    ) -> bytes:
        pmt_pid, used = tables
        self._tables = tables
        if self._pid is None:
            stream_type, info, own_pid = stream
            self._pid = own_pid if own_pid not in used else _free_pid(used)
            self._type, self._info = stream_type, info
            self._pmt_cache = None
        pid = self._pid
        whole = len(video) - len(video) % PACKET
        out: list[bytes] = []
        append = out.append
        extend = out.extend
        on_pid = self._on_pid
        clock: int | None = None
        k = 0
        n_units = len(units)
        run = 0
        for at in range(0, whole, PACKET):
            if video[at] != SYNC:
                continue
            b1 = video[at + 1]
            b3 = video[at + 3]
            updated = False
            if b3 & 0x20 and video[at + 4] >= 7 and video[at + 5] & 0x10:
                clock = _pcr_base(video, at + 6)
                updated = True
            elif clock is None and b1 & 0x40:
                clock = _pes_times(video, at)[0]  # no PCR yet: the first picture's time
                updated = clock is not None
            replaced: bytes | None = None
            if b1 & 0x40 and (((b1 & 0x1F) << 8) | video[at + 2]) == pmt_pid:
                pkt = video[at : at + PACKET]
                listed = self._listed(pkt)
                if listed is None:  # its PMT cannot take the audio: as it came
                    self.refused = True
                    self._queue.clear()
                    return video
                if listed is not pkt:
                    replaced = listed
            if updated and clock is not None and k < n_units:
                limit = (clock + _LEAD_TICKS) % _PTS_MODULO
                if pts_delta(limit, units[k][0]) <= 0:
                    if run < at:
                        append(video[run:at])
                    while k < n_units and pts_delta(limit, units[k][0]) <= 0:
                        extend(on_pid(p, pid) for p in units[k][1])
                        k += 1
                    run = at
            if replaced is not None:
                if run < at:
                    append(video[run:at])
                append(replaced)
                run = at + PACKET
        if run < whole:
            append(video[run:whole])
        for _, unit in units[k:]:
            extend(on_pid(p, pid) for p in unit)
        if whole < len(video):
            append(video[whole:])
        self.woven += 1
        return b"".join(out)

    def _on_pid(self, pkt: bytes, pid: int) -> bytes:
        """An audio packet on the woven TS's audio PID, its counter the next of that PID's:
        the weaver writes every packet there, and units it leaves out (overlaps, audio too
        late) or a rendition's counters restarting each segment leave no break."""
        counter = self._woven_cc
        if pkt[3] & 0x10:  # one with a payload counts
            self._woven_cc = (counter + 1) & 0x0F
        else:
            counter = (counter - 1) & 0x0F
        head = bytes([pkt[0], (pkt[1] & 0xE0) | pid >> 8, pid & 0xFF, (pkt[3] & 0xF0) | counter])
        return head + pkt[4:]

    def _listed(self, pkt: bytes) -> bytes | None:
        """A PMT packet that lists the audio (as it came when it already does); None when its
        section does not fit one packet with it."""
        cache = self._pmt_cache
        if cache is not None and cache[0] == pkt:
            return cache[1]
        section = _section_at(pkt, 0)
        if section is None or section[0] != 0x02 or _crc32(section):
            return pkt
        assert self._pid is not None
        end = len(section) - 4
        i = 12 + (((section[10] & 0x0F) << 8) | section[11])
        while i + 5 <= end:
            if ((section[i + 1] & 0x1F) << 8) | section[i + 2] == self._pid:
                self._pmt_cache = (pkt, pkt)
                return pkt
            i += 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        entry = bytes([self._type, 0xE0 | self._pid >> 8, self._pid & 0xFF])
        entry += bytes([0xF0 | len(self._info) >> 8, len(self._info) & 0xFF]) + self._info
        body = bytearray(section[:end] + entry)
        length = len(body) - 3 + 4
        body[1] = (body[1] & 0xF0) | (length >> 8)
        body[2] = length & 0xFF
        body += _crc32(bytes(body)).to_bytes(4, "big")
        afc = (pkt[3] >> 4) & 3
        start = 5 + pkt[4] if afc & 2 else 4
        head = pkt[: start + 1 + pkt[start]]  # through the pointer field and what it skips
        if len(head) + len(body) > PACKET and afc & 2 and pkt[4] and not pkt[5]:
            # An adaptation field that only stuffs (one packager fills its PMT packet so): left
            # out, the section's room is the packet's.
            head = bytes([pkt[0], pkt[1], pkt[2], (pkt[3] & 0xCF) | 0x10]) + pkt[start:]
            head = head[: 5 + head[4]]
        if len(head) + len(body) > PACKET:
            logger.info("The HLS video's PMT cannot take its audio; it plays without.")
            return None
        result = head + bytes(body) + b"\xff" * (PACKET - len(head) - len(body))
        self._pmt_cache = (pkt, result)
        return result

    def _packed(self, data: bytes) -> tuple[list[Unit], int, bytes, int] | None:
        """Packed ADTS audio as PES units (one per frame), on a PID this weaver numbers."""
        pts, pos = packed_start(data)
        if pts is None:
            pts = self._next_pts
        if pts is None:
            return None  # undated, and nothing before it to follow on from
        units: list[Unit] = []
        elapsed = 0.0
        while (header := adts_header(data, pos)) is not None:
            length, samples, rate = header
            if pos + length > len(data):
                break  # cut short: what came before it is kept
            at = (pts + round(elapsed)) % _PTS_MODULO
            units.append((at, self._pes(data[pos : pos + length], at)))
            elapsed += samples * 90000 / rate
            pos += length
        self._next_pts = (pts + round(elapsed)) % _PTS_MODULO
        return units, 0x0F, b"", 0

    def _pes(self, frame: bytes, pts: int) -> list[bytes]:
        """One audio frame as a PES (stream 0xC0, its PTS) in TS packets on PID 0 (`_on_pid`
        moves them); the last packet stuffed by its adaptation field."""
        return pes_packets(self._counters, 0, audio_pes(0xC0, pts, frame, aligned=False))


def video_start(data: bytes) -> int | None:
    """The earliest PTS of a TS segment's video PES (its first picture's time); None without
    one."""
    times = _video_times(data)
    if not times:
        return None
    first = times[0]
    return (first + min(pts_delta(first, pts) for pts in times)) % _PTS_MODULO


def _video_times(data: bytes) -> list[int]:
    """The PTS of a TS segment's video PES, in order."""
    times = []
    for at in range(0, len(data) - PACKET + 1, PACKET):
        if data[at] != SYNC or not data[at + 1] & 0x40:
            continue
        start = at + (5 + data[at + 4] if data[at + 3] & 0x20 else 4)
        if start + 4 > at + PACKET or not 0xE0 <= data[start + 3] <= 0xEF:
            continue
        pts = _pes_times(data, at)[0]
        if pts is not None:
            times.append(pts)
    return times


def _video_end(data: bytes) -> int | None:
    """Where a TS segment's pictures end: its latest PTS and one picture more (the shortest
    step between them); None without pictures."""
    times = _video_times(data)
    if not times:
        return None
    first = times[0]
    offsets = sorted({pts_delta(first, pts) for pts in times})
    steps = [b - a for a, b in zip(offsets, offsets[1:])]
    return (first + offsets[-1] + (min(steps) if steps else 0)) % _PTS_MODULO


def weave_capture(video: Iterable[tuple[int, bytes]], audio: Mapping[int, bytes]) -> list[bytes]:
    """A capture's video segments, (sequence, bytes), woven again with its audio segments (by
    their own sequence numbers) as `HlsSource` weaves them: matched by time, each video segment
    taking the audio due before the next one's first picture (the last one, before its own
    pictures' end) and none from over a second before its own first picture
    (`services.live.capture` saves the audio in a pair of its own)."""
    weaver = AudioWeaver()
    for sequence in sorted(audio):
        if audio[sequence]:
            weaver.add(audio[sequence])
    segments = [data for _sequence, data in video]
    starts = [video_start(data) for data in segments]
    woven = []
    for k, data in enumerate(segments):
        start = starts[k]
        until = next((later for later in starts[k + 1 :] if later is not None), None)
        until = _video_end(data) if until is None else until
        if start is None or until is None:
            woven.append(data)
            continue
        weaver.drop((start - _LEAD_TICKS) % _PTS_MODULO)
        woven.append(weaver.weave_due(data, until))
    return woven


def _program_section(data: bytes) -> tuple[int, set[int], bytes] | None:
    """The first program's (PMT PID, used PIDs, PMT section) in `data`; None without them."""
    pmt_pid: int | None = None
    for at in range(0, len(data) - PACKET + 1, PACKET):
        if data[at] != SYNC or not data[at + 1] & 0x40:
            continue
        pid = ((data[at + 1] & 0x1F) << 8) | data[at + 2]
        if pid != 0 and pid != pmt_pid:
            continue
        section = _section_at(data, at)
        if section is None or _crc32(section):
            continue
        if pid == 0 and section[0] == 0x00:
            for i in range(8, len(section) - 4 - 3, 4):
                if (section[i] << 8) | section[i + 1]:
                    pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                    break
        elif pid == pmt_pid and section[0] == 0x02:
            used = {0, pmt_pid, ((section[8] & 0x1F) << 8) | section[9]}
            end = len(section) - 4
            i = 12 + (((section[10] & 0x0F) << 8) | section[11])
            while i + 5 <= end:
                used.add(((section[i + 1] & 0x1F) << 8) | section[i + 2])
                i += 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
            return pmt_pid, used, section
    return None


def _program(data: bytes) -> tuple[int, set[int]] | None:
    """The first program's PMT PID and every PID it uses (PAT, PMT, PCR, streams), from the
    first PAT and PMT in `data`; None without them (single-packet sections)."""
    found = _program_section(data)
    return None if found is None else (found[0], found[1])


def _ts_audio(data: bytes) -> tuple[list[Unit], int, bytes, int] | None:
    """An audio TS segment's first audio stream: its PES as units, stream type, descriptors
    and PID; None without one."""
    found = _program_section(data)
    if found is None:
        return None
    stream = _first_audio(found[2])
    if stream is None:
        return None
    pid, stream_type, info = stream
    units: list[Unit] = []
    for at in range(0, len(data) - PACKET + 1, PACKET):
        if (
            data[at] != SYNC
            or (((data[at + 1] & 0x1F) << 8) | data[at + 2]) != pid
            or not data[at + 3] & 0x10
        ):
            continue
        pkt = data[at : at + PACKET]
        if data[at + 1] & 0x40:
            pts = _pes_times(data, at)[0]
            if pts is None:
                pts = units[-1][0] if units else None
            if pts is not None:
                units.append((pts, [pkt]))
        elif units:
            units[-1][1].append(pkt)
    return units, stream_type, info, pid


def _first_audio(section: bytes) -> tuple[int, int, bytes] | None:
    """(PID, stream type, descriptors) of a PMT section's first audio stream."""
    end = len(section) - 4
    i = 12 + (((section[10] & 0x0F) << 8) | section[11])
    while i + 5 <= end:
        stream_type = section[i]
        pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
        info_end = i + 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        info = section[i + 5 : min(info_end, end)]
        dvb, j = False, 0
        while stream_type == 0x06 and j + 2 <= len(info):
            dvb = dvb or info[j] in _DVB_AUDIO
            j += 2 + info[j + 1]
        if stream_type in _AUDIO_TYPES or dvb:
            return pid, stream_type, bytes(info)
        i = info_end
    return None


def _free_pid(used: set[int]) -> int:
    """The first PID from 0x101 the video's program does not use."""
    pid = 0x101
    while pid in used:
        pid += 1
    return pid
