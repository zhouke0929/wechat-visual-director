"""A theme switch changes appearance, not the author's editorial decisions."""
from copy import deepcopy


# The visual properties written by apply_visual_system. Restore the saved kit
# (including its exact art direction), not today's catalog defaults or an old plan.
_THEME_FIELDS = (
    "visual_system", "style_mode", "configuration", "image_art_direction", "visual_system_metadata",
    "plan_name", "summary", "difference_from_recent", "structural_differences",
)


def undo_theme_appearance(current: dict, before: dict, applied: dict, manually_edited: set[str]) -> dict:
    revised = deepcopy(current)
    for key in _THEME_FIELDS:
        if key in before:
            revised[key] = deepcopy(before[key])
        else:
            revised.pop(key, None)

    variants_before = {s["slot_id"]: s for s in before.get("slots", [])}
    variants_applied = {s["slot_id"]: s for s in applied.get("slots", [])}
    for slot in revised.get("slots", []):
        key = slot["slot_id"]
        old, switched = variants_before.get(key), variants_applied.get(key)
        if (key in manually_edited or not old or not switched
                or old["component_type"] != slot["component_type"]
                or slot["variant"] != switched["variant"]):
            continue
        slot["variant"] = old["variant"]
        evidence = slot.get("history_evidence", {})
        if "selected_variant" in old.get("history_evidence", {}):
            evidence["selected_variant"] = old["history_evidence"]["selected_variant"]
        else:
            evidence.pop("selected_variant", None)
    return revised


def legacy_theme_stack(plan: dict, actions: dict[int, dict]) -> list[int]:
    """Project only switches still on the active branch of an old mixed undo stack."""
    backwards = []
    theme = plan.get("visual_system") or plan.get("style_mode")
    for before in reversed(plan.get("undo_stack", [])):
        action = actions.get(before + 1)
        if not action:
            continue  # includes cover edits, component changes and renderer refreshes
        if action["event_type"] == "plan_revision_restored":
            break  # an explicit whole-plan restore starts a new theme-history branch
        previous = action.get("from_visual_system")
        if action.get("to_visual_system") != theme:
            break  # never resurrect a switch from a discarded branch
        if previous and previous != theme:
            backwards.append(before)
            theme = previous
    return list(reversed(backwards))
