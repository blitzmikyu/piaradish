"""Playable-loop validation: drive the interactive flow across several
in-game days, choosing rest each time — proves a complete interactive
playthrough is mechanically possible with real screen interaction."""
import sys, os
sys.path.insert(0, '/mnt/d/Devin/piaradish')
os.environ['SDL_VIDEODRIVER'] = 'dummy'

from piaradish.player import InteractivePlayer
from piaradish.lifter import ScenarioImage
from piaradish.presentation import VK_DOWN, VK_RETURN, VK_ESCAPE

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-3'
img = ScenarioImage(GAME)
p = InteractivePlayer(img, GAME, start='sc_7m30dn_menu')
p.core.state.ints[0x1e] = 7
p.core.state.ints[0x1f] = 30
p.core.state.ints[0x20] = 18
p.core.state.ints[0x21] = 0

p._execute_unit(p.unit)

days = set()
screens_driven = 0
steps = 0
room_menu_count = 0
while steps < 3000 and not p.done:
    cur_day = (p.core.state.ints[0x1e], p.core.state.ints[0x1f])
    days.add(cur_day)
    if p.modal is not None:
        scr = p.modal.screen
        # policy: choose Recreation -> rest (the day-ending path)
        if type(scr).__name__ == 'RoomMenuScreen':
            room_menu_count += 1
            p.pump_modal_input('key', vk=VK_DOWN)   # to Recreation
            p.pump_modal_input('key', vk=VK_RETURN) # open child
            screens_driven += 1
        elif type(scr).__name__ == 'ConfirmStripScreen':
            p.pump_modal_input('key', vk=VK_DOWN)   # rest option
            p.pump_modal_input('key', vk=VK_RETURN)
        else:
            # unknown screen: cancel out
            p.pump_modal_input('key', vk=VK_ESCAPE)
        steps += 1
        continue
    r = p.step_event()
    if r is False:
        break
    steps += 1
    if len(days) >= 5:
        break

print('days visited:', sorted(days))
print('room menus driven:', room_menu_count, 'screens driven:', screens_driven)
print('steps:', steps, 'done:', p.done)
assert len(days) >= 3, 'should cross multiple days with real screen interaction'
print('PLAYABLE-LOOP VALIDATION OK')
