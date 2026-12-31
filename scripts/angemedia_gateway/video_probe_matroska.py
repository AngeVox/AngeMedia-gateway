"""Matroska/WebM: bind complete blocks (and lace frames) to declared tracks."""
from .video_probe_io import require


# Matroska segment-level elements end an unknown-sized Cluster.
_SEGMENT = 0x18538067
_CLUSTER = 0x1F43B675
_TRACKS = 0x1654AE6B
_LEVEL_ONE = {0x114D9B74, 0x1549A966, _CLUSTER, _TRACKS, 0x1C53BB6B,
              0x1941A469, 0x1043A770, 0x1254C367}


def vint(p, pos, end, *, element_id=False):
    first = p.uint(pos, 1, end)
    require(first)
    width = 9 - first.bit_length()
    require(not element_id or width <= 4)
    value = p.uint(pos, width, end)
    return (value if element_id else value ^ (1 << (7 * width))), width


def header(p, pos, end):
    p.charge()
    kind, id_width = vint(p, pos, end, element_id=True)
    size, width = vint(p, pos + id_width, end)
    body = pos + id_width + width
    unknown = size == (1 << (width * 7)) - 1
    require(not unknown or kind in (_CLUSTER, _SEGMENT))
    stop = end if unknown else body + size
    require(stop <= end)
    return kind, body, stop, unknown


def elements(p, start, end, *, in_segment=False):
    while start < end:
        kind, body, stop, unknown = header(p, start, end)
        if unknown and kind == _CLUSTER:
            require(in_segment)
            stop = body
            while stop < end:
                child, _, next_pos, child_unknown = header(p, stop, end)
                if child in _LEVEL_ONE or child == _SEGMENT:
                    break
                require(not child_unknown)
                stop = next_pos
        yield kind, body, stop
        start = stop


def parse_tracks(p, start, end):
    tracks = {}
    for kind, a, b in elements(p, start, end):
        if kind != 0xAE:
            continue
        props = {}
        for tag, x, y in elements(p, a, b):
            if tag in (0xD7, 0x83, 0x9C):  # number, type, lacing
                require(tag not in props and 1 <= y-x <= 8)
                props[tag] = p.uint(x, y-x, y)
            elif tag == 0x86:  # CodecID: registered picture codecs use V_.
                require(tag not in props and y > x)
                props[tag] = p.read(x, min(2, y-x), y)
        number = props.get(0xD7, 0)
        require(number and number not in tracks and 0x83 in props and len(tracks) < 1024)
        video = props[0x83] == 1
        require(not video or props.get(0x86) == b"V_")
        tracks[number] = (video, props.get(0x9C, 1) != 0)
    return tracks


def check_laces(p, mode, pos, end):
    frames = p.uint(pos, 1, end) + 1
    pos += 1
    require(frames >= 2)
    p.charge(frames)
    if mode == 2:  # fixed-size
        require(end-pos >= frames and (end-pos) % frames == 0)
        return
    total = previous = 0
    for i in range(frames-1):
        if mode == 1:  # Xiph
            size = 0
            while True:
                p.charge()
                value = p.uint(pos, 1, end)
                pos += 1
                size += value
                if value != 255:
                    break
        else:  # first unsigned EBML size, remaining sizes are signed deltas
            value, width = vint(p, pos, end)
            pos += width
            size = value if i == 0 else previous + value - ((1 << (7*width-1)) - 1)
            previous = size
        require(size > 0)
        total += size
    require(total < end - pos)  # last frame gets the remaining, nonempty bytes


def block(p, start, end, tracks):
    number, width = vint(p, start, end)
    require(number in tracks)
    video, allows_lacing = tracks[number]
    flags = p.uint(start + width + 2, 1, end)
    body = start + width + 3
    require(body < end)
    mode = (flags >> 1) & 3
    if mode:
        require(allows_lacing)
        check_laces(p, mode, body, end)
    return video


def verify_segment(p, start, end):
    tracks = None
    clusters = []
    for kind, a, b in elements(p, start, end, in_segment=True):
        if kind == _TRACKS:
            require(tracks is None)
            tracks = parse_tracks(p, a, b)
        elif kind == _CLUSTER:
            require(len(clusters) < 65_536)
            clusters.append((a, b))
    require(tracks)
    seen = False
    for a, b in clusters:
        for child, x, y in elements(p, a, b):
            if child == 0xA3:
                seen |= block(p, x, y, tracks)
            elif child == 0xA0:
                found = False
                for field, m, n in elements(p, x, y):
                    if field == 0xA1:
                        require(not found)
                        seen |= block(p, m, n, tracks)
                        found = True
                require(found)
    return seen


def verify_matroska(p, webm):
    recognized = video = False
    for kind, start, end in elements(p, 0, p.end):
        if kind == 0x1A45DFA3:
            for field, a, b in elements(p, start, end):
                if field == 0x4282:
                    require(0 < b-a <= 8)
                    doctype = p.read(a, b-a, b)
                    require(doctype == b"webm" or not webm and doctype == b"matroska")
                    recognized = True
        elif kind == _SEGMENT:
            require(recognized)
            video |= verify_segment(p, start, end)
    require(video)
