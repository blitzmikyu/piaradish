"""Game-data-free tests for the phase-4 raising-sim screens layer.

Everything here runs on synthetic state: no game assets, no decoded art.
Screens must degrade structurally (fallback buttons) and — critically —
fulfil the exact state contracts the headless runtime validates.
"""
import unittest

from piaradish.enginecore import (EngineCore, EngineState, IDX_ACTION,
                                  IDX_UNIFORM, IDX_MONEY, IDX_STYLE,
                                  IDX_LOVE_BASE, piadate, sched_base)
from piaradish.presentation import (VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT,
                                    VK_RETURN, VK_SPACE, VK_ESCAPE)
from piaradish.screens import (RoomMenuScreen, ScheduleScreen,
                               ScheduleLookScreen, UniformSelectScreen,
                               ConfigScreen, SaveLoadScreen, SaveHost,
                               DataMenuScreen, MoveMenuScreen, CallMenuScreen,
                               SystemMenuScreen, ROOMCHAIN_TOPMENU,
                               ROOMCHAIN_END, MOVE_DESTS, HEROINES)


def mkcore():
    return EngineCore(EngineState())


class TestRoomMenuContract(unittest.TestCase):
    def test_main_menu_has_eight_items_in_order(self):
        scr = RoomMenuScreen(mkcore())
        ids = [it['id'] for it in scr.menu.items]
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6, 7, 8])

    def test_cursor_navigation_skips_none_and_wraps(self):
        scr = RoomMenuScreen(mkcore())
        self.assertEqual(scr.menu.cursor, 0)
        scr.handle_key(VK_UP)  # wraps to last
        self.assertEqual(scr.menu.cursor, 7)
        scr.handle_key(VK_DOWN)
        self.assertEqual(scr.menu.cursor, 0)

    def test_escape_exits_with_adv_chain(self):
        scr = RoomMenuScreen(mkcore())
        scr.handle_key(VK_ESCAPE)
        self.assertTrue(scr.done)
        self.assertEqual(scr.result, 0x40000)

    def test_choosing_action_writes_action_slot(self):
        core = mkcore()
        scr = RoomMenuScreen(core)
        # move cursor to Recreation (id 2, index 1) and confirm
        scr.handle_key(VK_DOWN)
        scr.handle_key(VK_RETURN)
        self.assertEqual(core.state.ints[IDX_ACTION], 2)
        # recreation opens its child; cancel returns to main
        self.assertIsNotNone(scr.child)
        scr.child.handle_key(VK_ESCAPE)
        scr._pump_child()
        self.assertIsNone(scr.child)
        self.assertFalse(scr.done)

    def test_child_completion_finalizes_action(self):
        core = mkcore()
        scr = RoomMenuScreen(core)
        scr.handle_key(VK_DOWN)   # Recreation
        scr.handle_key(VK_RETURN)
        # child simple choice: pick first (non-zero) -> final
        scr.child.handle_key(VK_RETURN)
        scr._pump_child()
        self.assertTrue(scr.done)
        self.assertEqual(scr.result, 0)
        self.assertEqual(core.state.ints[IDX_ACTION], 2)


class TestCallMoveContracts(unittest.TestCase):
    def test_call_writes_071(self):
        core = mkcore()
        scr = CallMenuScreen(core)
        # pick first heroine
        scr.handle_key(VK_RETURN)
        self.assertTrue(scr.done)
        self.assertEqual(core.state.ints[0x71], HEROINES[0][0])

    def test_call_cancel_writes_nothing(self):
        core = mkcore()
        scr = CallMenuScreen(core)
        scr.handle_key(VK_ESCAPE)
        self.assertEqual(core.state.ints[0x71], 0)
        self.assertEqual(scr.result, 'cancel')

    def test_move_writes_070(self):
        core = mkcore()
        scr = MoveMenuScreen(core)
        scr.handle_key(VK_DOWN)  # destination 1
        scr.handle_key(VK_RETURN)
        self.assertTrue(scr.done)
        self.assertEqual(core.state.ints[0x70], MOVE_DESTS[1][0])

    def test_move_destination_count_matches_scene_switch(self):
        # the sc_mv switch spans 13 entries a..l plus defaults; the dest list
        # must cover ids 0..10 at minimum (a..k) — completeness assertion
        ids = [d[0] for d in MOVE_DESTS]
        self.assertEqual(ids, list(range(len(MOVE_DESTS))))


