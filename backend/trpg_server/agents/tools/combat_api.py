"""Public facade over core combat helpers for ruleset and VTT plugins.

Plugins use these public entrypoints rather than reaching into private ``_``
helpers on :mod:`trpg_server.agents.tools.combat`. Each wrapper resolves
through ``combat`` at call time so existing test monkeypatches on ``combat.*``
remain effective.
"""

from __future__ import annotations

from typing import Any

from trpg_server.agents.tools import combat


def load_combat(*args: Any, **kwargs: Any):
    return combat._load_combat(*args, **kwargs)


def save_combat(*args: Any, **kwargs: Any):
    return combat._save_combat(*args, **kwargs)


def broadcast_and_run_combat_hooks(*args: Any, **kwargs: Any):
    return combat._broadcast_and_run_combat_hooks(*args, **kwargs)


def resolve_combatant(*args: Any, **kwargs: Any):
    return combat._resolve_combatant(*args, **kwargs)


def player_card(*args: Any, **kwargs: Any):
    return combat._player_card(*args, **kwargs)


def persist_player_state(*args: Any, **kwargs: Any):
    return combat._persist_player_state(*args, **kwargs)


def combat_settings(*args: Any, **kwargs: Any):
    return combat._combat_settings(*args, **kwargs)


def combat_ruleset(*args: Any, **kwargs: Any):
    return combat._combat_ruleset(*args, **kwargs)


def append_log(*args: Any, **kwargs: Any):
    return combat._append_log(*args, **kwargs)


def combat_summary_state(*args: Any, **kwargs: Any):
    return combat._combat_summary_state(*args, **kwargs)


def roll_die(*args: Any, **kwargs: Any):
    return combat._roller(*args, **kwargs)


def start_combat(*args: Any, **kwargs: Any):
    return combat.start_combat(*args, **kwargs)


def end_combat(*args: Any, **kwargs: Any):
    return combat.end_combat(*args, **kwargs)


def next_turn(*args: Any, **kwargs: Any):
    return combat.next_turn(*args, **kwargs)


def attack_combatant(*args: Any, **kwargs: Any):
    return combat.attack_combatant(*args, **kwargs)


__all__ = [
    "load_combat",
    "save_combat",
    "broadcast_and_run_combat_hooks",
    "resolve_combatant",
    "player_card",
    "persist_player_state",
    "combat_settings",
    "combat_ruleset",
    "append_log",
    "combat_summary_state",
    "roll_die",
    "start_combat",
    "end_combat",
    "next_turn",
    "attack_combatant",
]
