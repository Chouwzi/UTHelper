"""Flet 0.86.x incremental-diff safety helpers for reusable control subtrees.

In Flet 0.86.x, ``ObjectPatch`` / ``DiffBuilder._compare_dataclasses`` processes
``Prop``-backed dataclass fields (such as ``AnimatedSwitcher.content`` or
``Container.content``) inside the ``if dirty:`` loop, emits ``Replace`` with the
full serialized target subtree, and writes ``prev_classes[field] = target``
before running the subsequent ``for field, old in prev_classes.items():`` loop.
When ``target`` was previously mounted, detached, and mutated while hidden
(e.g. resizing wide <-> narrow or refreshing Dashboard cards while on another
tab), the second loop diffs ``target`` in place against stale ``__prev_lists`` /
``__prev_dicts`` / ``__prev_classes`` snapshots and emits duplicate ``Add`` or
out-of-range ``Remove`` ops on top of the ``Replace`` op.

Clearing stale diff snapshots on ``target`` right before swapping it back in
prevents phantom second-pass ops while letting msgpack serialization populate
fresh snapshots for all subsequent incremental updates.
"""

from __future__ import annotations

import dataclasses
from typing import Any


def reset_flet_subtree_diff_state(root: Any) -> None:
    """Clear stale Flet diff snapshots/dirty flags on a detached control subtree."""
    if root is None:
        return
    stack: list[Any] = [root]
    visited: set[int] = set()
    while stack:
        node = stack.pop()
        if node is None:
            continue
        node_id = id(node)
        if node_id in visited:
            continue
        visited.add(node_id)

        if dataclasses.is_dataclass(node):
            node_dict = getattr(node, "__dict__", None)
            if isinstance(node_dict, dict):
                node_dict.pop("__prev_lists", None)
                node_dict.pop("__prev_dicts", None)
                node_dict.pop("__prev_classes", None)
                dirty = node_dict.get("_dirty")
                if isinstance(dirty, dict):
                    dirty.clear()
                changes = node_dict.get("__changes")
                if isinstance(changes, dict):
                    changes.clear()
            for field in dataclasses.fields(node):
                if field.metadata.get("skip", False) or field.name == "_parent":
                    continue
                val = getattr(node, field.name, None)
                if isinstance(val, (list, tuple, dict)) or dataclasses.is_dataclass(val):
                    stack.append(val)
        elif isinstance(node, (list, tuple)):
            for item in node:
                if isinstance(item, (list, tuple, dict)) or dataclasses.is_dataclass(item):
                    stack.append(item)
        elif isinstance(node, dict):
            for item in node.values():
                if isinstance(item, (list, tuple, dict)) or dataclasses.is_dataclass(item):
                    stack.append(item)


def set_switcher_content(switcher: Any, target: Any) -> None:
    """Safely swap ``switcher.content = target`` without Flet 0.86.x double-diffing.

    Only resets ``target``'s diff snapshots when Flutter currently holds a
    *different* control mounted in ``switcher`` (so Flet is guaranteed to emit a
    full ``Replace`` for ``target``). If ``target`` is already mounted, leaves
    its incremental snapshots intact so in-place diffs flush normally.
    """
    if switcher is None or target is None:
        return
    if getattr(switcher, "content", None) is target:
        return
    node_dict = getattr(switcher, "__dict__", None)
    prev_classes = node_dict.get("__prev_classes") if isinstance(node_dict, dict) else None
    mounted_content = (
        prev_classes.get("content") if isinstance(prev_classes, dict) else None
    )
    if mounted_content is not None and mounted_content is not target:
        reset_flet_subtree_diff_state(target)
    switcher.content = target
