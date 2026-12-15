#!/usr/bin/env python3
"""Import the FULL Japanese vocabulary from JMdict (EDRDG) into Sachin
Language World, tagged with JLPT levels and split into chunk files.

Downloads JMdict_e.gz, stream-parses it (stdlib only), keeps EVERY entry
that has an English gloss, and writes chunked JSON packs:

  data/imported/ja-N5.json ... ja-N1.json   JLPT-tagged entries
  data/imported/ja-extra-1.json, -2, ...    everything else (level "")

Each chunk is <= ~1.8 MB. The old single-file ja.json and any stale
ja-N*/ja-extra-* chunks are removed. manifest.json is NOT touched here;
the coordinator regenerates it from the chunk files + the import report.

Entry fields: ["headword", "reading", "gloss", "pos", "rank",
"source_id", "meta", "level"]
  - gloss: first English glosses joined with "; ", capped at 120 chars
  - rank: approximate frequency rank from the JMdict nfXX priority tag
    (nf01-nf48 are 500-word bands of the Mainichi newspaper frequency
    list, so rank = band midpoint (nf-1)*500+250); null when the entry
    has no nf tag. Entries are sorted most-useful first: nf band, with
    ichi1 ("basic vocabulary") entries without an nf band treated as
    band 8 and other priority-tagged (news1/gai1/spec1) as band 12 for
    sorting only (their rank field stays null).
  - meta: {"common": true} when a priority tag (news1/ichi1/spec1/gai1)
    is present, else {}
  - level: "N5".."N1" or "" (extra)

JLPT levels come from the open-anki-jlpt-decks CSVs (MIT, (c) Jamie
Sinclair), whose README states the original deck data came from
tanos.co.uk -- Jonathan Waller's JLPT lists, published under Creative
Commons Attribution (CC BY, version not stated by the source; the
tanos.co.uk site itself no longer responds). The JLPT has published no
official word lists since 2010, so these levels are unofficial
estimates. Matching is by (expression, reading) against any kanji/kana
form of a JMdict entry, then by unique expression alone; a word listed
at several levels gets the easiest. JLPT rows that match no JMdict
entry are counted and reported, not invented.

Licences: JMdict Japanese/English components CC BY-SA 4.0 (EDRDG
General Dictionary Licence, https://www.edrdg.org/edrdg/licence.html);
JLPT level tags CC BY (Waller) via MIT compilation (Sinclair). Raw
downloads are deleted after packing unless --keep-raw is given.
"""
import argparse
import csv
import gzip
import io
import json
import re
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

JMDICT_URL = "https://www.edrdg.org/pub/Nihongo/JMdict_e.gz"
JLPT_BASE = "https://raw.githubusercontent.com/jamsinclair/open-anki-jlpt-decks/main/src/"
LEVELS = ["N5", "N4", "N3", "N2", "N1"]  # easiest first
PRIORITY_TAGS = {"news1", "ichi1", "spec1", "gai1"}
MAX_CHUNK_BYTES = 1_800_000
GLOSS_CAP = 120
ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "imported"
FIELDS = ["headword", "reading", "gloss", "pos", "rank", "source_id", "meta", "level"]

# JMdict POS entity text (already expanded by the XML parser) -> plain label.
POS_MAP = {
    "noun (common) (futsuumeishi)": "noun",
    "nouns which may take the genitive case particle 'no'": "noun",
    "noun or verb acting prenominally": "prenominal",
    "noun, used as a suffix": "noun suffix",
    "noun, used as a prefix": "noun prefix",
    "adjectival nouns or quasi-adjectives (keiyodoshi)": "adjectival noun",
    "adjective (keiyoushi)": "adjective",
    "adjective (keiyoushi) - yoi/ii class": "adjective",
    "'taru' adjective": "adjective",
    "adverb (fukushi)": "adverb",
    "adverb taking the 'to' particle": "adverb",
    "expressions (phrases, clauses, etc.)": "expression",
    "Ichidan verb": "verb (ichidan)",
    "Ichidan verb - kureru special class": "verb (ichidan)",
    "Kuru verb - special class": "verb (kuru)",
    "suru verb - special class": "verb (suru)",
    "suru verb - included": "verb (suru)",
    "noun or participle which takes the aux. verb suru": "noun (suru)",
    "transitive verb": "verb (transitive)",
    "intransitive verb": "verb (intransitive)",
    "auxiliary verb": "auxiliary verb",
    "auxiliary adjective": "auxiliary adjective",
    "unclassified": "unclassified",
}


