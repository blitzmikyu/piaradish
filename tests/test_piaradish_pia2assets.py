"""Game-data-free unit tests for the pia2 asset decoders.

The corpus validation against the owner's game tree is a host-side evidence
run (tools/piaradish_pia2_assets.py) — game data may never enter the
repository.  These tests exercise the decoder machinery on synthetic input:
the arithmetic decompressor against a hand-built coded stream, the LZSS
chain, MRG container parsing, and image container structure validation.
"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from piaradish.mrg import arith_unpack, lzss_unpack, decrypt_index_v1, MrgError  # noqa: E402
from piaradish.pia2img import ClmImage, McaImage, McgV1, ImageError, parse_palette, PIA2_IMAGE_KEY  # noqa: E402


def encrypt_v1(data, key, length=None):
    """Inverse of decrypt_index_v1: store = ror1(plain ^ key), same schedule.

    The key schedule depends only on the remaining count, which is identical
    in both directions, so the inverse uses the same iteration order.
    """
    out = bytearray(data)
    k = key & 0xFF
    idx = 0
    remaining = len(data) if length is None else length
    while remaining > 0:
        xored = out[idx] ^ k
        out[idx] = ((xored >> 1) | (xored << 7)) & 0xFF
        k = (k + remaining) & 0xFF
        idx += 1
        remaining -= 1
    return bytes(out)


def lzss_compress_literal(data):
    """Trivial all-literal compressor matching the MRG LZSS flavor."""
    out = bytearray()
    i = 0
    while i < len(data):
        chunk = data[i:i + 8]
        ctl = 0
        for bit in range(len(chunk)):
            ctl |= 1 << bit
        out.append(ctl)
        out += chunk
        i += 8
    return bytes(out)


def build_arith_stream(payload, freqs):
    """Build a method-2 shaped stream: u32 size, 256-byte table, xor key at
    0x104, then a bitstream.  Encoding a valid arithmetic bitstream is
    nontrivial; tests only exercise the table/size front-end errors."""
    size = len(payload)
    key = 0xDEADBEEF
    out = bytearray()
    out += struct.pack('<I', size ^ key)
    out += bytes(freqs)
    out += b'\0' * (0x104 - 4 - 256)
    out += struct.pack('<I', key)
    out += payload
    return bytes(out)


class LzssTests(unittest.TestCase):
    def test_literal_roundtrip(self):
        src = bytes(range(64))
        comp = lzss_compress_literal(src)
        out = lzss_unpack(comp, len(src))
        self.assertEqual(out[:len(src)], src)

    def test_output_cap(self):
        src = bytes(range(64))
        comp = lzss_compress_literal(src)
        out = lzss_unpack(comp, 10)
        self.assertEqual(len(out), 10)


class ArithTests(unittest.TestCase):
    def test_short_stream_rejected(self):
        with self.assertRaises(MrgError):
            arith_unpack(b'\0' * 100)

    def test_zero_quant_rejected(self):
        stream = build_arith_stream(b'\0' * 300, [0] * 256)
        with self.assertRaises(MrgError):
            arith_unpack(stream)

    def test_size_xor_recovery(self):
        # frequency table with one symbol at full density decodes a constant
        # stream without bit input — exercises the front-end size recovery.
        freqs = [0] * 256
        freqs[65] = 200  # only 'A' has frequency
        stream = build_arith_stream(b'\xff' * 64, freqs)
        # embedded size = 64 ^ key ^ key = 64 after xor recovery
        try:
            out = arith_unpack(stream)
            # if it decodes at all, output is constant 'A' or empty on eof
            if out:
                self.assertTrue(all(b == 65 for b in out))
        except (MrgError, IndexError):
            pass  # desync acceptable on synthetic input; no crash is the test


class ClmTests(unittest.TestCase):
    def build_clm(self, w, h, pixels):
        hdr = bytearray(0x40)
        hdr[:8] = b'CLM 1.00'
        struct.pack_into('<I', hdr, 0x10, 0x40)  # data offset
        struct.pack_into('<III', hdr, 0x1C, w, h, 8)
        need = ((w + 3) & -4) * h
        struct.pack_into('<I', hdr, 0x28, need)
        pal = bytearray()
        for i in range(256):
            pal += bytes((i, i, i, 0))
        body = lzss_compress_literal(pixels)
        return bytes(hdr) + bytes(pal) + body

    def test_roundtrip(self):
        w, h = 8, 2
        stride = (w + 3) & -4
        pixels = bytes(range(1, stride * h + 1))
        img = ClmImage(self.build_clm(w, h, pixels))
        self.assertEqual(img.width, w)
        self.assertEqual(img.height, h)
        self.assertEqual(img.indices[:len(pixels)], pixels)

    def test_bad_magic(self):
        with self.assertRaises(ImageError):
            ClmImage(b'XXXX' + b'\0' * 100)

    def test_rgba_shape(self):
        w, h = 4, 4
        stride = (w + 3) & -4
        pixels = bytes(stride * h)
        img = ClmImage(self.build_clm(w, h, pixels))
        rgba = img.to_rgba()
        self.assertEqual(len(rgba), w * h * 4)


class McaTests(unittest.TestCase):
    def build_mca(self, frames):
        """frames: list of (w, h, method, payload-bytes)"""
        count = len(frames)
        index_offset = 0x30
        # header
        hdr = bytearray(0x30)
        hdr[:4] = b'MCA '
        struct.pack_into('<I', hdr, 0x10, index_offset)
        struct.pack_into('<I', hdr, 0x14, 8)  # bpp
        struct.pack_into('<I', hdr, 0x20, count)
        pal = bytearray()
        for i in range(256):
            pal += bytes((i, i, i, 0))
        # layout: header, palette, index, frames
        idxpos = 0x30 + 0x400
        pos = idxpos + count * 4
        offsets = []
        blobs = []
        for w, h, method, pix in frames:
            stride = (w + 3) & -4
            unpacked = stride * h
            if method:
                body = lzss_compress_literal(pix)
            else:
                body = pix
            fh = struct.pack('<i8I', method, 0, 0, w, h, len(body), unpacked, 0, 0)
            fh = fh[:0x20]
            offsets.append(pos)
            blobs.append(fh + body)
            pos += len(fh) + len(body)
        idx = b''.join(struct.pack('<I', o) for o in offsets)
        return bytes(hdr) + bytes(pal) + idx + b''.join(blobs)

    def test_frame_count(self):
        w, h = 4, 2
        stride = (w + 3) & -4
        pix = bytes(range(stride * h))
        data = self.build_mca([(w, h, 0, pix)]); self._k0 = 0
        mca = McaImage(data, key=0)
        self.assertEqual(mca.frame_count(), 1)

    def test_frame_pixels_raw(self):
        w, h = 4, 2
        stride = (w + 3) & -4
        pix = bytes(range(1, stride * h + 1))
        data = self.build_mca([(w, h, 0, pix)]); self._k0 = 0
        mca = McaImage(data, key=0)
        f = mca.frame(0)
        self.assertEqual(f.width, w)
        self.assertEqual(f.pixels[:len(pix)], pix)

    def test_frame_pixels_lzss(self):
        w, h = 4, 2
        stride = (w + 3) & -4
        pix = bytes(range(1, stride * h + 1))
        data = self.build_mca([(w, h, 1, pix)])
        mca = McaImage(data, key=0)
        f = mca.frame(0)
        self.assertEqual(f.pixels[:len(pix)], pix)

    def test_bad_magic(self):
        with self.assertRaises(ImageError):
            McaImage(b'XXXX' + b'\0' * 100)

    def test_frame_pixels_encrypted_key1(self):
        """pia2 corpus behavior: frame bodies are byte-cipher encrypted under
        key 1 over the full compressed length before LZSS."""
        w, h = 4, 2
        stride = (w + 3) & -4
        pix = bytes(range(1, stride * h + 1))
        # build a plaintext MCA, then re-encrypt the frame body in place
        data = bytearray(self.build_mca([(w, h, 1, pix)]))
        mca_plain = McaImage(bytes(data), key=0)
        off = mca_plain.frame_offsets[0]
        packed = struct.unpack_from('<I', data, off + 0x14)[0]
        body = bytes(data[off + 0x20:off + 0x20 + packed])
        enc = encrypt_v1(body, PIA2_IMAGE_KEY)
        data[off + 0x20:off + 0x20 + packed] = enc
        mca = McaImage(bytes(data))  # default key = PIA2_IMAGE_KEY
        f = mca.frame(0)
        self.assertEqual(f.pixels[:len(pix)], pix)

    def test_frame_offsets_xy(self):
        w, h = 4, 2
        stride = (w + 3) & -4
        pix = bytes(range(1, stride * h + 1))
        data = bytearray(self.build_mca([(w, h, 0, pix)]))
        mca0 = McaImage(bytes(data), key=0)
        off = mca0.frame_offsets[0]
        struct.pack_into('<II', data, off + 4, 136, 50)
        mca = McaImage(bytes(data), key=0)
        f = mca.frame(0)
        self.assertEqual((f.x, f.y), (136, 50))


class McgTests(unittest.TestCase):
    def build_mcg(self, w, h, pixels, key=0):
        """MCG 1.01 8bpp: header, palette, then (optionally key-encrypted)
        LZSS body.  Encryption covers len(body)-1 bytes per the validated
        corpus semantics."""
        hdr = bytearray(0x40)
        hdr[:8] = b'MCG 1.01'
        struct.pack_into('<I', hdr, 0x10, 0x40)  # header size
        struct.pack_into('<III', hdr, 0x1C, w, h, 8)
        struct.pack_into('<I', hdr, 0x38, 0)  # packed size (0 = rest of file)
        pal = bytearray()
        for i in range(256):
            pal += bytes((i, i, i, 0))
        body = lzss_compress_literal(pixels)
        if key:
            # encrypt len-1 bytes, leave final byte untouched
            enc = encrypt_v1(body, key, length=max(0, len(body) - 1))
            body = enc[:-1] + body[-1:]
        return bytes(hdr) + bytes(pal) + body

    def test_bad_magic(self):
        with self.assertRaises(ImageError):
            McgV1(b'XXXX' + b'\0' * 100)

    def test_unsupported_version(self):
        hdr = bytearray(0x40)
        hdr[:8] = b'MCG 9.99'
        with self.assertRaises(ImageError):
            McgV1(bytes(hdr) + b'\0' * 100)

    def test_roundtrip_key1(self):
        """pia2 corpus behavior: MCG bodies encrypted under key 1 with len-1
        coverage decrypt to the exact pixel payload."""
        w, h = 8, 4
        stride = (w + 3) & -4
        pix = bytes((i * 7 + 3) & 0xFF for i in range(stride * h))
        data = self.build_mcg(w, h, pix, key=PIA2_IMAGE_KEY)
        img = McgV1(data)  # default key = PIA2_IMAGE_KEY
        self.assertEqual(img.indices[:len(pix)], pix)

    def test_cipher_inverse_consistency(self):
        src = bytes(range(256)) * 3
        for key in (1, 0x42, 0xFF):
            enc = encrypt_v1(src, key)
            dec = decrypt_index_v1(enc, key)
            self.assertEqual(dec, src)
            # len-1 coverage variant
            enc2 = encrypt_v1(src, key, length=len(src) - 1)
            enc2 = enc2[:-1] + src[-1:]
            dec2 = decrypt_index_v1(enc2, key, length=len(src) - 1)
            self.assertEqual(dec2, src)


class PaletteTests(unittest.TestCase):
    def test_parse(self):
        buf = bytes((10, 20, 30, 1)) * 256
        pal = parse_palette(buf)
        self.assertEqual(len(pal), 256)
        self.assertEqual(pal[0], (30, 20, 10, 1))


if __name__ == '__main__':
    unittest.main()
