#!/usr/bin/env python3
"""Validate Sachin Language World data files (stdlib only).

Checks:
  1. data/sources.json      - required fields, status/language enums, unique ids.
  2. data/packs/*.json      - per-language starter packs: vocab >= 40,
                              grammar >= 6, readings >= 2, unique item ids,
                              quiz answer index in range, per-option
                              explanations length == options length,
                              provenance present (pack-level or per item)
                              with ai_assisted / human_reviewed, and item
                              levels within the pack's declared levels.
                              Missing packs produce a WARNING, not a failure
                              (packs may still be in progress); a pack that
                              exists but is invalid FAILS.
  3. data/imported/*.json   - if present: entries is an array, a declared
                              count field (if any) matches len(entries),
                              licence present (file-level or in manifest).
                              manifest.json itself is checked for parseability
                              and, where it declares counts, consistency is
                              reported as a warning only (its schema is owned
                              by the import workers).

Pack schema (canonical; common aliases accepted so the checker stays useful
while packs are being authored):
  {
    "language": "ja",                 // or "code" / "lang"; else filename stem
    "levels": ["N5", "N4", ...],      // declared levels for this pack
    "provenance": {"ai_assisted": true, "human_reviewed": false, ...},
    "vocab":    [ {"id": ..., "level": ..., ...}, ... ],   // alias: vocabulary
    "grammar":  [ {"id": ..., "level": ..., "exercise": {...}}, ... ],
    "readings": [ {"id": ..., "level": ..., "questions": [...]}, ... ]
  }
Quiz items (anywhere nested) are recognised by an options/choices list plus
an answer field (answer / answer_index / correct_index / correct). When an
explanations list is present (explanations / option_explanations) its length
must equal the number of options; a quiz item with options but no
explanations list is a warning, not an error.

Usage:  python3 scripts/validate_data.py [repo-root]
Exit:   0 = no errors (warnings allowed), 1 = errors found.
"""

import json
import sys
from pathlib import Path

STATUSES = {"documented-only", "reference-only", "excluded", "imported"}
LANGUAGES = {"ja", "zh", "de", "es", "fr", "it", "multi"}
SOURCE_FIELDS = ("id", "name", "language", "url", "license", "status", "use", "notes")
VOCAB_KEYS = ("vocab", "vocabulary", "words")
GRAMMAR_KEYS = ("grammar", "grammar_points", "grammarPoints")
READING_KEYS = ("readings", "reading", "texts", "stories")
MIN_VOCAB, MIN_GRAMMAR, MIN_READINGS = 40, 6, 2

errors: list[str] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        err(f"{path.name}: invalid JSON ({exc})")
        return None


def first_list(pack: dict, keys) -> list:
    for key in keys:
        value = pack.get(key)
        if isinstance(value, list):
            return value
    return []


# ---------------------------------------------------------------- sources
def validate_sources(root: Path) -> None:
    path = root / "data" / "sources.json"
    if not path.exists():
        err("data/sources.json: missing")
        return
    data = load_json(path)
    if data is None:
        return
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, list) or not sources:
        err("data/sources.json: 'sources' must be a non-empty array")
        return
    if not data.get("generated"):
        warn("data/sources.json: no 'generated' date")
    seen: set[str] = set()
    by_status: dict[str, int] = {}
    for i, src in enumerate(sources):
        where = f"sources[{i}]"
        if not isinstance(src, dict):
            err(f"{where}: not an object")
            continue
        sid = src.get("id", where)
        for field in SOURCE_FIELDS:
            if not src.get(field):
                err(f"source {sid}: missing/empty field '{field}'")
        if src.get("id") in seen:
            err(f"source {sid}: duplicate id")
        seen.add(src.get("id"))
        if src.get("status") not in STATUSES:
            err(f"source {sid}: status {src.get('status')!r} not in {sorted(STATUSES)}")
        else:
            by_status[src["status"]] = by_status.get(src["status"], 0) + 1
        if src.get("language") not in LANGUAGES:
            err(f"source {sid}: language {src.get('language')!r} not in {sorted(LANGUAGES)}")
        url = src.get("url", "")
        if url and not url.startswith("https://"):
            err(f"source {sid}: url must start with https:// ({url})")
    print(f"sources.json: {len(sources)} sources "
          + ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())))


