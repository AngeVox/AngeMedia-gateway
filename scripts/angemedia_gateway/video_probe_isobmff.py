"""ISO BMFF: prove all indexed video samples lie inside local mdat payloads."""
from bisect import bisect_right
from dataclasses import dataclass
from struct import iter_unpack, unpack_from
from typing import NamedTuple

from .video_probe_io import require


class Box(NamedTuple):
    start: int
    body: int
    end: int

    @property
    def length(self):
        return self.end - self.body


def boxes(p, start, end):
    while start < end:
        p.charge()
        size, kind = unpack_from(">I4s", p.read(start, 8, end))
        header = 8
        if size == 1:
            size, header = p.uint(start + 8, 8, end), 16
        elif size == 0:
            size = end - start
        require(header <= size <= end - start)
        yield kind, Box(start, start + header, start + size)
        start += size


def fields(p, parent, wanted):
    found = {}
    for kind, box in boxes(p, parent.body, parent.end):
        if kind in wanted:
            require(kind not in found)
            found[kind] = box
    return found


def need(mapping, key):
    require(key in mapping)
    return mapping[key]


def u32(p, box, offset):
    return p.uint(box.body + offset, 4, box.end)


class MediaRanges:
    def __init__(self, mdats):
        self.starts = [m.body for m in mdats]
        self.ends = [m.end for m in mdats]

    def contains(self, start, length):
        i = bisect_right(self.starts, start) - 1
        return i >= 0 and length > 0 and start + length <= self.ends[i]


@dataclass
class Track:
    video: bool
    descriptions: int
    local_descriptions: frozenset[int]


def entries(p, box, width):
    require(u32(p, box, 0) == 0)
    count = u32(p, box, 4)
    p.charge(count)
    require(box.length == 8 + count * width)
    return p.read(box.body + 8, count * width, box.end), count


