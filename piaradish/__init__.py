"""pia-radish tooling: lifter, x86 oracle, differential validation, text export.

Pia Carrot e Youkoso!! 3 (Cocktail Soft 2001/2003) has no script bytecode:
each scene is a compiled x86 C++ function exported by name from scenario.dll,
calling an engine API implemented in resident.dll.  This package lifts those
functions to a portable op list, validates the lifting behaviourally by
running the original machine code in a Unicorn CPU emulator with every engine
call intercepted, and exports the complete Japanese script with stable
translation IDs.

Game data never enters the repository: every entry point takes the path to
the user's own extracted game tree.  See docs/pia-carrot-engine-plan.md.
"""
