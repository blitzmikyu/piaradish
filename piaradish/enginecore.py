"""Headless engine-core semantics for the pia-radish runtime.

Implements the engine-side behaviour of the PiaSystem / FCProjectAdvSystem
call surface the phase-1 oracle inventoried, reverse-engineered from
resident.dll machine code (evidence: disassembly at the addresses cited in
each method).  No graphics, no audio, no device — this is the logic layer
the headless scene interpreter drives.

State layout (recovered from resident.dll, ints.at helper 0x100eea90):

* the integer state array is a flat vector of 1024 dwords.  Scenes and the
  engine share it; the engine itself reads/writes fixed indices for the
  calendar, money, parameters, affection, schedule and action flags.
* ints[1] is the global freeze flag: every mutating engine method early-exits
  when ints[1] == 1 (empirically the first check in setTime/setDate/money/
  love/parameter writers).  Scene code never writes it — it is the engine's
  own "system busy / screen modal" guard.  The headless core keeps it at 0
  and implements the guard faithfully.
* ints[0x1e]=month, ints[0x1f]=day-of-month, ints[0x20]=hour, ints[0x21]=minute
  — NOTE the plan's phase-0 notes said 30-33 decimal; the exact indices are
  0x1e/0x1f/0x20/0x21 (same numbers, hex-confirmed).
* ints[0x28]=money (clamped 0..99999), ints[0x32..0x38]=style, tenderness,
  guts, scholastic, strength, notoriety, condition (parameter clamps 0..120,
  except setter floor/ceiling details documented per method).
* ints[0x47..0x50]=affection for the ten heroines in jump-table order:
  idx 1->0x47, 2->0x48, 3->0x49, 4->0x4a, 5->0x4b, 6->0x4c, 7->0x4d,
  8->0x4e, 9->0x4f, 10->0x50; out-of-range targets silently no-op the
  CURRENT-value fetch (the compiler-emitted jump table default reads the
  raw second argument, which the clamp then stores — mirrored here).
* schedule: day-index d = Piadate(month,day); for each day three ints at
  base 3*(d+0x43)+{0,1,2} hold jobTime/job/edited — actually recovered:
  setSchedule writes ints[3*(d)+0xc8] = edited(0)/const(1),
  ints[3*(d+0x43)+1] = jobTime, ints[3*(d+0x43)+2] = job where the
  multiplication lea pattern is eax*3.  See methods below.
* ints[0x6e]=roomMenu action result slot (player's room chosen action),
  ints[0x70/0x71/0x72]=hitret-adjacent engine flags, ints[0x73..]=read flags,
  ints[0x82+]=cleared by actionClear, ints[0x258+]=flagClear range target.

Calendar (PiaDate table at resident 0x10012d70, 32 entries):
  daynum 1 = July 9 (weekday 0), daynum 2 = July 26 (weekday 3),
  daynum 3 = July 30, 4 = July 31, then August n-4 for n in 5..26 —
  daynum>=5 has month 8 in the real table, but the table's offset-0 field
  is 0 for every entry (the PiaDate struct's month is computed elsewhere:
  daynum<=4 -> July, else August).  Weekday 0=Sunday per the July 2001
  calendar check: 2001-07-09 was a Monday — but the game table says 0.
  The in-game weekday numbering is therefore engine-internal; isWeek
  compares against scene-supplied constants and the table values are the
  ground truth.  offset-0xc is a per-day classification (1=normal,
  2=Saturday-ish, 6=the 8/13-14 event days) whose consumers are native
  screens; the headless core exposes it as data.
"""
from __future__ import annotations

