"""The backend-agnostic host driver of the unified pia-radish engine.

This is the engine-side host layer: it owns the unit chain loop and the
frame boundary, and it is intentionally identical in shape across
generations.  Backends execute units; the host decides which unit runs
next by reading the chain mailbox the execution wrote into the shared
core state (``next_scene``/``next_dll`` — the names mirror the scenedll
generation's epilogue helper and are generic in meaning: next unit /
next module).

What the host owns regardless of backend:

* the frame boundary: deferred engine requests (``pending_time``) are
  applied between units, exactly where the original engines apply their
  object-field pending updates outside script execution;
* chain termination rules: missing unit, foreign module, self-loop after
  abnormal exit, and the runaway cap;
* the chain metadata shape (scene/exit/day/time) that evidence harnesses
  consume.

What backends own: everything inside :meth:`ExecutionBackend.run_unit`.
"""
from __future__ import annotations

from .backend import ExecutionBackend


class ChainHost:
    """Drive a backend unit-to-unit following the chain mailbox.

    Mirrors the original host executables: run the current unit, read the
    next-unit name the unit wrote, repeat.  Native screens are stubbed per
    the lane policy (see runtime/piaradish/README): they return scripted
    answers through the core's steering table.
    """

    def __init__(self, backend: ExecutionBackend):
        self.backend = backend
        self.core = backend.core
        self.max_scenes = 400

    def run(self, start_scene, answers=None):
        core = self.core
        backend = self.backend
        if answers:
            core.answers.update(answers)
        chain = []
        scene = start_scene
        for i in range(self.max_scenes):
            if not backend.has_unit(scene):
                chain.append({'scene': scene, 'error': 'missing-export'})
                break
            core.state.next_scene = None
            meta = backend.run_unit(scene)
            # frame boundary: apply deferred engine requests, exactly where
            # the original applies the engine-object pending updates
            if core.state.pending_time:
                core.state.ints[0x20], core.state.ints[0x21] = core.state.pending_time
                core.state.pending_time = None
                meta['pending_applied'] = True
            meta['day'] = (core.state.ints[0x1e], core.state.ints[0x1f])
            meta['time'] = (core.state.ints[0x20], core.state.ints[0x21])
            chain.append(meta)
            nxt = core.state.next_scene
            if not nxt:
                break
            # self-loop guard: a unit chaining into itself only continues
            # when it ended normally — the normal-exit vocabulary is
            # backend-owned ('ret' scenedll, 'end-op' mesvm), so the host
            # treats every exit that is not an error/honest-stop as normal.
            if nxt == scene and meta['exit'].startswith(('unimplemented', 'jump-oob', 'max-ops')):
                break
            scene = nxt
            err = backend.chain_error(scene, core.state.next_dll)
            if err:
                chain.append({'scene': scene, 'error': err})
                break
        return chain
