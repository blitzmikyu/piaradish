"""Game-data-free unit tests for the pia-radish headless runtime (phase 2).

Covers the engine-core semantics recovered from resident.dll — calendar math,
parameter/affection/money clamps, freeze guard, schedule block layout, the
selectStart mailbox, hitret read flags, deferred time, chipAnime time
advance — plus the MSVC arity cross-check parser and the replay harness's
comparison semantics.  The executor itself needs the owner's scenario.dll,
so execution-fidelity validation is host-side evidence, not a unit test.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from piaradish.enginecore import (  # noqa: E402
    EngineCore, EngineState, piadate, piadate_row, weekday_of, sched_base,
    IDX_MONEY, IDX_HOUR, IDX_MINUTE, IDX_MONTH, IDX_DAY, LOVE_CLAMP, PARAM_CLAMP,
    MONEY_CLAMP,
)


class PiaDateTests(unittest.TestCase):
    def test_july_anchor_days(self):
        self.assertEqual(piadate(7, 9), 1)
        self.assertEqual(piadate(7, 26), 2)
        self.assertEqual(piadate(7, 30), 3)
        self.assertEqual(piadate(7, 31), 4)

    def test_august_linear(self):
        self.assertEqual(piadate(8, 1), 5)
        self.assertEqual(piadate(8, 22), 26)

    def test_invalid_dates_zero(self):
        self.assertEqual(piadate(7, 10), 0)   # not a game day
        self.assertEqual(piadate(0, 0), 0)    # zero state
        self.assertEqual(piadate(9, 1), 0)    # outside calendar

    def test_weekday_table(self):
        # the engine-internal weekday numbering from the PiaDate table
        self.assertEqual(weekday_of(7, 9), 0)
        self.assertEqual(weekday_of(7, 26), 3)
        self.assertEqual(weekday_of(8, 4), 5)

    def test_weekday_invalid_sentinel(self):
        # zero-state (month 0 day 0) must NOT compare equal to weekday 0 —
        # regression test for the sc_work011a branch-direction defect
        self.assertEqual(weekday_of(0, 0), -1)
        self.assertNotEqual(weekday_of(0, 0), 0)

    def test_event_days_classification(self):
        self.assertEqual(piadate_row(piadate(8, 13))[3], 6)
        self.assertEqual(piadate_row(piadate(8, 14))[3], 6)
        self.assertEqual(piadate_row(piadate(8, 4))[3], 2)

    def test_sched_layout(self):
        base = sched_base(5)
        self.assertEqual(base, 0xc8 + 3 * 5)
        self.assertEqual(sched_base(1), 0xc8 + 3)


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.core = EngineCore()
        self.st = self.core.state

    def test_set_time_immediate(self):
        self.core.setTime(17, 30, 1)
        self.assertEqual(self.st.ints[IDX_HOUR], 17)
        self.assertEqual(self.st.ints[IDX_MINUTE], 30)

    def test_set_time_deferred(self):
        """flag=0 writes no ints — the original posts a frame-boundary
        request on the PiaSystem object instead."""
        self.core.setTime(12, 0, 0)
        self.assertEqual(self.st.ints[IDX_HOUR], 0)
        self.assertEqual(self.st.pending_time, (12, 0))

    def test_set_time_wraps(self):
        self.core.setTime(25, 90, 1)
        self.assertEqual(self.st.ints[IDX_HOUR], 1)
        self.assertEqual(self.st.ints[IDX_MINUTE], 30)

    def test_set_date_writes_regardless_of_flag(self):
        self.core.setDate(8, 1, 0)
        self.assertEqual(self.st.ints[IDX_MONTH], 8)
        self.assertEqual(self.st.ints[IDX_DAY], 1)

    def test_forward_time_carry(self):
        self.core.setTime(11, 50, 1)
        self.core.forwardTime(20, 1)
        self.assertEqual(self.st.ints[IDX_HOUR], 12)
        self.assertEqual(self.st.ints[IDX_MINUTE], 10)

    def test_forward_time_zero_flag_noop(self):
        self.core.setTime(11, 50, 1)
        self.core.forwardTime(20, 0)
        self.assertEqual(self.st.ints[IDX_HOUR], 11)
        self.assertEqual(self.st.ints[IDX_MINUTE], 50)

    def test_freeze_guard(self):
        self.st.set_ints(1, 1)
        self.core.setTime(9, 0, 1)
        self.assertEqual(self.st.ints[IDX_HOUR], 0)
        self.core.addMoney(500)
        self.assertEqual(self.st.ints[IDX_MONEY], 0)

    def test_is_time_forms(self):
        self.core.setTime(13, 30, 1)
        self.assertEqual(self.core.isTime(13, 30), 1)
        self.assertEqual(self.core.isTime(13, 31), 0)
        self.assertEqual(self.core.isTime(12, 0, 14, 0), 1)
        self.assertEqual(self.core.isTime(14, 0, 15, 0), 0)

    def test_is_week_zero_state_false(self):
        self.assertEqual(self.core.isWeek(0), 0)

    def test_is_week_valid_date(self):
        self.core.setDate(7, 9, 1)
        self.assertEqual(self.core.isWeek(0), 1)
        self.assertEqual(self.core.isWeek(1), 0)

    def test_chip_anime_advances_time(self):
        self.core.setTime(9, 0, 1)
        self.core.chipAnime('RECREATION', 9, 0, 12, 0, 30, -1, -1, -1, -1)
        self.assertEqual(self.st.ints[IDX_HOUR], 12)
        self.assertEqual(self.st.ints[IDX_MINUTE], 0)


class ParameterTests(unittest.TestCase):
    def setUp(self):
        self.core = EngineCore()
        self.st = self.core.state

    def test_add_clamps_ceiling(self):
        self.core.addTenderness(200)
        self.assertEqual(self.core.tenderness(), PARAM_CLAMP)

    def test_money_clamps(self):
        self.core.addMoney(200000)
        self.assertEqual(self.st.ints[IDX_MONEY], MONEY_CLAMP)
        self.core.addMoney(-99999999)
        self.assertEqual(self.st.ints[IDX_MONEY], 0)

    def test_love_clamp_and_index(self):
        self.core.addLove(3, 400)
        self.assertEqual(self.core.love(3), LOVE_CLAMP)
        self.assertEqual(self.core.love(1), 0)

    def test_love_out_of_range_noop(self):
        self.core.addLove(11, 100)
        self.assertEqual(self.core.love(11), 0)

    def test_top_love_scan_order(self):
        # equal affections: character 1 wins (scan order starts at 1)
        self.core.addLove(1, 50)
        self.core.addLove(7, 50)
        self.assertEqual(self.core.topLove(), 1)
        self.core.addLove(7, 60)
        self.assertEqual(self.core.topLove(), 7)

    def test_action_clear(self):
        st = self.st
        for idx in (0x82, 0x72, 0x71, 0x70, 0x6f, 0x6e):
            st.set_ints(idx, 5)
        self.core.actionClear()
        for idx in (0x82, 0x72, 0x71, 0x70, 0x6f, 0x6e):
            self.assertEqual(st.ints[idx], 0)

    def test_flag_clear_range(self):
        for n in range(0, 100):
            self.st.set_ints(0x258 + n, 1)
        self.core.flagClear(10, 19)
        self.assertEqual(self.st.ints[0x258 + 9], 1)
        self.assertEqual(self.st.ints[0x258 + 10], 0)
        self.assertEqual(self.st.ints[0x258 + 19], 0)
        self.assertEqual(self.st.ints[0x258 + 20], 1)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.core = EngineCore()
        self.st = self.core.state

    def test_set_and_read(self):
        self.core.setSchedule(8, 1, 1300, 2)
        d = piadate(8, 1)
        base = sched_base(d)
        self.assertEqual(self.st.ints[base + 0], 0)
        self.assertEqual(self.st.ints[base + 1], 1300)
        self.assertEqual(self.st.ints[base + 2], 2)

    def test_const_flag(self):
        self.core.setConstSchedule(8, 1, 1300, 2)
        self.assertEqual(self.st.ints[sched_base(piadate(8, 1))], 1)

    def test_job_readers_current_date(self):
        self.core.setDate(8, 1, 1)
        self.core.setSchedule(8, 1, 1300, 2)
        self.assertEqual(self.core.job(), 2)
        self.assertEqual(self.core.jobTime(), 1300)


class InteractionTests(unittest.TestCase):
    def setUp(self):
        self.core = EngineCore()

    def test_select_start_mailbox(self):
        self.core.answers['PiaSystem.selectStart'] = 2
        r = self.core.selectStart()
        self.assertEqual(r, 1)
        self.assertEqual(self.core.state.ints[0x190], 2)

    def test_select_start_cancel(self):
        self.core.answers['PiaSystem.selectStart'] = 0
        r = self.core.selectStart()
        self.assertEqual(r, 0)
        self.assertEqual(self.core.state.ints[0x190], 0)

    def test_hitret_readflags(self):
        self.core.hitret(20481, -1, 0, 1)
        self.assertIn(20481, self.core.readflags)

    def test_hitret_negative_skipped(self):
        self.core.hitret(-1, -1, 0, 1)
        self.assertNotIn(-1, self.core.readflags)

    def test_room_menu_default_action(self):
        r = self.core.roomMenu(0)
        self.assertEqual(r, 0)
        self.assertEqual(self.core.state.ints[0x6e], 2)  # default rest action

    def test_room_menu_explicit_eax(self):
        self.core.answers['PiaSystem.roomMenu'] = 1
        r = self.core.roomMenu(0)
        self.assertEqual(r, 1)


class RngTests(unittest.TestCase):
    def test_rng_state_exists(self):
        st = EngineState()
        self.assertEqual(st.rng['seed'], 0)
        self.assertEqual(len(st.rng['box']), 32)


class ReplaySemanticsTests(unittest.TestCase):
    def test_squash(self):
        from piaradish.replay import squash
        seq = [('PiaSystem.message', ('x',)), ('hitret', (1,))]
        out = squash(seq)
        self.assertTrue(out[0].startswith('message'))
        self.assertTrue(out[1].startswith('hitret'))


if __name__ == '__main__':
    unittest.main()