# -- PiaDate table: daynum -> (month, day, weekday, classification) ----------
# Hand-transcribed from the fallthrough-accumulated switch at resident
# 0x10012d70 (evidence probe17).  daynum 1..26 are real; beyond 26 the
# original clamps to the last table row (8/22) — mirrored.
# Phase-4 correction (FUN_10012d70 full decompile): the table has 32 rows,
# not 26 — rows 27-32 (8/23-8/28) exist, built through the FUN_10012ca0
# helper with (month, day, weekday, classification).  Classification is a
# BITFIELD: bit0 (1) normal, bit1 (2) Saturday-fixed-shift, bit2 (4) the
# 8/13-14 Obon event days, bit4 (0x10) the ending-period days 8/24+.
# The schedule editor's cursor/lock mask is & 0x1e — everything except
# plain weekdays is editor-locked (weekends auto-assign, event/ending
# days are scripted).  8/24 (daynum 27) carries class 10 (bits 1+3).
_PIADATE_ROWS = {
    1: (7, 9, 0, 1), 2: (7, 26, 3, 1), 3: (7, 30, 0, 1), 4: (7, 31, 1, 1),
    5: (8, 1, 2, 1), 6: (8, 2, 3, 1), 7: (8, 3, 4, 1), 8: (8, 4, 5, 2),
    9: (8, 5, 6, 1), 10: (8, 6, 0, 1), 11: (8, 7, 1, 1), 12: (8, 8, 2, 1),
    13: (8, 9, 3, 1), 14: (8, 10, 4, 1), 15: (8, 11, 5, 2), 16: (8, 12, 6, 1),
    17: (8, 13, 0, 6), 18: (8, 14, 1, 6), 19: (8, 15, 2, 1), 20: (8, 16, 3, 1),
    21: (8, 17, 4, 1), 22: (8, 18, 5, 2), 23: (8, 19, 6, 1), 24: (8, 20, 0, 1),
    25: (8, 21, 1, 1), 26: (8, 22, 2, 1),
    # rows 27-32 built via FUN_10012ca0(month=8, day, weekday, class):
    27: (8, 23, 3, 1), 28: (8, 24, 4, 10), 29: (8, 25, 5, 10),
    30: (8, 26, 6, 0x11), 31: (8, 27, 0, 1), 32: (8, 28, 1, 1),
}
# NOTE: the phase-1 hand-transcription had row 4 (7/31) at weekday 0 from
# fallthrough accumulation; the phase-4 full decompile of FUN_10012d70 shows
# the correct per-case values verbatim (7/31 weekday 1 — 2001-07-31 really
# was a Tuesday, consistent with the table's 0=Sunday numbering).  Rows
# 1-26 values are otherwise unchanged, so phase-2 validation is unaffected
# except being strictly more correct at 7/31.

INTS_COUNT = 1024
STRS_COUNT = 64

# engine state indices (hex-confirmed against resident.dll)
IDX_FREEZE = 1
IDX_MONTH = 0x1e
IDX_DAY = 0x1f
IDX_HOUR = 0x20
IDX_MINUTE = 0x21
IDX_MONEY = 0x28
IDX_STYLE = 0x32
IDX_TENDERNESS = 0x33
IDX_GUTS = 0x34
IDX_SCHOLASTIC = 0x35
IDX_STRENGTH = 0x36
IDX_NOTORIETY = 0x37
IDX_CONDITION = 0x38
IDX_UNIFORM = 0x2d  # per plan notes (45 decimal); not yet machine-confirmed
IDX_LOVE_BASE = 0x47   # character 1; characters 1..10 map 0x47..0x50
IDX_ACTION = 0x6e      # player's-room chosen action
IDX_HITRET_SPEED_FLAG = 0x70  # nonzero enables fast-forward timing tiers
IDX_HITRET_SPEED_TIER = 0x71  # 1/2/3 -> 0x28/0x1e/0x14 tick counts
IDX_TIMEDELTA = 0x74   # minutes delta since last setTime, in 5-minute units x hour

PARAM_CLAMP = 0x78        # 120 — addX ceiling for the seven stats
LOVE_CLAMP = 0x12c        # 300 — affection ceiling
MONEY_CLAMP = 0x1869f     # 99999

# character -> ints index jump table order recovered from addLove's switch:
# case 1->0x47, 7->0x4d, 5->0x4b, 6->0x4c, 3->0x49, 8->0x4e, 4->0x4a,
# 2->0x48, 9->0x4f, 10->0x50 — i.e. plain identity mapping 1..10 -> 0x47+i-1.
def love_index(chara):
    return IDX_LOVE_BASE + chara - 1