def simplify_pos(pos: str) -> str:
    if not pos:
        return ""
    if pos in POS_MAP:
        return POS_MAP[pos]
    if pos.startswith("Godan verb"):
        return "verb (godan)"
    if pos.startswith("Nidan verb"):
        return "verb (nidan)"
    if pos.startswith("Yodan verb"):
        return "verb (yodan)"
    if "verb" in pos:
        return "verb"
    return re.sub(r"\s*\([^)]*\)", "", pos).strip().lower()


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "SachinLanguageWorld importer"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def read_version(gz_path: Path) -> str:
    """JMdict creation date lives in a comment after the DTD."""
    with gzip.open(gz_path, "rb") as fh:
        head = fh.read(2 << 20).decode("utf-8", "ignore")
    m = re.search(r"JMdict created:\s*([0-9-]+)", head)
    return m.group(1) if m else "unknown"


def cap_gloss(glosses: list) -> str:
    out = []
    seen = set()
    length = 0
    for g in glosses:
        g = g.strip()
        if not g or g in seen:
            continue
        seen.add(g)
        extra = len(g) if not out else len(g) + 2
        if out and length + extra > GLOSS_CAP:
            break
        out.append(g)
        length += extra
        if len(out) >= 4:
            break
    gloss = "; ".join(out)
    if len(gloss) > GLOSS_CAP:
        gloss = gloss[: GLOSS_CAP - 1].rstrip() + "…"
    return gloss


def parse_jmdict(gz_path: Path):
    """Return (records, stats). A record keeps all forms for JLPT matching."""
    records = []
    stats = {"total": 0, "no_english_gloss": 0, "no_form": 0}
    with gzip.open(gz_path, "rb") as fh:
        for _event, el in ET.iterparse(fh, events=("end",)):
            if el.tag != "entry":
                continue
            stats["total"] += 1
            kebs = [e.text for e in el.findall("./k_ele/keb") if e.text]
            rebs = [e.text for e in el.findall("./r_ele/reb") if e.text]
            glosses = [
                g.text for g in el.findall("./sense/gloss")
                if g.text and g.get("{http://www.w3.org/XML/1998/namespace}lang") in (None, "eng")
            ]
            if not glosses:
                stats["no_english_gloss"] += 1
                el.clear()
                continue
            if not kebs and not rebs:
                stats["no_form"] += 1
                el.clear()
                continue
            tags = {e.text for e in el.iter() if e.tag in ("ke_pri", "re_pri") and e.text}
            nf = [int(t[2:]) for t in tags if re.fullmatch(r"nf\d\d", t)]
            nf_min = min(nf) if nf else None
            ent_seq = el.findtext("./ent_seq") or ""
            records.append({
                "kebs": kebs, "rebs": rebs,
                "gloss": cap_gloss(glosses),
                "pos": simplify_pos(el.findtext("./sense/pos") or ""),
                "nf": nf_min,
                "pri": tags & PRIORITY_TAGS,
                "seq": ent_seq,
                "seq_int": int(ent_seq) if ent_seq.isdigit() else 0,
                "level": "", "match_expr": "", "match_reading": "",
            })
            el.clear()
    return records, stats


def kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def clean_form(s: str) -> str:
    """Strip decoration JLPT lists use (〜, spaces, parentheses) for matching."""
    s = re.sub(r"[〜～~\s　]", "", s or "")
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"（[^）]*）", "", s)
    return s.strip()


def load_jlpt(jlpt_dir: Path | None):
    """Return {level: [(expression, reading, meaning), ...]} from CSVs."""
    lists = {}
    for level in LEVELS:
        name = f"{level.lower()}.csv"
        if jlpt_dir:
            text = (jlpt_dir / name).read_text(encoding="utf-8")
        else:
            text = download(JLPT_BASE + name).decode("utf-8")
        rows = []
        for row in csv.DictReader(io.StringIO(text)):
            expr = (row.get("expression") or "").strip()
            reading = (row.get("reading") or "").strip()
            meaning = (row.get("meaning") or "").strip()
            if expr:
                rows.append((expr, reading, meaning))
        lists[level] = rows
    return lists


