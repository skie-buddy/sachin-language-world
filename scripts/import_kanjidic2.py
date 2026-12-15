#!/usr/bin/env python3
"""Import ALL kanji from KANJIDIC2 (EDRDG) into Sachin Language World,
split into chunk files data/imported/kanji-1.json, kanji-2.json, ...
(each <= ~1.8 MB, sorted by frequency rank, then school grade).

The old single-file kanji.json and any stale kanji-*.json chunks are
removed. manifest.json is NOT touched here; the coordinator regenerates
it from the chunk files + the import report.

Entry fields: ["char", "on", "kun", "meaning", "strokes", "grade",
"source_id", "freq", "jlpt"]
  - on/kun: readings joined with "、" (all of them; "" if none)
  - meaning: first English meanings joined with "; ", capped at 120
    chars ("" for the kanji KANJIDIC2 has no English meaning for --
    they are still imported; the count is reported)
  - grade: KANJIDIC2 school grade (1-6 kyouiku, 8 jouyou secondary,
    9/10 jinmeiyou) or null
  - freq: KANJIDIC2 frequency rank (1 = most frequent, from newspaper
    counts) or null
  - jlpt: "N5".."N1" or ""

JLPT kanji levels: KANJIDIC2's own <jlpt> field uses the PRE-2010
four-level scale (4 = easiest ... 1 = hardest), which has no N3
equivalent (N5~=old 4, N4~=old 3, N2~=old 2, N1~=old 1; N3 was added
in 2010 between old 3 and old 2). To give learners a real N3 set, the
jlpt field here comes from the kanji-data project (David Gouveia, MIT
licence in its repo), whose jlpt_new values follow Jonathan Waller's
tanos.co.uk kanji lists (CC BY). The JLPT has published no official
kanji lists since 2010, so these levels are unofficial estimates. If
kanji-data cannot be downloaded (or --kanjidic2-jlpt is given), the
script falls back to mapping KANJIDIC2's old field as above and says
so loudly; that fallback produces no N3 kanji.

Licences: KANJIDIC2 CC BY-SA 4.0 (EDRDG General Dictionary Licence,
https://www.edrdg.org/edrdg/licence.html); JLPT levels CC BY (Waller)
via MIT compilation (kanji-data). Raw downloads are deleted after
packing unless --keep-raw is given.
"""
import argparse
import gzip
import json
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date
from pathlib import Path

KANJIDIC_URL = "https://www.edrdg.org/pub/Nihongo/kanjidic2.xml.gz"
KANJI_DATA_URL = "https://raw.githubusercontent.com/davidluzgouveia/kanji-data/master/kanji.json"
MAX_CHUNK_BYTES = 1_800_000
MEANING_CAP = 120
ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "imported"
FIELDS = ["char", "on", "kun", "meaning", "strokes", "grade", "source_id", "freq", "jlpt"]
# KANJIDIC2 pre-2010 JLPT scale -> current levels (no N3 exists in it).
OLD_JLPT_MAP = {4: "N5", 3: "N4", 2: "N2", 1: "N1"}
LEVEL_ORDER = {"N5": 0, "N4": 1, "N3": 2, "N2": 3, "N1": 4, "": 5}


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "SachinLanguageWorld importer"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def cap_meaning(meanings: list) -> str:
    out, length = [], 0
    for m in meanings:
        m = m.strip()
        if not m:
            continue
        extra = len(m) if not out else len(m) + 2
        if out and length + extra > MEANING_CAP:
            break
        out.append(m)
        length += extra
        if len(out) >= 4:
            break
    meaning = "; ".join(out)
    if len(meaning) > MEANING_CAP:
        meaning = meaning[: MEANING_CAP - 1].rstrip() + "…"
    return meaning