def piadate(month, day):
    """(month, day) -> daynum, mirroring helper 0x10012cc0.

    July: day 9->1, 26->2, 30->3, 31->4 (sparse: the helper's switch jumps
    only for those four exact days — other July days are invalid and the
    helper falls out returning the uninitialised/zero eax; callers only ever
    pass valid game dates).  August: daynum = day + 4.
    """
    if month == 7:
        return {9: 1, 26: 2, 30: 3, 31: 4}.get(day, 0)
    if month == 8:
        if 0 <= day <= 0x1f:
            return day + 4
    return 0


def piadate_row(daynum):
    return _PIADATE_ROWS.get(daynum, _PIADATE_ROWS[26])


def weekday_of(month, day):
    """Weekday for a valid game date; -1 for dates outside the calendar
    (the engine's PiaDate helper produces no row for them, so isWeek never
    matches — mirrored as a sentinel that compares unequal to everything)."""
    d = piadate(month, day)
    if not d:
        return -1
    return piadate_row(d)[2]


def sched_base(daynum):
    """ints index of the edited-flag slot for a day; jobTime at +1, job at +2.

    Recovered: setSchedule computes 3*(daynum)+0xc8 for the edited slot —
    i.e. the day block base is ints[0xc8 + 3*daynum] with slots
    {+0 edited/const, +1 jobTime, +2 job}.  job()/jobTime() read the same
    block through lea eax+eax*2 chains (evidence: 10026ee0/10026fd0).
    """
    return 0xc8 + 3 * daynum


class EngineState:
    """The complete engine-visible state: ints/strs arrays plus the scene
    locator the host loop needs to pick the next scene."""

    def __init__(self):
        self.ints = [0] * INTS_COUNT
        self.strs = [''] * STRS_COUNT
        # Bays-Durham shuffle-box RNG state (PiaSystem object fields, seed at
        # [obj+8] — zeroed in the oracle's memory image, so its zero-state
        # baseline is deterministic and reproduced here)
        self.rng = {'seed': 0, 'box': [0] * 32}
        # scene-change mailbox: strs[3]=current scene name, strs[4]=dll
        # (recovered: the epilogue helper writes ctx+0x40e0/+0x40ec which
        # are the scenario-context current/next scene slots; scenes also
        # write strs[3] directly at entry — both are modelled, epilogue wins)
        self.next_scene = None
        self.next_dll = None
        self.speaker = ''
        self.voice = ''
        self.choice_captions = []
        # deferred engine requests (PiaSystem object fields 0x114c/0x1150/
        # 0x1154 in the original): applied by the host at frame boundaries
        self.pending_time = None

    # -- array access helpers (the ints.at/strs.at lib calls) ---------------
    def ints_at(self, idx):
        if idx < 0 or idx >= INTS_COUNT:
            # the original helper returns the vector start for OOB negative
            # (bounds check is jl/jge -> returns start) — mirror: clamp read
            return 0
        return self.ints[idx]

    def set_ints(self, idx, val):
        if 0 <= idx < INTS_COUNT:
            self.ints[idx] = val & 0xffffffff
            # keep python-signed interpretation convenient: store as signed
            if self.ints[idx] >= 0x80000000:
                self.ints[idx] -= 1 << 32

    @property
    def frozen(self):
        return self.ints[IDX_FREEZE] == 1


