"""Game-data-free unit tests for the pia-radish presentation layer.

Covers: the MCG LZSS decoder on synthetic data, palette-key transparency
semantics, the compositor's alpha blending and transition families, the
presenter's event-to-layer-state machine, the text resolver's pack seam,
and VK-native input mapping.  No game data - all fixtures are synthetic.
"""
import struct
import unittest

import numpy as np

from piaradish.mcg import lzss_decode
from piaradish.presentation import (InputEvent, TextResolver, LayerState,
                                    DEFAULT_KEYMAP, VK_RETURN, VK_CONTROL,
                                    ACT_ADVANCE, ACT_SKIP_HOLD, effect_info)
from piaradish.render import Compositor, Frame, W, H
from piaradish.presenter import Presenter


def lzss_encode_literals(data):
    """Encode raw bytes as all-literal LZSS for decoder round-trip tests."""
    out = bytearray()
    i = 0
    while i < len(data):
        chunk = data[i:i + 8]
        ctrl = (1 << len(chunk)) - 1
        out.append(ctrl)
        out.extend(chunk)
        i += 8
    return bytes(out)


class LzssTests(unittest.TestCase):
    def test_literal_roundtrip(self):
        payload = bytes(range(64))
        enc = lzss_encode_literals(payload)
        dec = lzss_decode(enc, len(payload))
        self.assertEqual(dec[:len(payload)], payload)

    def test_match_copy(self):
        # control byte 0b00000010: bit1 literal, others match-refs... simpler:
        # one literal 'A' then a match copying it 3 times.
        # ctrl bits: bit0=1 literal, bit1=0 match
        ctrl = 0x01
        lit = ord('A')
        # match: disp = current ring pos 0xfee+1 written -> absolute 0xfee, len 3+3=6
        pos_after_lit = (0xfee + 1) & 4095
        disp = 0xfee
        length_code = (6 - 3) << 12
        m = bytes([ctrl, lit, disp & 0xff, (disp >> 8) | ((length_code >> 8) & 0xf0)])
        # hmm - construct the u16 properly: low 12 bits disp, high 4 bits len-3
        u16 = (disp & 0xfff) | ((6 - 3) << 12)
        m = bytes([ctrl, lit, u16 & 0xff, (u16 >> 8) & 0xff])
        dec = lzss_decode(m, 7)
        self.assertEqual(dec[:7], b'A' * 7)


class FakeAsset:
    """Synthetic asset stand-in for the resolver."""

    def __init__(self, w, h, rgba):
        self.width = w
        self.height = h
        self._rgba = rgba

    def to_rgba(self):
        return self._rgba

    def to_rgba_with_key(self, k):
        return self._rgba


class FakeResolver:
    def __init__(self, images):
        self.images = images

    def load(self, name):
        return self.images.get(name.lower()) if name else None

    def find(self, name):
        return None


def solid_image(w, h, rgb, alpha=255):
    rgba = bytearray()
    for _ in range(w * h):
        rgba += bytes((rgb[0], rgb[1], rgb[2], alpha))
    return FakeAsset(w, h, bytes(rgba))


class CompositorTests(unittest.TestCase):
    def test_background_blit(self):
        res = FakeResolver({'bg': solid_image(640, 480, (10, 20, 30))})
        comp = Compositor(res)
        layers = LayerState()
        layers.background = 'bg'
        fr = comp.render_base(layers)
        self.assertEqual(tuple(fr.px[100, 100][:3]), (10, 20, 30))

    def test_black_white_solids(self):
        comp = Compositor(FakeResolver({}))
        layers = LayerState()
        layers.background = 'BLACK'
        fr = comp.render_base(layers)
        self.assertEqual(tuple(fr.px[0, 0][:3]), (0, 0, 0))
        layers.background = 'WHITE'
        fr = comp.render_base(layers)
        self.assertEqual(tuple(fr.px[0, 0][:3]), (255, 255, 255))

    def test_sprite_alpha_compositing(self):
        # a sprite whose left half is transparent, right half red
        w, h = 4, 4
        rgba = bytearray()
        for y in range(h):
            for x in range(w):
                if x < 2:
                    rgba += bytes((0, 0, 0, 0))
                else:
                    rgba += bytes((255, 0, 0, 255))
        sprite = FakeAsset(w, h, bytes(rgba))
        res = FakeResolver({'bg': solid_image(640, 480, (0, 0, 200)), 'sp': sprite})
        comp = Compositor(res)
        layers = LayerState()
        layers.background = 'bg'
        layers.bustups[0] = ('sp', 0)
        fr = comp.render_base(layers)
        # sprite bottom-anchored centered: x center 318-322, bottom rows
        y = H - 2
        xmid = W // 2
        self.assertEqual(tuple(fr.px[y, xmid + 1][:3]), (255, 0, 0))   # right half red
        self.assertEqual(tuple(fr.px[y, xmid - 1][:3]), (0, 0, 200))   # left half shows bg

    def test_crossfade_endpoints(self):
        comp = Compositor(FakeResolver({}))
        old = np.zeros((H, W, 4), np.uint8)
        new = np.zeros((H, W, 4), np.uint8)
        new[:, :, 0] = 255
        fr0 = comp.render_transition(old, new, 1, 0.0)
        fr1 = comp.render_transition(old, new, 1, 1.0)
        self.assertLess(int(fr0.px[:, :, 0].mean()), 10)
        self.assertGreater(int(fr1.px[:, :, 0].mean()), 245)

    def test_fade_black_midpoint_is_dark(self):
        comp = Compositor(FakeResolver({}))
        old = np.full((H, W, 4), 200, np.uint8)
        new = np.full((H, W, 4), 200, np.uint8)
        fr = comp.render_transition(old, new, 271, 0.5)
        self.assertLess(int(fr.px[:, :, :3].mean()), 20)