# ------------------------------------------------------------------ packs
def check_quiz(node, where: str) -> None:
    """Recursively check any nested quiz-shaped dict."""
    if isinstance(node, dict):
        options = node.get("options") or node.get("choices")
        if isinstance(options, list) and options:
            answer = None
            for key in ("answer_index", "correct_index", "answer", "correct"):
                if key in node:
                    answer = node[key]
                    break
            if isinstance(answer, bool) or answer is None:
                warn(f"{where}: options present but no numeric answer index")
            elif isinstance(answer, int):
                if not 0 <= answer < len(options):
                    err(f"{where}: answer index {answer} out of range "
                        f"for {len(options)} options")
            elif isinstance(answer, str):
                if answer not in options:
                    warn(f"{where}: answer text not among options")
            explanations = node.get("explanations") or node.get("option_explanations")
            if explanations is None:
                warn(f"{where}: quiz item has no per-option explanations")
            elif not isinstance(explanations, list) or len(explanations) != len(options):
                err(f"{where}: explanations length "
                    f"{len(explanations) if isinstance(explanations, list) else 'n/a'} "
                    f"!= options length {len(options)}")
        for value in node.values():
            check_quiz(value, where)
    elif isinstance(node, list):
        for value in node:
            check_quiz(value, where)


def provenance_ok(prov) -> bool:
    return (isinstance(prov, dict)
            and isinstance(prov.get("ai_assisted"), bool)
            and "human_reviewed" in prov)


def validate_pack(path: Path) -> dict:
    pack = load_json(path)
    row = {"language": path.stem, "vocab": 0, "grammar": 0, "readings": 0}
    if pack is None:
        return row
    if not isinstance(pack, dict):
        err(f"{path.name}: top level must be an object")
        return row
    lang = pack.get("language") or pack.get("code") or pack.get("lang") or path.stem
    row["language"] = lang
    vocab = first_list(pack, VOCAB_KEYS)
    grammar = first_list(pack, GRAMMAR_KEYS)
    readings = first_list(pack, READING_KEYS)
    row.update(vocab=len(vocab), grammar=len(grammar), readings=len(readings))
    if len(vocab) < MIN_VOCAB:
        err(f"{path.name} ({lang}): vocab {len(vocab)} < {MIN_VOCAB}")
    if len(grammar) < MIN_GRAMMAR:
        err(f"{path.name} ({lang}): grammar {len(grammar)} < {MIN_GRAMMAR}")
    if len(readings) < MIN_READINGS:
        err(f"{path.name} ({lang}): readings {len(readings)} < {MIN_READINGS}")

    levels = pack.get("levels")
    if not isinstance(levels, list) or not levels:
        warn(f"{path.name} ({lang}): no declared 'levels' list; "
             "level membership not checked")
        levels = None
    pack_prov_ok = provenance_ok(pack.get("provenance"))
    if not pack_prov_ok and pack.get("provenance") is not None:
        err(f"{path.name} ({lang}): pack provenance must include boolean "
            "ai_assisted and human_reviewed")

    seen_ids: set[str] = set()
    for section, items in (("vocab", vocab), ("grammar", grammar),
                           ("readings", readings)):
        for i, item in enumerate(items):
            where = f"{path.name}:{section}[{i}]"
            if not isinstance(item, dict):
                err(f"{where}: not an object")
                continue
            iid = item.get("id")
            if not iid:
                err(f"{where}: missing id")
            elif iid in seen_ids:
                err(f"{where}: duplicate id {iid!r}")
            else:
                seen_ids.add(iid)
            if levels is not None and item.get("level") is not None \
                    and item["level"] not in levels:
                err(f"{where} ({iid}): level {item['level']!r} not in pack "
                    f"levels {levels}")
            if not pack_prov_ok and not provenance_ok(item.get("provenance")):
                err(f"{where} ({iid}): no provenance with ai_assisted/"
                    "human_reviewed (pack-level or per-item)")
            check_quiz(item, f"{where} ({iid})")
    return row


def validate_packs(root: Path) -> None:
    packs_dir = root / "data" / "packs"
    files = sorted(packs_dir.glob("*.json")) if packs_dir.is_dir() else []
    if not files:
        warn("data/packs/: no pack files yet (packs may be in progress) — "
             "starter-pack checks skipped")
        print("packs: none found yet (warning only)")
        return
    rows = [validate_pack(f) for f in files]
    print("\nStarter packs:")
    print(f"  {'language':<10} {'vocab':>6} {'grammar':>8} {'readings':>9}")
    for r in rows:
        print(f"  {str(r['language']):<10} {r['vocab']:>6} "
              f"{r['grammar']:>8} {r['readings']:>9}")
    present = {str(r["language"]) for r in rows}
    for lang in ("ja", "zh", "de", "es", "fr", "it"):
        if lang not in present:
            warn(f"data/packs/: no pack for language '{lang}' yet")