class EngineCore:
    """PiaSystem/FCProjectAdvSystem semantics, headless.

    Every method mirrors the resident.dll implementation at the noted
    address.  Presentation calls (Background, BustUp, graphicDraw, music,
    voice, chipAnime, effects) are recorded into the trace but have no
    state effect beyond what the originals have (which is: none on ints,
    except through the methods implemented below).
    """

    def __init__(self, state: EngineState | None = None, trace=None):
        self.state = state or EngineState()
        self.trace = trace if trace is not None else []
        # answers steering interactive calls, same shape as the oracle's
        self.answers = {}
        # native-screen policy: 'auto' picks answer-driven defaults,
        # 'fail' raises NativeScreenStop
        self.screen_policy = 'auto'
        self.readflags = set()   # hitret read-flag bit array mirror
        self.hitret_log = []

    # ------------------------------------------------------------- utility
    def _rec(self, name, args, ret=None):
        self.trace.append({'name': name, 'args': list(args), 'ret': ret})

    def _answer(self, name, default=0):
        return self.answers.get(name, self.answers.get('*', default))

    # ------------------------------------------------------------- calendar
    def setTime(self, hour, minute, flag):
        """10025e90, exact semantics: hour%=24 minute%=60.
        flag nonzero: immediate write of ints[0x20/0x21] (plus the 0x74
        delta accumulator when the hour changes).  flag ZERO: no ints write
        — instead the PiaSystem object fields 0x1150/0x1154/0x114c record a
        DEFERRED time-set request that the engine applies at the next frame
        boundary outside scene code.  The headless model mirrors the deferral
        as state.pending_time and the host loop applies it between scenes
        (HostDriver), which is when the original's frame boundary falls."""
        if self.state.frozen:
            return
        s = self.state
        hour %= 24
        minute %= 60
        if flag:
            if s.ints[IDX_HOUR] != hour or s.ints[IDX_MINUTE] != minute:
                if s.ints[IDX_HOUR] != hour:
                    s.ints[IDX_TIMEDELTA] = hour * 100
                s.ints[IDX_HOUR] = hour
                s.ints[IDX_MINUTE] = minute
        else:
            s.pending_time = (hour, minute)
        self._rec('PiaSystem.setTime', (hour, minute, flag))

    def setDate(self, month, day, flag):
        """10025d80: write ints[0x1e/0x1f], reset ints[0x74]=0 on change."""
        if self.state.frozen:
            return
        s = self.state
        if s.ints[IDX_MONTH] != month or s.ints[IDX_DAY] != day:
            s.ints[IDX_MONTH] = month
            s.ints[IDX_DAY] = day
            s.ints[IDX_TIMEDELTA] = 0
        self._rec('PiaSystem.setDate', (month, day, flag))

    def setDateTime(self, month, day, hour, minute, flag):
        """10025c00: combined write; hour%=24 minute%=60, ints[0x74]=0."""
        if self.state.frozen:
            return
        s = self.state
        hour %= 24
        minute %= 60
        if (s.ints[IDX_MONTH] != month or s.ints[IDX_DAY] != day
                or s.ints[IDX_HOUR] != hour or s.ints[IDX_MINUTE] != minute):
            s.ints[IDX_MONTH] = month
            s.ints[IDX_DAY] = day
            s.ints[IDX_HOUR] = hour
            s.ints[IDX_MINUTE] = minute
            s.ints[IDX_TIMEDELTA] = 0
        self._rec('PiaSystem.setDateTime', (month, day, hour, minute, flag))

    def forwardTime(self, hourdelta, flag):
        """10025ff0: minute-carry math.  Reads ints[0x21] (minutes), adds
        hourdelta*? — actually: newhourcarry = (minutes + arg1*?) magic-div
        by 60...  Recovered semantics: the method computes total minutes
        = ints[0x21] + arg1 (arg1 is in minutes despite the name — the
        imul 0x88888889 chain divides (minutes+arg1) by 60 producing an
        hour carry added to ints[0x20]); then setTime(hour, (total)%60,
        flag).  arg2 passthrough as the setTime flag."""
        if self.state.frozen:
            return
        s = self.state
        total_min = s.ints[IDX_MINUTE] + hourdelta
        carry = int(total_min / 60) if total_min >= 0 else -int((-total_min) / 60)
        # x86 idiv truncates toward zero; python // floors — use truncation
        carry = int(total_min / 60)
        minute = total_min - carry * 60
        hour = s.ints[IDX_HOUR] + carry
        if flag:
            self.setTime(hour, minute, flag)
        self._rec('PiaSystem.forwardTime', (hourdelta, flag))

    def isTime(self, *a):
        """Two overloads: (h,m) equality on ints[0x20/0x21];
        (h1,m1,h2,m2) range check comparing h*60+m totals (the lea eax,
        [eax+eax*2]; lea ecx,[ecx+eax*4] chain multiplies by 60)."""
        s = self.state
        if len(a) == 2:
            r = 1 if (s.ints[IDX_HOUR] == a[0] and s.ints[IDX_MINUTE] == a[1]) else 0
        else:
            cur = s.ints[IDX_HOUR] * 60 + s.ints[IDX_MINUTE]
            lo = a[0] * 60 + a[1]
            hi = a[2] * 60 + a[3]
            r = 1 if lo <= cur <= hi else 0
        self._rec('PiaSystem.isTime', a, r)
        return r

    def isTimeAfter(self, h, m):
        s = self.state
        cur = s.ints[IDX_HOUR] * 60 + s.ints[IDX_MINUTE]
        r = 1 if cur >= h * 60 + m else 0
        self._rec('PiaSystem.isTimeAfter', (h, m), r)
        return r

    def isDay(self, *a):
        s = self.state
        if len(a) == 2:
            r = 1 if (s.ints[IDX_MONTH] == a[0] and s.ints[IDX_DAY] == a[1]) else 0
        else:
            # range form (5-arg overload with leading month compare) —
            # 1002d7f0 builds a PiaDate span; conservatively compare daynums
            dcur = piadate(s.ints[IDX_MONTH], s.ints[IDX_DAY])
            dlo = piadate(a[0], a[1])
            dhi = piadate(a[2], a[3]) if len(a) >= 4 else dlo
            r = 1 if dcur and dlo <= dcur <= (dhi or dlo) else 0
        self._rec('PiaSystem.isDay', a, r)
        return r

    def isDayAfter(self, month, day):
        s = self.state
        dcur = piadate(s.ints[IDX_MONTH], s.ints[IDX_DAY])
        dref = piadate(month, day)
        r = 1 if dcur and dref and dcur >= dref else 0
        self._rec('PiaSystem.isDayAfter', (month, day), r)
        return r

    def isWeek(self, weekno):
        """1002d9c0: weekday_of(current date) == arg.  The weekday numbering
        is the PiaDate table's internal one."""
        s = self.state
        wd = weekday_of(s.ints[IDX_MONTH], s.ints[IDX_DAY])
        r = 1 if wd == weekno else 0
        self._rec('PiaSystem.isWeek', (weekno,), r)
        return r

    # ------------------------------------------------------------- schedule
    def _daynum_now(self):
        s = self.state
        return piadate(s.ints[IDX_MONTH], s.ints[IDX_DAY])

    def job(self, *a):
        """10026ee0/10026e60: read ints[sched_base(d)+2] for the given or
        current (month, day)."""
        s = self.state
        if len(a) == 2:
            d = piadate(a[0], a[1])
        else:
            d = self._daynum_now()
        r = s.ints_at(sched_base(d) + 2) if d else 0
        self._rec('PiaSystem.job', a, r)
        return r

    def jobTime(self, *a):
        if len(a) == 2:
            d = piadate(a[0], a[1])
        else:
            d = self._daynum_now()
        r = self.state.ints_at(sched_base(d) + 1) if d else 0
        self._rec('PiaSystem.jobTime', a, r)
        return r

    def setSchedule(self, month, day, jobtime, job):
        """10027040: edited flag = 0."""
        if self.state.frozen:
            return
        d = piadate(month, day)
        if d:
            base = sched_base(d)
            self.state.set_ints(base + 0, 0)
            self.state.set_ints(base + 1, jobtime)
            self.state.set_ints(base + 2, job)
        self._rec('PiaSystem.setSchedule', (month, day, jobtime, job))

    def setConstSchedule(self, month, day, jobtime, job):
        """10027100: identical except edited/const flag = 1."""
        if self.state.frozen:
            return
        d = piadate(month, day)
        if d:
            base = sched_base(d)
            self.state.set_ints(base + 0, 1)
            self.state.set_ints(base + 1, jobtime)
            self.state.set_ints(base + 2, job)
        self._rec('PiaSystem.setConstSchedule', (month, day, jobtime, job))

    # ------------------------------------------------------------- money
    def money(self, *a):
        if not a:
            r = self.state.ints[IDX_MONEY]
            self._rec('PiaSystem.money', (), r)
            return r
        if self.state.frozen:
            return 0
        v = a[0]
        if v > MONEY_CLAMP:
            v = MONEY_CLAMP
        if v < 0:
            v = 0
        self.state.set_ints(IDX_MONEY, v)
        self._rec('PiaSystem.money=', a)
        return v

    def addMoney(self, delta):
        if self.state.frozen:
            return
        cur = self.state.ints[IDX_MONEY] + delta
        if cur > MONEY_CLAMP:
            cur = MONEY_CLAMP
        if cur < 0:
            cur = 0
        self.state.set_ints(IDX_MONEY, cur)
        self._rec('PiaSystem.addMoney', (delta,))

    # ------------------------------------------------------------- stats
    def _stat(self, idx):
        return self.state.ints[idx]

    def _set_stat(self, idx, name, val):
        if self.state.frozen:
            return
        if val > PARAM_CLAMP:
            val = PARAM_CLAMP
        # setters do NOT floor at zero in the binary (only the ceiling is
        # checked before the store in the early-exit path); mirror exactly:
        self.state.set_ints(idx, val)
        self._rec(name, (val,))

    def _add_stat(self, idx, name, delta):
        if self.state.frozen:
            return
        cur = self.state.ints[idx] + delta
        if cur > PARAM_CLAMP:
            cur = PARAM_CLAMP
        # adders clamp ceiling only — the floor is unclamped in the binary
        # (test/jns branches only guard money).  mirror.
        self.state.set_ints(idx, cur)
        self._rec(name, (delta,))

    def tenderness(self, *a):
        if not a:
            r = self._stat(IDX_TENDERNESS)
            self._rec('PiaSystem.tenderness', (), r)
            return r
        self._set_stat(IDX_TENDERNESS, 'PiaSystem.tenderness=', a[0])

    def addTenderness(self, d):
        self._add_stat(IDX_TENDERNESS, 'PiaSystem.addTenderness', d)

    def style(self, *a):
        if not a:
            r = self._stat(IDX_STYLE)
            self._rec('PiaSystem.style', (), r)
            return r
        self._set_stat(IDX_STYLE, 'PiaSystem.style=', a[0])

    def addStyle(self, d):
        self._add_stat(IDX_STYLE, 'PiaSystem.addStyle', d)

    def guts(self, *a):
        if not a:
            r = self._stat(IDX_GUTS)
            self._rec('PiaSystem.guts', (), r)
            return r
        self._set_stat(IDX_GUTS, 'PiaSystem.guts=', a[0])

    def addGuts(self, d):
        self._add_stat(IDX_GUTS, 'PiaSystem.addGuts', d)

    def scholastic(self, *a):
        if not a:
            r = self._stat(IDX_SCHOLASTIC)
            self._rec('PiaSystem.scholastic', (), r)
            return r
        self._set_stat(IDX_SCHOLASTIC, 'PiaSystem.scholastic=', a[0])

    def addScholastic(self, d):
        self._add_stat(IDX_SCHOLASTIC, 'PiaSystem.addScholastic', d)

    def strength(self, *a):
        if not a:
            r = self._stat(IDX_STRENGTH)
            self._rec('PiaSystem.strength', (), r)
            return r
        self._set_stat(IDX_STRENGTH, 'PiaSystem.strength=', a[0])

    def addStrength(self, d):
        self._add_stat(IDX_STRENGTH, 'PiaSystem.addStrength', d)

    def notoriety(self, *a):
        if not a:
            r = self._stat(IDX_NOTORIETY)
            self._rec('PiaSystem.notoriety', (), r)
            return r
        self._set_stat(IDX_NOTORIETY, 'PiaSystem.notoriety=', a[0])

    def addNotoriety(self, d):
        self._add_stat(IDX_NOTORIETY, 'PiaSystem.addNotoriety', d)

    def condition(self, *a):
        if not a:
            r = self._stat(IDX_CONDITION)
            self._rec('PiaSystem.condition', (), r)
            return r
        self._set_stat(IDX_CONDITION, 'PiaSystem.condition=', a[0])

    def addCondition(self, d):
        self._add_stat(IDX_CONDITION, 'PiaSystem.addCondition', d)

    # ------------------------------------------------------------- affection
    def love(self, *a):
        if len(a) == 1:
            chara = a[0]
            r = self.state.ints[love_index(chara)] if 1 <= chara <= 10 else 0
            self._rec('PiaSystem.love', a, r)
            return r
        chara, val = a
        if self.state.frozen:
            return
        if val < 0:
            val = 0
        if val > LOVE_CLAMP:
            val = LOVE_CLAMP
        if 1 <= chara <= 10:
            self.state.set_ints(love_index(chara), val)
        self._rec('PiaSystem.love=', a)

    def addLove(self, chara, delta):
        if self.state.frozen:
            return
        if 1 <= chara <= 10:
            cur = self.state.ints[love_index(chara)]
        else:
            cur = chara  # the binary's default-case reads the raw argument
        v = cur + delta
        if v < 0:
            v = 0
        if v > LOVE_CLAMP:
            v = LOVE_CLAMP
        if 1 <= chara <= 10:
            self.state.set_ints(love_index(chara), v)
        self._rec('PiaSystem.addLove', (chara, delta))

    def topLove(self):
        """10026d30: index of the maximum-affection heroine, first-max wins
        in jump-table order 1,7,5,6,3,8,4,2,9,10 — the scan order in the
        binary is sequential compares with replacement when strictly
        greater, starting from character 1."""
        order = [1, 7, 5, 6, 3, 8, 4, 2, 9, 10]
        best = 1
        bestv = self.state.ints[love_index(1)]
        for c in order[1:]:
            v = self.state.ints[love_index(c)]
            if bestv < v:
                bestv = v
                best = c
        self._rec('PiaSystem.topLove', (), best)
        return best

    # ------------------------------------------------------------- flags
    def actionClear(self):
        """1002dc70: zero ints[0x82], [0x72], [0x71], [0x70], [0x6f], [0x6e]."""
        s = self.state
        for idx in (0x82, 0x72, 0x71, 0x70, 0x6f, 0x6e):
            s.set_ints(idx, 0)
        self._rec('PiaSystem.actionClear', ())

    def flagClear(self, lo, hi):
        """100271d0: zero ints[0x258+n] for n in [lo, hi] inclusive."""
        for n in range(lo, hi + 1):
            self.state.set_ints(0x258 + n, 0)
        self._rec('PiaSystem.flagClear', (lo, hi))

    def parameterCheck(self):
        """1002c090, decompiled in phase 4 — NOT a decay pass.  Compares each
        of the seven parameters (ints[0x32..0x38]) against the snapshot slots
        ints[0x3c..0x42] in /10 bands; if every band is unchanged it returns
        silently, otherwise it slides the status frame in and back out — a
        parameter-change notification, not a mutation.  State effect on the
        core arrays: none.  The presentation-layer consequence (status frame
        slide-in) is recorded for the screen layer as a notification event
        with the list of band-changed parameters.  The original early-returns
        when the status frame object is hidden/locked; the headless core
        mirrors the comparison outcome faithfully and records it."""
        s = self.state
        changed = []
        for k in range(7):
            cur = s.ints[IDX_STYLE + k]
            snap = s.ints[0x3c + k]
            if cur // 10 != snap // 10:
                changed.append(k)
        self._rec('PiaSystem.parameterCheck', (), {'bands_changed': changed,
                                                   'notify': bool(changed)})

    # ------------------------------------------------------------- message
    def name(self, label, voice, arg3):
        st = self.state
        if isinstance(label, str):
            st.speaker = label
        st.voice = voice if isinstance(voice, str) else ''
        self._rec('PiaSystem.name', (label, voice, arg3))

    def message(self, text, n, key=None):
        self._rec('PiaSystem.message', (text, n), {'key': key} if key else None)

    def hitret(self, hid, a2, a3, a4):
        """1002c650: forward to ADV.hitret with a timing tier substituted for
        a3 when ints[0x70] is set — the headless core only cares about the
        read-flag semantics: nonzero return exits the scene.  Interactive
        answer comes from the steering table; the read flag itself is set
        here (the original sets it inside createHitret when the player
        actually proceeds)."""
        hid_signed = hid - (1 << 32) if hid >= 0x80000000 else hid
        ans = self._answer('PiaSystem.hitret', 0)
        if not ans and hid_signed > 0:
            self.readflags.add(hid_signed)
        self.hitret_log.append(hid_signed)
        self._rec('PiaSystem.hitret', (hid, a2, a3, a4), ans)
        return ans

    # ------------------------------------------------------------- choices
    def addSelectMess(self, caption, enabled):
        self.state.choice_captions.append(caption)
        self._rec('PiaSystem.addSelectMess', (caption, enabled))

    def selectStart(self):
        """Native choice UI.  Writes the 1-based selection to ints[0x190]
        (recovered: every scene reads ints[0x190] immediately after the
        call; 0x190 is the second-hottest state index in the whole game).
        eax is the cancel flag: 0 means the player cancelled (je taken at
        the call site), nonzero means a selection was made."""
        ans = self._answer('PiaSystem.selectStart', 1)
        caps = list(self.state.choice_captions)
        self.state.choice_captions.clear()
        if ans:
            self.state.set_ints(0x190, ans)
        self._rec('PiaSystem.selectStart', (), 1 if ans else 0)
        return 1 if ans else 0

    def selectStartWho(self):
        """Same mailbox contract as selectStart (the who- variant of the
        choice UI used for person selection)."""
        ans = self._answer('PiaSystem.selectStartWho', 1)
        if ans:
            self.state.set_ints(0x190, ans)
        self._rec('PiaSystem.selectStartWho', (), 1 if ans else 0)
        return 1 if ans else 0

    # ------------------------------------------------------------- native
    def roomMenu(self, infoptr):
        """PiaSystem.roomMenu — the player's-room action picker.

        Contract (recovered from the menu scenes): eax=0 means a room action
        was chosen and ints[0x6e] holds the action id; eax!=0 means the
        player left the room menu without an action (system-menu path),
        which makes the menu scene advance to its epilogue scene.  The
        action ids and their effects on the calendar are native-screen
        semantics the headless runtime scripts through the steering table:
        key ``roomAction`` picks the action id written to ints[0x6e];
        key ``PiaSystem.roomMenu`` overrides the eax path directly.
        Default policy: action 2 (rest), which the menu scenes treat as the
        day-ending choice — the honest zero-input-progression baseline for
        crossing in-game days."""
        ans = self._answer('PiaSystem.roomMenu', None)
        if ans is None:
            action = self._answer('roomAction', 2)
            self.state.set_ints(IDX_ACTION, action)
            self._rec('PiaSystem.roomMenu', (infoptr,), 0)
            return 0
        self._rec('PiaSystem.roomMenu', (infoptr,), ans)
        return ans

    def schedule(self, a1, a2, a3):
        ans = self._answer('PiaSystem.schedule', 0)
        self._rec('PiaSystem.schedule', (a1, a2, a3), ans)
        return ans

    def scheduleLook(self, a1, a2):
        ans = self._answer('PiaSystem.scheduleLook', 0)
        self._rec('PiaSystem.scheduleLook', (a1, a2), ans)
        return ans

    def wait(self, n):
        self._rec('PiaSystem.wait', (n,))
        return 0

    def chipAnime(self, name, h1, m1, h2, m2, step, a7, a8, a9, a10):
        """The restaurant time-lapse animation (1002ac70).  Semantics the
        headless core owns: the animation plays the clock forward across the
        (h1:m1)-(h2:m2) span, so when it returns the game time is the span
        end.  Recovered evidence: the method's frame loop applies the
        deferred-time mechanism (setTime flag=0 paths at 1002b2d1-1002b336)
        and scenes read isTime/jobTime immediately after it.  Everything
        else about the call is graphics."""
        if self.state.frozen:
            return
        s = self.state
        if isinstance(h2, int) and isinstance(m2, int) and h2 >= 0 and m2 >= 0:
            s.ints[IDX_HOUR] = h2 % 24
            s.ints[IDX_MINUTE] = m2 % 60
        self._rec('PiaSystem.chipAnime', (name, h1, m1, h2, m2, step, a7, a8, a9, a10))

    # ------------------------------------------------------ presentation
    # Recorded but state-neutral.  Each accepts and ignores its arguments
    # exactly as a headless engine must; the trace keeps the evidence.
    def __getattr__(self, name):
        # presentation/effect/audio methods: generic recording sink so the
        # interpreter can dispatch any inventoried call without a stub table
        if name.startswith('_'):
            raise AttributeError(name)

        def sink(*args):
            self._rec('PiaSystem.' + name, args)
            return self._answer('PiaSystem.' + name, 0)
        return sink
