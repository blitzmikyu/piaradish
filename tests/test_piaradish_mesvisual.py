"""Tests for the mesvm visual interpreter family and MRG asset resolution.

Self-contained: synthetic operands only, no game data.  The image decode
layer is faked with a stub resolver producing flat-color images of the
right shapes, so compositing logic is tested without corpus dependence.
"""
import unittest

import numpy as np

from piaradish.mesvisual import (MesCompositor, MesScene, Sprite,
                                 Pia1VisualInterpreter, Pia2VisualInterpreter)


class StubImage:
    def __init__(self, w, h, rgb, indices=False):
        self.width = w
        self.height = h
        self.offx = 0
        self.offy = 0
        self._rgb = rgb
        self._decoded = self
        if indices:
            # uniform index-1 body with an index-0 border — index0 keying
            # test geometry
            self.stride = (w + 3) & -4
            body = bytearray(self.stride * h)
            for y in range(h):
                for x in range(w):
                    body[y * self.stride + x] = 0 if (x == 0 or y == 0) else 1
            self.indices = bytes(body)

    def to_rgba(self):
        out = bytearray()
        for _ in range(self.width * self.height):
            out += bytes((self._rgb[0], self._rgb[1], self._rgb[2], 255))
        return bytes(out)


class StubResolver:
    def __init__(self):
        self.images = {}

    def add(self, name, img):
        self.images[name.lower()] = img

    def load(self, name, frame=0):
        return self.images.get(name.lower())


def flat_scene_resolver():
    r = StubResolver()
    r.add('bg.mcg', StubImage(640, 400, (10, 20, 30)))
    r.add('bust.mcg', StubImage(360, 400, (200, 100, 100)))
    return r


class TestCompositor(unittest.TestCase):
    def test_background_top_anchored_400(self):
        comp = MesCompositor(flat_scene_resolver())
        scene = MesScene()
        scene.background = 'bg.mcg'
        fr = comp.render(scene)
        # 640x400 top-anchored: pixel 0,0 is the bg color; y=420 is black
        self.assertEqual(tuple(fr.px[0, 0, :3]), (10, 20, 30))
        self.assertEqual(tuple(fr.px[399, 0, :3]), (10, 20, 30))
        self.assertEqual(tuple(fr.px[420, 0, :3]), (0, 0, 0))

    def test_sprite_bottom_anchored_center(self):
        comp = MesCompositor(flat_scene_resolver())
        scene = MesScene()
        scene.sprites[1] = Sprite('bust.mcg', -1, -1, slot=1)
        fr = comp.render(scene)
        # 360x400 bust centered horizontally, top y=0 (400-height class)
        x0 = (640 - 360) // 2
        self.assertEqual(tuple(fr.px[10, x0 + 10, :3]), (200, 100, 100))
        self.assertEqual(tuple(fr.px[10, 5, :3]), (0, 0, 0))

    def test_green_keying(self):
        r = StubResolver()
        # sprite with a green (chroma) pixel region
        img = StubImage(100, 100, (1, 254, 3))
        r.add('cel.mcg', img)
        comp = MesCompositor(r, key_mode='green')
        scene = MesScene()
        scene.sprites[1] = Sprite('cel.mcg', 0, 0, slot=1)
        fr = comp.render(scene)
        # chroma green keys out — the underlying black shows
        self.assertEqual(tuple(fr.px[10, 10, :3]), (0, 0, 0))

    def test_index0_keying(self):
        r = StubResolver()
        img = StubImage(100, 100, (50, 50, 50), indices=True)
        r.add('cel.mcg', img)
        comp = MesCompositor(r, key_mode='index0')
        scene = MesScene()
        scene.sprites[1] = Sprite('cel.mcg', 50, 50, slot=1)
        fr = comp.render(scene)
        # index-0 border keyed out at (50,50) origin; inner pixel opaque
        self.assertEqual(tuple(fr.px[50, 50, :3]), (0, 0, 0))  # row 0 is index-0
        self.assertEqual(tuple(fr.px[55, 55, :3]), (50, 50, 50))


class TestPia2Interpreter(unittest.TestCase):
    def setUp(self):
        self.comp = MesCompositor(flat_scene_resolver())
        self.interp = Pia2VisualInterpreter(self.comp)

    def test_scene_load_via_surface_67(self):
        self.interp.feed('mesvm.presentation-4f', [('u8', 67)])
        self.interp.feed('mesvm.presentation-46', [('str', 'bg.mcg'), ('u8', 0), ('u8', 67)])
        self.assertEqual(self.interp.scene.background, 'bg.mcg')

    def test_content_classified_background(self):
        # content classification: P2BK prefix binds the background family
        # even without the op4f select context
        self.interp.feed('mesvm.presentation-46', [('str', 'P2BK00.mcg'), ('u8', 0), ('u8', 1)])
        self.assertEqual(self.interp.scene.background, 'P2BK00.mcg')

    def test_bust_placement(self):
        self.interp.feed('mesvm.presentation-46', [('str', 'P2C021A.mcg'), ('u8', 0), ('u8', 1)])
        sprites = list(self.interp.scene.sprites.values())
        self.assertTrue(any(s.name == 'P2C021A.mcg' for s in sprites))

    def test_resolved_variable_context(self):
        # the ret-context dict supplies live resolutions
        self.interp.feed('mesvm.presentation-46',
                         [('str', 'bg.mcg'), ('vare7', 0), ('vare7', 1)],
                         ret={0: 0, 1: 67})
        self.assertEqual(self.interp.scene.background, 'bg.mcg')


class TestPia1Interpreter(unittest.TestCase):
    def setUp(self):
        self.comp = MesCompositor(flat_scene_resolver(), key_mode='index0')
        self.interp = Pia1VisualInterpreter(self.comp)

    def test_background_through_staging_context(self):
        # the backend records strs[9] as the ret string context
        self.interp.feed('mesvm.scriptswap', [('u8', 24)], ret='bg.mcg')
        self.assertEqual(self.interp.scene.background, 'bg.mcg')

    def test_gpc_character_bind(self):
        self.interp.feed('mesvm.system-misc', [('u8', 255), ('str', 'Gpc\\Chr22x.Gpc')])
        sprites = list(self.interp.scene.sprites.values())
        self.assertTrue(any('chr22x' in s.name for s in sprites))

    def test_no_staging_no_display(self):
        # op2f without a staged name is a no-op (the honest contract)
        self.interp.feed('mesvm.scriptswap', [('u8', 24)], ret='')
        self.assertIsNone(self.interp.scene.background)


class TestMrgAssets(unittest.TestCase):
    def test_key_constants(self):
        from piaradish.mrgassets import PIA1_IMAGE_KEY, PIA2_IMAGE_KEY
        self.assertEqual(PIA2_IMAGE_KEY, 1)
        self.assertEqual(PIA1_IMAGE_KEY, 63)

    def test_lookup_extension_fallback(self):
        # resolver shape test with a fake archive structure
        from piaradish.mrgassets import MrgAssetResolver

        class FakeArc:
            byname = {'FOO.MCG': None}

        r = MrgAssetResolver({'cg': FakeArc()}, 1)
        self.assertEqual(r._lookup('foo'), 'FOO.MCG')
        self.assertEqual(r._lookup('foo.mcg'), 'FOO.MCG')
        self.assertIsNone(r._lookup('bar'))


if __name__ == '__main__':
    unittest.main()