def tag_levels(records, jlpt_lists):
    """Tag records with the easiest JLPT level that lists them.

    Returns per-level stats: rows, matched rows, unmatched rows, and
    JMdict entries tagged."""
    by_pair = {}   # (form, hira-reading) -> [records]
    by_form = {}   # form -> [records]
    for rec in records:
        forms = set(rec["kebs"]) | set(rec["rebs"])
        readings = {kata_to_hira(r) for r in rec["rebs"]}
        for form in forms:
            by_form.setdefault(form, []).append(rec)
            for reading in readings:
                by_pair.setdefault((form, reading), []).append(rec)

    def alternatives(expr, reading):
        """(expression, reading) variants: JLPT lists pack alternates with
        ';' / '、' (e.g. '足; 脚' / 'あし') and suru-verbs as 'Xする'
        where JMdict headwords are usually just X."""
        exprs = [e.strip() for e in re.split(r"[;、]", expr) if e.strip()]
        readings = [r.strip() for r in re.split(r"[;、]", reading) if r.strip()] or [""]
        if len(exprs) == len(readings):
            pairs = list(zip(exprs, readings))
        else:
            pairs = [(e, r) for e in exprs for r in readings]
        variants = []
        for e, r in pairs:
            variants.append((e, r))
            if e.endswith("する") and len(e) > 2:
                variants.append((e[:-2], r[:-2] if r.endswith("する") else r))
        return variants

    def meaning_overlap(rec, meaning):
        words = {w for w in re.findall(r"[a-z]{3,}", meaning.lower())}
        gloss_words = set(re.findall(r"[a-z]{3,}", rec["gloss"].lower()))
        return len(words & gloss_words)

    stats = {}
    for level in LEVELS:  # easiest first: first tag wins
        rows = jlpt_lists[level]
        matched_rows = 0
        unmatched = []
        for expr, reading, meaning in rows:
            best = None  # (selection key, record, variant expr, variant reading)
            for var_expr, var_reading in alternatives(expr, reading):
                candidates = []
                for form in {var_expr, clean_form(var_expr)}:
                    if not form:
                        continue
                    for rd in {kata_to_hira(var_reading),
                               kata_to_hira(clean_form(var_reading))}:
                        candidates += by_pair.get((form, rd), [])
                    if not candidates:
                        same_form = by_form.get(form, [])
                        if len(same_form) == 1:  # unique expression alone
                            candidates += same_form
                    if candidates:
                        break
                for rec in {id(c): c for c in candidates}.values():
                    # Tier 0: expression is a kanji form. Tier 1: kana-only
                    # entry. Tier 2: kana form of a kanji word (needed for
                    # e.g. ありがとう, but must not beat the real word --
                    # はく 'to put on' vs 百 read はく -- so gloss overlap
                    # with the JLPT meaning breaks ties before frequency).
                    if var_expr in rec["kebs"] or clean_form(var_expr) in rec["kebs"]:
                        tier = 0
                    elif not rec["kebs"]:
                        tier = 1
                    else:
                        tier = 2
                    key = (tier, -meaning_overlap(rec, meaning), sort_key(rec))
                    if best is None or key < best[0]:
                        best = (key, rec, var_expr, var_reading)
            if best is None:
                unmatched.append(f"{expr} ({reading})")
            if best is not None:
                matched_rows += 1
                _key, rec, var_expr, var_reading = best
                if not rec["level"]:
                    rec["level"] = level
                    rec["match_expr"] = var_expr
                    rec["match_reading"] = var_reading
        stats[level] = {
            "rows": len(rows), "matched_rows": matched_rows,
            "unmatched_rows": len(rows) - matched_rows,
            "unmatched": unmatched,
        }
    for level in LEVELS:
        stats[level]["entries_tagged"] = sum(1 for r in records if r["level"] == level)
    return stats


def sort_key(rec):
    if rec["nf"] is not None:
        band = rec["nf"]
    elif "ichi1" in rec["pri"]:
        band = 8
    elif rec["pri"]:
        band = 12
    else:
        band = 99
    return (band, -len(rec["pri"]), rec["seq_int"])


def to_entry(rec):
    headword = rec["kebs"][0] if rec["kebs"] else rec["rebs"][0]
    if rec["match_expr"] in rec["kebs"]:
        headword = rec["match_expr"]
    reading = rec["rebs"][0] if rec["rebs"] else headword
    if rec["match_reading"] in rec["rebs"]:
        reading = rec["match_reading"]
    rank = (rec["nf"] - 1) * 500 + 250 if rec["nf"] is not None else None
    meta = {"common": True} if rec["pri"] else {}
    return [headword, reading, rec["gloss"], rec["pos"], rank,
            rec["seq"], meta, rec["level"]]


