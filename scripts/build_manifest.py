#!/usr/bin/env python3
"""Regenerate data/imported/manifest.json (v2) from the chunk files on disk.

Reads every chunk header (source, licence, version, count) so the manifest
can never drift from the actual data. Run after any importer.
"""
import json
import os
import re
from datetime import date

ROOT = os.path.join(os.path.dirname(__file__), "..")
IMP = os.path.join(ROOT, "data", "imported")
GRAMMAR = os.path.join(ROOT, "data", "grammar")

LEVELS = {
    "ja": ["N5", "N4", "N3", "N2", "N1"],
    "zh": ["HSK%d" % i for i in range(1, 10)],
    "de": ["A1", "A2", "B1", "B2", "C1", "C2"],
    "es": ["A1", "A2", "B1", "B2", "C1", "C2"],
    "fr": ["A1", "A2", "B1", "B2", "C1", "C2"],
    "it": ["A1", "A2", "B1", "B2", "C1", "C2"],
}

LEVEL_NOTES = {
    "ja": ("JLPT levels are unofficial estimates from Jonathan Waller's "
           "tanos.co.uk lists (CC BY), via open-anki-jlpt-decks (MIT). "
           "Official JLPT publishes no vocabulary list."),
    "zh": ("HSK levels from Complete HSK Vocabulary (MIT). HSK 7-9 is one "
           "official combined band; the 7/8/9 split here is an estimate "
           "by frequency rank."),
    "de": "frequency-based estimate, not official CEFR",
    "es": "frequency-based estimate, not official CEFR",
    "fr": "frequency-based estimate, not official CEFR",
    "it": "frequency-based estimate, not official CEFR",
}


def header(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def chunk_info(fname, level):
    path = os.path.join(IMP, fname)
    d = header(path)
    return d, {"file": fname, "level": level, "count": d["count"],
               "bytes": os.path.getsize(path)}


def main():
    manifest = {"version": 2, "updated_at": date.today().isoformat(),
                "brand": "Sachin Language World", "packs": {},
                "examples": {}, "grammar": {}}

    for code, levels in LEVELS.items():
        chunks, total, first = [], 0, None
        for level in levels:
            fname = "%s-%s.json" % (code, level)
            if os.path.exists(os.path.join(IMP, fname)):
                d, info = chunk_info(fname, level)
                first = first or d
                chunks.append(info)
                total += info["count"]
        extra = sorted(
            (f for f in os.listdir(IMP)
             if re.fullmatch(r"%s-extra-\d+\.json" % code, f)),
            key=lambda f: int(re.search(r"(\d+)", f).group(1)))
        for fname in extra:
            d, info = chunk_info(fname, "")
            first = first or d
            chunks.append(info)
            total += info["count"]
        pack = {
            "language": code,
            "source": first.get("source", ""),
            "source_url": first.get("source_url", ""),
            "license": first.get("license", ""),
            "attribution": first.get("attribution", ""),
            "version": first.get("version", ""),
            "imported_at": first.get("imported_at", ""),
            "total": total,
            "level_note": LEVEL_NOTES[code],
            "chunks": chunks,
        }
        if first.get("level_method"):
            pack["level_method"] = first["level_method"]
        if first.get("level_source"):
            pack["level_source"] = first["level_source"]
        manifest["packs"][code] = pack

    for kind in ("kanji", "hanzi"):
        files = sorted(
            (f for f in os.listdir(IMP)
             if re.fullmatch(r"%s-\d+\.json" % kind, f)),
            key=lambda f: int(re.search(r"(\d+)", f).group(1)))
        if not files:
            continue
        chunks, total, first = [], 0, None
        for fname in files:
            d, info = chunk_info(fname, "")
            first = first or d
            chunks.append({"file": fname, "count": info["count"],
                           "bytes": info["bytes"]})
            total += info["count"]
        manifest[kind] = {
            "source": first.get("source", ""),
            "source_url": first.get("source_url", ""),
            "license": first.get("license", ""),
            "attribution": first.get("attribution", ""),
            "version": first.get("version", ""),
            "imported_at": first.get("imported_at", ""),
            "total": total,
            "chunks": chunks,
        }

    for code in LEVELS:
        fname = "examples-%s.json" % code
        path = os.path.join(IMP, fname)
        if os.path.exists(path):
            d = header(path)
            manifest["examples"][code] = {
                "file": fname, "count": d["count"],
                "source": d.get("source", "Tatoeba"),
                "license": d.get("license", ""),
                "bytes": os.path.getsize(path),
            }
        gpath = os.path.join(GRAMMAR, "%s.json" % code)
        if os.path.exists(gpath):
            g = header(gpath)
            per_level = {}
            for point in g["grammar"]:
                per_level[point["level"]] = per_level.get(point["level"], 0) + 1
            manifest["grammar"][code] = {
                "file": "../grammar/%s.json" % code,
                "count": g["count"], "per_level": per_level,
                "source": g.get("source", ""), "license": g.get("license", ""),
                "ai_assisted": g.get("ai_assisted", True),
                "human_reviewed": g.get("human_reviewed", False),
            }

    out = os.path.join(IMP, "manifest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print("wrote", out)
    for code, pack in manifest["packs"].items():
        print(code, pack["total"], "chunks", len(pack["chunks"]))
    for kind in ("kanji", "hanzi"):
        if kind in manifest:
            print(kind, manifest[kind]["total"])


if __name__ == "__main__":
    main()