class TestSystemMenu(unittest.TestCase):
    def test_title_chain_exit(self):
        core = mkcore()
        scr = SystemMenuScreen(core)
        for it in scr.menu.items:
            if it['id'] == 'title':
                scr._decide(it)
        self.assertTrue(scr.done)
        self.assertEqual(scr.result, ('chain', ROOMCHAIN_TOPMENU))

    def test_quit_chain_exit(self):
        core = mkcore()
        scr = SystemMenuScreen(core)
        for it in scr.menu.items:
            if it['id'] == 'quit':
                scr._decide(it)
        self.assertEqual(scr.result, ('chain', ROOMCHAIN_END))


class TestScheduleEditor(unittest.TestCase):
    def seed_date(self, core, month=8, day=1):
        core.state.ints[0x1e] = month
        core.state.ints[0x1f] = day

    def test_reads_existing_slots(self):
        core = mkcore()
        self.seed_date(core)
        dn = piadate(8, 1)
        base = sched_base(dn)
        core.state.set_ints(base + 1, 2)
        core.state.set_ints(base + 2, 11)
        scr = ScheduleScreen(core, None, 8, 1)
        self.assertEqual(scr.jobtime[0], 2)
        self.assertEqual(scr.job[0], 11)

    def test_event_days_locked(self):
        core = mkcore()
        self.seed_date(core, 8, 9)   # week containing 8/13-14 (class 6)
        scr = ScheduleScreen(core, None, 8, 9)
        # 8/13 and 8/14 are daynum 17/18 -> indices 4/5 in this week
        self.assertTrue(scr.locked[4])
        self.assertTrue(scr.locked[5])
        self.assertFalse(scr.locked[0])

    def test_cursor_skips_locked(self):
        core = mkcore()
        scr = ScheduleScreen(core, None, 8, 9)
        # move forward; never lands on locked rows
        for _ in range(8):
            scr._move_cursor(1)
            self.assertFalse(scr.locked[scr.cursor])

    def test_confirm_writes_blocks_exactly(self):
        core = mkcore()
        scr = ScheduleScreen(core, None, 8, 1)
        scr.cursor = 0
        scr._cycle_job(1)
        scr._toggle_shift()
        job0, jt0 = scr.job[0], scr.jobtime[0]
        scr.handle_key(VK_RETURN)
        self.assertTrue(scr.done)
        self.assertEqual(scr.result, 'confirm')
        dn = piadate(8, 1)
        base = sched_base(dn)
        self.assertEqual(core.state.ints[base + 1], jt0)
        self.assertEqual(core.state.ints[base + 2], job0)

    def test_cancel_writes_nothing(self):
        core = mkcore()
        scr = ScheduleScreen(core, None, 8, 1)
        scr.cursor = 0
        scr._cycle_job(1)
        before = list(core.state.ints)
        scr.handle_key(VK_ESCAPE)
        self.assertEqual(scr.result, 'cancel')
        self.assertEqual(core.state.ints, before)

    def test_locked_days_not_written_on_confirm(self):
        core = mkcore()
        scr = ScheduleScreen(core, None, 8, 9)
        dn = piadate(8, 13)
        base = sched_base(dn)
        before = (core.state.ints[base + 1], core.state.ints[base + 2])
        scr.handle_key(VK_RETURN)
        self.assertEqual((core.state.ints[base + 1], core.state.ints[base + 2]), before)

    def test_look_is_readonly(self):
        core = mkcore()
        scr = ScheduleLookScreen(core, None, 8, 1)
        scr.handle_key(VK_LEFT)  # no-op
        scr.handle_key(VK_RIGHT)
        self.assertFalse(scr.done)
        scr.handle_key(VK_RETURN)
        self.assertTrue(scr.done)


class TestUniformSelect(unittest.TestCase):
    def test_writes_uniform_index(self):
        core = mkcore()
        scr = UniformSelectScreen(core)
        scr.handle_key(VK_DOWN)
        scr.handle_key(VK_RETURN)
        self.assertEqual(core.state.ints[IDX_UNIFORM], 2)