def pack_header(version: str, count: int) -> dict:
    return {
        "language": "ja",
        "source": "JMdict",
        "source_url": "https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project",
        "license": "CC BY-SA 4.0",
        "attribution": (
            "JMdict/EDICT project, Electronic Dictionary Research and Development "
            "Group (EDRDG), CC BY-SA 4.0; JLPT levels (unofficial estimates): "
            "Jonathan Waller, tanos.co.uk, CC BY, via open-anki-jlpt-decks "
            "(Jamie Sinclair, MIT)"
        ),
        "version": version,
        "imported_at": date.today().isoformat(),
        "count": count,
        "fields": FIELDS,
    }


def write_chunk(path: Path, version: str, entries: list) -> int:
    pack = pack_header(version, len(entries))
    pack["entries"] = entries
    path.write_text(json.dumps(pack, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8")
    return path.stat().st_size


def write_extra_chunks(out_dir: Path, version: str, entries: list):
    """Split entries into ja-extra-N.json chunks of <= MAX_CHUNK_BYTES."""
    header_len = len(json.dumps(pack_header(version, 0), ensure_ascii=False,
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
        path = out_dir / f"ja-extra-{i}.json"
        written.append((path.name, len(chunk), write_chunk(path, version, chunk)))
    return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, help="local JMdict_e.gz (skip download)")
    ap.add_argument("--jlpt-dir", type=Path, help="local dir with n5.csv..n1.csv")
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--keep-raw", action="store_true", help="keep the raw download")
    args = ap.parse_args()

    tmpdir = None
    if args.input:
        gz_path = args.input
    else:
        tmpdir = Path(tempfile.mkdtemp(prefix="jmdict-"))
        gz_path = tmpdir / "JMdict_e.gz"
        print(f"Downloading {JMDICT_URL} ...")
        gz_path.write_bytes(download(JMDICT_URL))
        print(f"Downloaded {gz_path.stat().st_size:,} bytes")

    try:
        version = read_version(gz_path)
        records, stats = parse_jmdict(gz_path)
        jlpt_lists = load_jlpt(args.jlpt_dir)
        level_stats = tag_levels(records, jlpt_lists)
    finally:
        if tmpdir and not args.keep_raw:
            gz_path.unlink(missing_ok=True)
            tmpdir.rmdir()
            print("Raw download deleted.")
        elif tmpdir:
            print(f"Raw download kept at {gz_path}")

    records.sort(key=sort_key)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # Remove the old single file and stale chunks this script owns.
    for stale in list(args.out_dir.glob("ja.json")) + \
            list(args.out_dir.glob("ja-N[1-5].json")) + \
            list(args.out_dir.glob("ja-extra-*.json")):
        stale.unlink()
        print(f"Removed stale {stale.name}")

    total_bytes = 0
    for level in LEVELS:
        entries = [to_entry(r) for r in records if r["level"] == level]
        path = args.out_dir / f"ja-{level}.json"
        size = write_chunk(path, version, entries)
        total_bytes += size
        s = level_stats[level]
        print(f"{path.name}: {len(entries)} entries, {size:,} bytes "
              f"(JLPT rows {s['rows']}, matched {s['matched_rows']}, "
              f"unmatched {s['unmatched_rows']})")
        if s["unmatched"]:
            print(f"  unmatched {level} rows: " + "; ".join(s["unmatched"]))
    extra = [to_entry(r) for r in records if not r["level"]]
    for name, count, size in write_extra_chunks(args.out_dir, version, extra):
        total_bytes += size
        print(f"{name}: {count} entries, {size:,} bytes")

    print(f"JMdict version {version}: {stats['total']} entries in file, "
          f"{len(records)} imported with English gloss, "
          f"{stats['no_english_gloss']} excluded (no English gloss), "
          f"{stats['no_form']} excluded (no form)")
    print(f"Total imported {len(records)} entries in {total_bytes:,} bytes; "
          f"common {sum(1 for r in records if r['pri'])}, "
          f"with nf rank {sum(1 for r in records if r['nf'] is not None)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