class PresenterTests(unittest.TestCase):
    def _pres(self):
        res = FakeResolver({'bk01': solid_image(640, 480, (5, 5, 5))})
        return Presenter(res, None)

    def test_background_event(self):
        p = self._pres()
        p.feed('PiaSystem.Background', ['bk01', 0, 0])
        self.assertEqual(p.layers.background, 'bk01')

    def test_bustup_slots_and_clear(self):
        p = self._pres()
        p.feed('PiaSystem.BustUp', ['c01a', -1, -1])
        p.feed('PiaSystem.BustUp', ['c02a', -1, -1])
        self.assertEqual(len(p.layers.bustups), 2)
        p.feed('PiaSystem.BustUpClear', [-1])
        self.assertEqual(len(p.layers.bustups), 0)

    def test_hitret_moves_page_to_backlog(self):
        p = self._pres()
        p.feed('PiaSystem.name', ['sp', '00001', 0])
        p.feed('PiaSystem.message', ['line one', -1])
        p.feed('PiaSystem.hitret', [100, -1, 0, 1])
        self.assertEqual(p.backlog[-1]['lines'], ['line one'])
        self.assertEqual(p.backlog[-1]['voice'], '00001')
        self.assertEqual(p.text, [])

    def test_transition_pending_and_consumed(self):
        p = self._pres()
        p.feed('PiaSystem.Background', ['bk01', 0, 0])
        p.feed('PiaSystem.graphicDraw', [1, 2, 50, -1])
        self.assertIsNotNone(p.pending_transition)
        frames = p.render_transition_frames(4)
        self.assertEqual(len(frames), 4)
        self.assertIsNone(p.pending_transition)

    def test_audio_log(self):
        p = self._pres()
        p.feed('PiaSystem.playMusic', ['bgm1', 0, 2000])
        self.assertEqual(p.audio_log[-1]['op'], 'playMusic')


class SeamTests(unittest.TestCase):
    def test_text_resolver_pack_override(self):
        tr = TextResolver()
        tr.install_pack({'key1': 'English text'})
        self.assertEqual(tr.resolve('key1', '日本語'), 'English text')
        self.assertEqual(tr.resolve('key2', '日本語'), '日本語')

    def test_name_substitution(self):
        tr = TextResolver()
        out = tr.substitute_names('\uff0a\uff11\uff0a is here', 'Kanna', 'Aki')
        self.assertEqual(out, 'Kanna is here')

    def test_vk_input_mapping(self):
        ev = InputEvent('key', vk=VK_RETURN, down=True)
        self.assertEqual(ev.action(), ACT_ADVANCE)
        ev2 = InputEvent('key', vk=VK_CONTROL, down=True)
        self.assertEqual(ev2.action(), ACT_SKIP_HOLD)
        ev3 = InputEvent('key', vk=VK_RETURN, down=False)
        self.assertIsNone(ev3.action())

    def test_effect_info_known_unknown(self):
        self.assertEqual(effect_info(261)['name'], 'blinds-horizontal')
        self.assertTrue(effect_info(999)['name'].startswith('unknown'))


if __name__ == '__main__':
    unittest.main()