def parse_kanjidic(gz_path: Path):
    """Return (version, records, old_jlpt_counter). All characters kept."""
    version = "unknown"
    records = []
    old_jlpt = Counter()
    with gzip.open(gz_path, "rb") as fh:
        for _event, el in ET.iterparse(fh, events=("end",)):
            if el.tag == "header":
                db = el.findtext("./database_version") or ""
                created = el.findtext("./date_of_creation") or ""
                version = f"{db} ({created})" if db and created else (db or created or "unknown")
                el.clear()
            elif el.tag == "character":
                char = el.findtext("./literal") or ""
                if char:
                    def as_int(path):
                        txt = el.findtext(path)
                        return int(txt) if txt and txt.isdigit() else None
                    ucs = ""
                    for cp in el.findall("./codepoint/cp_value"):
                        if cp.get("cp_type") == "ucs" and cp.text:
                            ucs = cp.text.strip().lower()
                    on = [r.text for r in el.findall("./reading_meaning/rmgroup/reading")
                          if r.get("r_type") == "ja_on" and r.text]
                    kun = [r.text for r in el.findall("./reading_meaning/rmgroup/reading")
                           if r.get("r_type") == "ja_kun" and r.text]
                    meanings = [m.text for m in el.findall("./reading_meaning/rmgroup/meaning")
                                if m.text and m.get("m_lang") is None]  # no m_lang = English
                    old = as_int("./misc/jlpt")
                    old_jlpt[old] += 1
                    records.append({
                        "char": char, "on": "、".join(on), "kun": "、".join(kun),
                        "meaning": cap_meaning(meanings),
                        "strokes": as_int("./misc/stroke_count"),
                        "grade": as_int("./misc/grade"),
                        "source_id": f"u{ucs}" if ucs else f"u{ord(char):x}",
                        "freq": as_int("./misc/freq"),
                        "old_jlpt": old, "jlpt": "",
                    })
                el.clear()
    return version, records, old_jlpt


def load_kanji_data_jlpt(local: Path | None):
    """{char: 'N5'..'N1'} from kanji-data jlpt_new (5=N5 ... 1=N1)."""
    raw = local.read_bytes() if local else download(KANJI_DATA_URL)
    data = json.loads(raw.decode("utf-8"))
    return {char: f"N{v['jlpt_new']}" for char, v in data.items()
            if v.get("jlpt_new") in (1, 2, 3, 4, 5)}


def pack_header(version: str, count: int, jlpt_source: str) -> dict:
    return {
        "language": "ja",
        "source": "KANJIDIC2",
        "source_url": "https://www.edrdg.org/wiki/index.php/KANJIDIC_Project",
        "license": "CC BY-SA 4.0",
        "attribution": (
            "KANJIDIC2, Electronic Dictionary Research and Development Group "
            f"(EDRDG), CC BY-SA 4.0; JLPT levels (unofficial estimates): {jlpt_source}"
        ),
        "version": version,
        "imported_at": date.today().isoformat(),
        "count": count,
        "fields": FIELDS,
    }


