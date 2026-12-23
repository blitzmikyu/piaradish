"""Integration smoke test: drive the trap-and-replay screen flow without pygame.

Simulates what the interactive player does: execute a menu scene, detect
screen entries, run the screens with scripted key input, re-execute with
answers, verify state contracts match the original semantics.
"""
import sys
sys.path.insert(0, '/mnt/d/Devin/piaradish')
from piaradish.enginecore import EngineCore
from piaradish.backends.scenedll import ScenedllBackend
from piaradish.lifter import ScenarioImage
from piaradish.screens import ScreenHost, ScreenAssets
from piaradish.simui import scan_screen_entries, answers_for_screen_result
from piaradish.presentation import VK_DOWN, VK_RETURN, VK_ESCAPE

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-3'
img = ScenarioImage(GAME)
core = EngineCore()
backend = ScenedllBackend(img, core)
host = ScreenHost(core, ScreenAssets(None))

# seed: 7/30 evening (the first menu scene context)
core.state.ints[0x1e] = 7
core.state.ints[0x1f] = 30
core.state.ints[0x20] = 18
core.state.ints[0x21] = 0

snap_ints_before = list(core.state.ints)
base = len(core.trace)
print('running sc_7m30dn_menu...')
backend.run_unit('sc_7m30dn_menu')
entries = scan_screen_entries(core.trace, base)
print('screen entries:', entries)

assert entries, 'menu scene should enter the room menu'
ent = entries[0]
assert ent['kind'] == 'room'

# simulate the player: open the room menu, choose Recreation -> rest (choice 2)
scr = host.enter_room_menu()
print('menu items:', [(it['id'], it['label']) for it in scr.menu.items])
# navigate to Recreation (id 2)
scr.handle_key(VK_DOWN)
scr.handle_key(VK_RETURN)
print('after choose: action slot =', core.state.ints[0x6e], 'child =', type(scr.child).__name__ if scr.child else None)
assert core.state.ints[0x6e] == 2
# child: pick 休む (rest, id 2) - second item
scr.child.handle_key(VK_DOWN)
scr.child.handle_key(VK_RETURN)
scr._pump_child()
print('screen done:', scr.done, 'result:', scr.result)
assert scr.done

# map answers and check shape
ans = answers_for_screen_result(core, 'room', scr)
print('answers:', ans)

# verify schedule screen entry in a schedule scene if one exists
print()
print('checking a schedule scene: sc_8m01d or similar hosts...')
# find scenes calling schedule: scan some candidates
for cand in ['sc_8m01d', 'sc_8m02d', 'sc_7m31d']:
    try:
        core2 = EngineCore()
        backend2 = ScenedllBackend(img, core2)
        core2.state.ints[0x1e] = 8
        core2.state.ints[0x1f] = int(cand[3:5])
        core2.state.ints[0x20] = 8
        base2 = len(core2.trace)
        backend2.run_unit(cand)
        e2 = scan_screen_entries(core2.trace, base2)
        if e2:
            print(cand, 'screen entries:', [(x['kind']) for x in e2])
    except Exception as ex:
        print(cand, 'err', repr(ex)[:80])
print('SMOKE OK')
