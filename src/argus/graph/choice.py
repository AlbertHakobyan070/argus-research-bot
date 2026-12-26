"""The reader's choice of sources: what a source is known by, and what goes with one that is left out.

``left_out`` in the state holds the keys of the sources the reader unticked. Before the research that is all there is to
it: they are not read. One that was read has notes, entries and sections resting on it: ``set_aside`` takes its note to
``evidence_out``, from where a tick given back returns it, and marks the content step to go over the rest once more.
``fetched`` is never touched: ``[n]`` is a place in it."""
from __future__ import annotations

import hashlib

from .content import RECHOSEN, _gaps
from .research import _source_key, compute_coverage
from .state import ResearchBrief


def key(src: dict) -> str:
    """What a search hit, an added source or a page that was read is known by (``_source_key``); a malformed address as given."""
    try:
        return _source_key(src)
    except ValueError:
        return src.get("url") or ""


def short(source_key: str) -> str:
    """A key as a chat button or a page carries it."""
    return hashlib.blake2s(source_key.encode(), digest_size=4).hexdigest()


def left_ids(state) -> set[int]:
    """The ``[n]`` of the sources that were read and are left out."""
    left = set(state.get("left_out") or [])
    return {i for i, item in enumerate(state.get("fetched") or [], start=1) if key(item) in left}


def set_aside(state) -> dict:
    """What has to change in the state for ``left_out`` to hold in the evidence; ``{}`` when it holds already."""
    left, before = left_ids(state), state.get("evidence_out") or []
    notes = sorted([*(state.get("evidence") or []), *before], key=lambda n: int(n["source_id"]))
    out = [n for n in notes if int(n["source_id"]) in left]
    if {int(n["source_id"]) for n in out} == {int(n["source_id"]) for n in before}:
        return {}
    kept = [n for n in notes if int(n["source_id"]) not in left]
    content = dict(state.get("content") or {})
    if "entries" in content:
        content.update(entries=[e for e in content["entries"] if not left & {x["source_id"] for x in e["evidence"]}],
                       samples=[s for s in content.get("samples") or [] if s["source_id"] not in left],
                       rejected=[], seen=0)             # every line is read again: another one may fill the place
        content["gaps"] = _gaps(content) if content["block"] else []
    return {"evidence": kept, "evidence_out": out, "content": {**content, RECHOSEN: True},
            "coverage": compute_coverage(ResearchBrief.model_validate(state.get("brief") or {}), kept)}


__all__ = ["key", "short", "left_ids", "set_aside"]