# --------------------------------------------------------------- imported
def validate_imported(root: Path) -> None:
    imp_dir = root / "data" / "imported"
    files = sorted(imp_dir.glob("*.json")) if imp_dir.is_dir() else []
    if not files:
        warn("data/imported/: no imported datasets yet — checks skipped")
        print("imported: none found yet (warning only)")
        return
    manifest_licences = set()
    manifest = imp_dir / "manifest.json"
    if manifest.exists():
        mdata = load_json(manifest)
        text = json.dumps(mdata) if mdata is not None else ""
        if "licen" in text.lower():
            manifest_licences.add("manifest")
        print("imported: manifest.json present")
    else:
        warn("data/imported/: manifest.json missing (counts/versions unknown)")
    for path in files:
        if path.name == "manifest.json":
            continue
        data = load_json(path)
        if data is None:
            continue
        if isinstance(data, list):
            entries, meta = data, {}
        elif isinstance(data, dict):
            entries = None
            for key in ("entries", "records", "items", "data", "verbs"):
                if isinstance(data.get(key), list):
                    entries = data[key]
                    break
            meta = data
            if entries is None:
                err(f"imported/{path.name}: no entries/records/items array found")
                continue
        else:
            err(f"imported/{path.name}: top level must be object or array")
            continue
        if not isinstance(entries, list):
            err(f"imported/{path.name}: entries is not an array")
            continue
        for key in ("count", "record_count", "total", "n"):
            if isinstance(meta.get(key), int) and meta[key] != len(entries):
                err(f"imported/{path.name}: {key}={meta[key]} != "
                    f"len(entries)={len(entries)}")
        licence = meta.get("license") or meta.get("licence")
        if not licence and not manifest_licences:
            err(f"imported/{path.name}: no licence field (file or manifest)")
        elif not licence:
            warn(f"imported/{path.name}: licence only in manifest, "
                 "not in file")
        print(f"imported/{path.name}: {len(entries)} entries"
              + (f", licence={licence}" if licence else ""))


# ---------------------------------------------------------------- grammar
def validate_grammar(root: Path) -> None:
    gdir = root / "data" / "grammar"
    files = sorted(gdir.glob("*.json")) if gdir.is_dir() else []
    if not files:
        warn("data/grammar/: no grammar packs yet")
        return
    print("\nGrammar packs:")
    for path in files:
        data = load_json(path)
        if data is None:
            continue
        points = data.get("grammar") if isinstance(data, dict) else None
        if not isinstance(points, list):
            err(f"grammar/{path.name}: no 'grammar' array")
            continue
        if data.get("count") != len(points):
            err(f"grammar/{path.name}: count={data.get('count')} != {len(points)}")
        if not data.get("license"):
            err(f"grammar/{path.name}: no licence")
        seen, per_level = set(), {}
        for pt in points:
            if pt.get("id") in seen:
                err(f"grammar/{path.name}: duplicate id {pt.get('id')}")
            seen.add(pt.get("id"))
            per_level[pt.get("level")] = per_level.get(pt.get("level"), 0) + 1
            for field in ("title", "level", "form", "explanation"):
                if not pt.get(field):
                    err(f"grammar/{path.name} {pt.get('id')}: missing {field}")
            if len(pt.get("examples") or []) < 2:
                err(f"grammar/{path.name} {pt.get('id')}: <2 examples")
            ex = pt.get("exercise") or {}
            if len(ex.get("options") or []) != 4 or not (0 <= ex.get("answer", -1) <= 3):
                err(f"grammar/{path.name} {pt.get('id')}: bad exercise")
        print(f"  {path.name}: {len(points)} points "
              + " ".join(f"{k}={v}" for k, v in sorted(per_level.items())))


def validate_manifest(root: Path) -> None:
    path = root / "data" / "imported" / "manifest.json"
    if not path.exists():
        return
    m = load_json(path)
    if m is None or m.get("version") != 2:
        err("manifest.json: expected version 2")
        return
    for code, pack in (m.get("packs") or {}).items():
        total = sum(c["count"] for c in pack["chunks"])
        if total != pack["total"]:
            err(f"manifest {code}: chunk sum {total} != total {pack['total']}")
        for c in pack["chunks"]:
            f = root / "data" / "imported" / c["file"]
            if not f.exists():
                err(f"manifest {code}: missing chunk {c['file']}")
            elif f.stat().st_size != c["bytes"]:
                err(f"manifest {code}: {c['file']} bytes stale "
                    f"(run scripts/build_manifest.py)")
    print("manifest.json: v2 totals/chunks consistent")


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else \
        Path(__file__).resolve().parent.parent
    print(f"Validating Sachin Language World data under {root}")
    validate_sources(root)
    validate_packs(root)
    validate_imported(root)
    validate_grammar(root)
    validate_manifest(root)
    for msg in warnings:
        print(f"WARNING: {msg}")
    for msg in errors:
        print(f"ERROR: {msg}")
    print(f"\nResult: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
