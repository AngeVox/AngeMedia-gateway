"""Sample-index compatibility and fail-closed behavior; no codec dependency."""
import io
import struct
import unittest

from video_fixture_support import MP4, WEBM
from angemedia_gateway.video_container import InvalidVideoContainer, validate_video_stream
from angemedia_gateway.video_probe_io import Probe
from angemedia_gateway.video_probe_isobmff import Box, MediaRanges, sample_table


def box(kind, payload):
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def ints(*items):
    return struct.pack(">" + "I" * len(items), *items)


class VideoSampleValidationTest(unittest.TestCase):
    def test_sample_location_and_description_must_be_local(self):
        for field, offset, value in ((b"stco", 12, 1), (b"url ", 4, 0), (b"stsc", 20, 99)):
            bad = bytearray(MP4)
            struct.pack_into(">I", bad, bad.index(field) + offset, value)
            with self.subTest(field=field), self.assertRaises(InvalidVideoContainer):
                validate_video_stream(io.BytesIO(bad), extension=".mp4")

    def test_compact_sizes_and_64_bit_chunks_exact_boundary(self):
        def verify(sizes, end):
            # An mdat can lie above 4 GiB in ISO BMFF. Exercise the address
            # arithmetic without a multi-GiB download or a sparse fixture.
            at = (1 << 32) + 64
            table = b"".join((
                box(b"stz2", ints(0, 4, 2) + sizes),
                box(b"stsc", ints(0, 1, 1, 2, 1)),
                box(b"co64", ints(0, 1) + struct.pack(">Q", at)),
                box(b"stts", ints(0, 1, 2, 10)),
            ))
            return sample_table(Probe(io.BytesIO(table)), Box(0, 0, len(table)), {1},
                                MediaRanges([Box(at-8, at, at+end)]))
        self.assertTrue(verify(b"\x37", 10))
        with self.assertRaises(InvalidVideoContainer):
            verify(b"\x37", 9)

    def test_track_type_and_codec_agree(self):
        bad = WEBM.replace(b"V_VP9", b"A_VP9")
        self.assertNotEqual(bad, WEBM)
        with self.assertRaises(InvalidVideoContainer):
            validate_video_stream(io.BytesIO(bad), extension=".webm")

    def test_open_file_handle_is_preserved_on_both_outcomes(self):
        for payload in (MP4, MP4[:-32]):
            stream = io.BytesIO(payload)
            stream.seek(7)
            if len(payload) == len(MP4):
                validate_video_stream(stream, extension=".MP4")
            else:
                with self.assertRaises(InvalidVideoContainer):
                    validate_video_stream(stream, extension=".mp4")
            self.assertEqual(stream.tell(), 7)

    def test_declared_gigantic_table_fails_before_reading_its_entries(self):
        bad = bytearray(MP4)
        struct.pack_into(">I", bad, bad.index(b"stsz") + 12, 0xffffffff)
        with self.assertRaises(InvalidVideoContainer):
            validate_video_stream(io.BytesIO(bad), extension=".mp4")