def write_chunks(out_dir: Path, version: str, entries: list, jlpt_source: str):
    header_len = len(json.dumps(pack_header(version, 0, jlpt_source),
                                 ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")) + 32
    chunks, current, current_bytes = [], [], header_len
    for entry in entries:
        size = len(json.dumps(entry, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")) + 1
        if current and current_bytes + size > MAX_CHUNK_BYTES:
            chunks.append(current)
            current, current_bytes = [], header_len
        current.append(entry)
        current_bytes += size
    if current:
        chunks.append(current)
    written = []
    for i, chunk in enumerate(chunks, 1):
        pack = pack_header(version, len(chunk), jlpt_source)
        pack["entries"] = chunk
        path = out_dir / f"kanji-{i}.json"
        path.write_text(json.dumps(pack, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")
        written.append((path.name, len(chunk), path.stat().st_size))
    return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, help="local kanjidic2.xml.gz (skip download)")
    ap.add_argument("--kanji-data", type=Path, help="local kanji-data kanji.json")
    ap.add_argument("--kanjidic2-jlpt", action="store_true",
                    help="use KANJIDIC2's pre-2010 jlpt field instead of kanji-data")
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--keep-raw", action="store_true", help="keep the raw download")
    args = ap.parse_args()

    tmpdir = None
    if args.input:
        gz_path = args.input
    else:
        tmpdir = Path(tempfile.mkdtemp(prefix="kanjidic2-"))
        gz_path = tmpdir / "kanjidic2.xml.gz"
        print(f"Downloading {KANJIDIC_URL} ...")
        gz_path.write_bytes(download(KANJIDIC_URL))
        print(f"Downloaded {gz_path.stat().st_size:,} bytes")

    try:
        version, records, old_jlpt = parse_kanjidic(gz_path)
    finally:
        if tmpdir and not args.keep_raw:
            gz_path.unlink(missing_ok=True)
            tmpdir.rmdir()
            print("Raw download deleted.")
        elif tmpdir:
            print(f"Raw download kept at {gz_path}")

    jlpt_source = None
    if not args.kanjidic2_jlpt:
        try:
            jlpt_map = load_kanji_data_jlpt(args.kanji_data)
            for rec in records:
                rec["jlpt"] = jlpt_map.get(rec["char"], "")
            jlpt_source = ("Jonathan Waller, tanos.co.uk, CC BY, via kanji-data "
                           "(David Gouveia, MIT)")
            print(f"JLPT levels from kanji-data jlpt_new: {len(jlpt_map)} kanji tagged")
        except Exception as exc:  # fall back, but never silently
            print(f"WARNING: kanji-data download failed ({exc}); falling back to "
                  "KANJIDIC2 pre-2010 jlpt mapping (produces no N3)", file=sys.stderr)
    if jlpt_source is None:
        for rec in records:
            rec["jlpt"] = OLD_JLPT_MAP.get(rec["old_jlpt"], "")
        jlpt_source = ("KANJIDIC2 pre-2010 jlpt field mapped 4->N5, 3->N4, "
                       "2->N2, 1->N1 (no N3 in that scale)")

    records.sort(key=lambda r: (r["freq"] if r["freq"] is not None else 10**9,
                                r["grade"] if r["grade"] is not None else 99,
                                LEVEL_ORDER[r["jlpt"]], r["char"]))
    entries = [[r["char"], r["on"], r["kun"], r["meaning"], r["strokes"],
                r["grade"], r["source_id"], r["freq"], r["jlpt"]] for r in records]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(args.out_dir.glob("kanji.json")) + \
            list(args.out_dir.glob("kanji-*.json")):
        stale.unlink()
        print(f"Removed stale {stale.name}")

    total_bytes = 0
    for name, count, size in write_chunks(args.out_dir, version, entries, jlpt_source):
        total_bytes += size
        print(f"{name}: {count} entries, {size:,} bytes")

    jlpt_counts = Counter(r["jlpt"] or "(none)" for r in records)
    grade_counts = Counter(r["grade"] if r["grade"] is not None else "(none)"
                           for r in records)
    print(f"KANJIDIC2 version {version}: {len(records)} kanji imported, "
          f"{total_bytes:,} bytes total")
    print("JLPT counts:", dict(sorted(jlpt_counts.items())))
    print("Grade counts:", dict(sorted(grade_counts.items(), key=lambda kv: str(kv[0]))))
    print("KANJIDIC2 old jlpt field counts:", dict(sorted(
        ((str(k), v) for k, v in old_jlpt.items()))))
    print(f"With freq rank: {sum(1 for r in records if r['freq'] is not None)}; "
          f"no English meaning: {sum(1 for r in records if not r['meaning'])}; "
          f"no on reading: {sum(1 for r in records if not r['on'])}; "
          f"no kun reading: {sum(1 for r in records if not r['kun'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