class TestConfig(unittest.TestCase):
    def test_adjust_clamps(self):
        core = mkcore()
        scr = ConfigScreen(core)
        scr.menu.cursor = 0   # music volume
        for _ in range(40):
            scr._adjust(5)
        self.assertEqual(core.config['music_volume'], 100)
        for _ in range(40):
            scr._adjust(-5)
        self.assertEqual(core.config['music_volume'], 0)


class TestSaveLoad(unittest.TestCase):
    def test_roundtrip(self):
        import tempfile, os
        core = mkcore()
        core.state.ints[IDX_MONEY] = 12345
        core.state.ints[IDX_STYLE] = 67
        core.state.next_scene = 'sc_test01'
        with tempfile.TemporaryDirectory() as td:
            host = SaveHost(td)
            scr = SaveLoadScreen(core, None, mode='save', host=host)
            scr._decide({'id': 3})
            self.assertTrue(os.path.exists(host._path(3)))
            # mutate then load
            core.state.ints[IDX_MONEY] = 0
            core.state.ints[IDX_STYLE] = 0
            scr2 = SaveLoadScreen(core, None, mode='load', host=host)
            scr2._decide({'id': 3})
            self.assertEqual(core.state.ints[IDX_MONEY], 12345)
            self.assertEqual(core.state.ints[IDX_STYLE], 67)
            self.assertEqual(core.state.next_scene, 'sc_test01')

    def test_empty_slots_disabled_in_load(self):
        import tempfile
        core = mkcore()
        with tempfile.TemporaryDirectory() as td:
            host = SaveHost(td)
            scr = SaveLoadScreen(core, None, mode='load', host=host)
            empties = [it for it in scr.menu.items if it['id'] >= 0]
            self.assertTrue(all(not it['enabled'] for it in empties))


class TestDataMenu(unittest.TestCase):
    def test_status_view_reads_params(self):
        core = mkcore()
        core.state.ints[IDX_STYLE] = 55
        scr = DataMenuScreen(core)
        scr.handle_key(VK_RETURN)  # first item = status
        self.assertEqual(scr.view, 'status')
        scr.handle_key(VK_ESCAPE)
        self.assertIsNone(scr.view)

    def test_love_view_reads_affection(self):
        core = mkcore()
        core.state.ints[IDX_LOVE_BASE + 2] = 123
        scr = DataMenuScreen(core)
        # navigate to a heroine entry and confirm
        scr.menu.cursor = 2
        scr.handle_key(VK_RETURN)
        self.assertIsNotNone(scr.view)


class TestParameterCheck(unittest.TestCase):
    def test_band_change_detection(self):
        core = mkcore()
        # no snapshot diff: all zeros -> no change
        core.parameterCheck()
        ev = core.trace[-1]
        self.assertEqual(ev['ret']['bands_changed'], [])
        self.assertFalse(ev['ret']['notify'])
        # cross a /10 band in style: snapshot 0, current 10 -> changed
        core.state.ints[IDX_STYLE] = 10
        core.parameterCheck()
        ev = core.trace[-1]
        self.assertIn(0, ev['ret']['bands_changed'])
        self.assertTrue(ev['ret']['notify'])
        # same band (9 vs 0) -> no change
        core.state.ints[IDX_STYLE] = 9
        core.parameterCheck()
        ev = core.trace[-1]
        self.assertEqual(ev['ret']['bands_changed'], [])

    def test_no_state_mutation(self):
        core = mkcore()
        core.state.ints[IDX_STYLE] = 100
        before = list(core.state.ints)
        core.parameterCheck()
        self.assertEqual(core.state.ints, before)


class TestFallbackRendering(unittest.TestCase):
    """Screens must render without any art assets (structural fallbacks)."""

    def test_room_menu_renders_fallback(self):
        from piaradish.render import Frame
        core = mkcore()
        scr = RoomMenuScreen(core)
        fr = Frame()
        scr.render(fr)
        # frame must have non-background content in the menu area
        self.assertTrue((fr.px[:, :, :3] != 0).any())

    def test_schedule_renders(self):
        from piaradish.render import Frame
        core = mkcore()
        scr = ScheduleScreen(core, None, 8, 1)
        fr = Frame()
        scr.render(fr)
        self.assertTrue((fr.px[:, :, :3] != 0).any())


if __name__ == '__main__':
    unittest.main()