def sample_sizes(p, tables):
    compact = b"stz2" in tables
    require(compact != (b"stsz" in tables))
    box = tables[b"stz2" if compact else b"stsz"]
    require(u32(p, box, 0) == 0)
    count = u32(p, box, 8)
    p.charge(count)
    value = u32(p, box, 4)
    if not compact and value:
        require(box.length == 12)
        return value, count, None
    bits = value if compact else 32
    require(bits in (4, 8, 16) if compact else bits == 32)
    length = (count * bits + 7) // 8
    require(box.length == 12 + length)
    data = p.read(box.body + 12, length, box.end)
    if bits == 4:
        sizes = (data[i//2] & 15 if i & 1 else data[i//2] >> 4 for i in range(count))
    elif bits == 8:
        sizes = iter(data)
    else:
        sizes = (n for n, in iter_unpack(">H" if bits == 16 else ">I", data))
    return 0, count, sizes


def sample_table(p, table, local_descriptions, ranges):
    t = fields(p, table, {b"stsz", b"stz2", b"stsc", b"stco", b"co64", b"stts"})
    step, count, sizes = sample_sizes(p, t)
    require((b"co64" in t) != (b"stco" in t))
    width = 8 if b"co64" in t else 4
    offs, chunks = entries(p, t[b"co64" if width == 8 else b"stco"], width)
    groups, mappings = entries(p, need(t, b"stsc"), 12)
    times, runs = entries(p, need(t, b"stts"), 8)
    require(sum(unpack_from(">I", times, i * 8)[0] for i in range(runs)) == count)
    if not count:
        require(chunks == mappings == 0)
        return False
    require(chunks > 0 and mappings > 0)
    used = 0
    for i in range(mappings):
        first, per, desc = unpack_from(">III", groups, i * 12)
        last = unpack_from(">I", groups, (i + 1) * 12)[0] if i + 1 < mappings else chunks + 1
        require((i != 0 or first == 1) and 1 <= first < last <= chunks + 1)
        require(per > 0 and desc in local_descriptions and used + (last-first)*per <= count)
        for chunk in range(first-1, last-1):
            p.charge()
            pos = unpack_from(">Q" if width == 8 else ">I", offs, chunk * width)[0]
            length = step * per
            if not step:
                for _ in range(per):
                    val = next(sizes)
                    require(val > 0)
                    length += val
            require(ranges.contains(pos, length))
        used += (last-first)*per
    require(used == count)
    return True


def descriptions(p, stbl, minf, video):
    sd = need(fields(p, stbl, {b"stsd"}), b"stsd")
    count = u32(p, sd, 4)
    require(count <= 4096 and u32(p, sd, 0) == 0)
    if not video:
        require(count == sum(1 for _ in boxes(p, sd.body + 8, sd.end)))
        return count, frozenset()
    # Sample-entry data_reference_index is 1-based. Do not mistake offsets
    # intended for another file for data that happens to exist in this one.
    dinf = need(minf, b"dinf")
    dref = need(fields(p, dinf, {b"dref"}), b"dref")
    require(u32(p, dref, 0) == 0)
    refs = []
    for kind, entry in boxes(p, dref.body + 8, dref.end):
        require(len(refs) < 4096)
        refs.append(kind in (b"url ", b"urn ", b"alis") and u32(p, entry, 0) == 1)
    require(len(refs) == u32(p, dref, 4))
    local = set()
    actual = 0
    for _, entry in boxes(p, sd.body + 8, sd.end):
        actual += 1
        require(actual <= count)
        ref = p.uint(entry.body + 6, 2, entry.end)
        # Generic ISO/QuickTime visual sample entry, independent of codec.
        if entry.length >= 78 and 1 <= ref <= len(refs) and refs[ref-1]:
            width, height = unpack_from(">HH", p.read(entry.body + 24, 4, entry.end))
            if width and height:
                local.add(actual)
    require(actual == count)
    return count, frozenset(local)


def parse_track(p, trak, ranges):
    f = fields(p, trak, {b"tkhd", b"mdia"})
    tkhd = need(f, b"tkhd")
    version = p.uint(tkhd.body, 1, tkhd.end)
    require(version in (0, 1))
    track_id = u32(p, tkhd, 20 if version else 12)
    require(track_id > 0)
    mdia = fields(p, need(f, b"mdia"), {b"hdlr", b"minf"})
    handler = need(mdia, b"hdlr")
    video = p.read(handler.body + 8, 4, handler.end) == b"vide"
    minf = fields(p, need(mdia, b"minf"), {b"stbl", b"dinf"})
    stbl = need(minf, b"stbl")
    ndesc, local = descriptions(p, stbl, minf, video)
    present = video and sample_table(p, stbl, local, ranges)
    return track_id, Track(video, ndesc, local), present


def fragment(p, moof, tracks, defaults, ranges):
    seen = False
    prior_end = moof.start
    for kind, traf in boxes(p, moof.body, moof.end):
        if kind != b"traf":
            continue
        tfhd = need(fields(p, traf, {b"tfhd"}), b"tfhd")
        flags, track_id = unpack_from(">II", p.read(tfhd.body, 8, tfhd.end))
        require(track_id in tracks and not flags & ~0x03003B)
        default_desc, default_size = defaults.get(track_id, (0, 0))
        at = tfhd.body + 8
        base = moof.start if flags & 0x020000 else prior_end
        if flags & 1:
            base = p.uint(at, 8, tfhd.end)
            at += 8
        if flags & 2:
            default_desc = p.uint(at, 4, tfhd.end)
            at += 4
        at += 4 * bool(flags & 8)
        if flags & 16:
            default_size = p.uint(at, 4, tfhd.end)
            at += 4
        require(at + 4 * bool(flags & 32) == tfhd.end)
        cursor = base
        for child, trun in boxes(p, traf.body, traf.end):
            if child != b"trun":
                continue
            version_flags, count = unpack_from(">II", p.read(trun.body, 8, trun.end))
            require(version_flags >> 24 in (0, 1))
            run_flags = version_flags & 0xffffff
            require(not run_flags & ~0xF05)
            require(not count or not flags & 0x010000)
            p.charge(count)
            at = trun.body + 8
            if run_flags & 1:
                cursor = base + int.from_bytes(p.read(at, 4, trun.end), "big", signed=True)
                at += 4
            at += 4 * bool(run_flags & 4)
            row = 4 * ((run_flags >> 8) & 15).bit_count()
            require(at + row * count == trun.end)
            if count:
                require(1 <= default_desc <= tracks[track_id].descriptions)
                if tracks[track_id].video:
                    require(default_desc in tracks[track_id].local_descriptions)
                if run_flags & 0x200:
                    data = p.read(at, row * count, trun.end)
                    offset = 4 * bool(run_flags & 0x100)
                    length = 0
                    for i in range(count):
                        value = unpack_from(">I", data, i*row + offset)[0]
                        require(value > 0)
                        length += value
                else:
                    require(default_size > 0)
                    length = count * default_size
                require(ranges.contains(cursor, length))
                cursor += length
                seen |= tracks[track_id].video
        prior_end = cursor
    return seen


def verify_mp4(p):
    moov = None
    branded = False
    media, fragments = [], []
    for kind, box in boxes(p, 0, p.end):
        if kind == b"ftyp":
            branded = box.length >= 8
        elif kind == b"moov":
            require(moov is None)
            moov = box
        elif kind == b"moof":
            fragments.append(box)
        elif kind == b"mdat":
            media.append(box)
        require(len(media) + len(fragments) <= 65_536)
    require(branded and moov and media)
    ranges = MediaRanges(media)
    seen = False
    tracks, defaults = {}, {}
    for kind, box in boxes(p, moov.body, moov.end):
        if kind == b"trak":
            track_id, track, present = parse_track(p, box, ranges)
            require(track_id not in tracks and len(tracks) < 1024)
            tracks[track_id] = track
            seen |= present
        if kind == b"mvex":
            for key, trex in boxes(p, box.body, box.end):
                if key == b"trex":
                    track_id = u32(p, trex, 4)
                    require(trex.length == 24 and u32(p, trex, 0) == 0 and track_id not in defaults and len(defaults) < 1024)
                    defaults[track_id] = (u32(p, trex, 8), u32(p, trex, 16))
    for moof in fragments:
        seen |= fragment(p, moof, tracks, defaults, ranges)
    require(seen)
