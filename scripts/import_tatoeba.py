#!/usr/bin/env python3
"""Import a Tatoeba example-sentence subset for Sachin Language World.

v2: downloads the official Tatoeba per-language sentence exports, the global
links export, the tags export and the sentences-with-audio export; pairs
target-language sentences with an English translation; and writes one JSON
pack per language:

    data/imported/examples-{ja,zh,de,es,fr,it}.json

manifest.json is NOT touched here; the coordinator regenerates it.

Sources (official exports only; tatoeba.org web pages are never scraped):
    https://downloads.tatoeba.org/exports/per_language/{code}/{code}_sentences.tsv.bz2
    https://downloads.tatoeba.org/exports/per_language/{code}/{code}_sentences_CC0.tsv.bz2
    https://downloads.tatoeba.org/exports/links.tar.bz2
    https://downloads.tatoeba.org/exports/tags.tar.bz2
    https://downloads.tatoeba.org/exports/sentences_with_audio.tar.bz2
Codes: jpn, cmn, deu, spa, fra, ita, eng.

Export format: headerless TSV, sentence_id <TAB> language_code <TAB> text.
There is no per-record licence column in the main export; the CC0 export
lists the sentence IDs available under CC0 1.0, so each entry's licence is
"CC0 1.0" when its target sentence ID appears there, otherwise the Tatoeba
default "CC BY 2.0 FR". Sentence IDs are preserved for attribution lookup.

Selection (deterministic, quality-first rather than lowest-ID):
  - length filter (ja/zh 4-40 chars, de/es/fr/it 8-80 chars; script/letter
    checks; no URLs; no meta-sentences about Tatoeba/sentences themselves);
  - exclude sentences tagged as needing a check / for deletion / offensive;
  - rank candidates by: has audio first, then tagged OK, then closeness to
    an ideal learner length (ja/zh ~14 chars, de/es/fr/it ~38 chars), then
    lowest sentence ID;
  - keep those with a direct English link (lowest English sentence ID if
    several), deduplicate by normalised target text and by normalised
    English text, take --per-language pairs (default 3000).
Entries are written in that quality order. Same shape as v1:
[sentence_id, target, english, license].

If links.tar.bz2 is larger than 400 MB the import stops and produces no
packs. Raw downloads go to a temporary directory and are deleted after
packing (unless --keep-raw is given). Standard library only.

Usage:
    python3 scripts/import_tatoeba.py [--per-language 3000]
                                      [--out-dir data/imported]
                                      [--imported-at YYYY-MM-DD]
"""

import argparse
import bz2
import datetime
import json
import os
import re
import sys
import tarfile
import tempfile
import urllib.request

BASE = "https://downloads.tatoeba.org/exports"
LINKS_URL = f"{BASE}/links.tar.bz2"
TAGS_URL = f"{BASE}/tags.tar.bz2"
AUDIO_URL = f"{BASE}/sentences_with_audio.tar.bz2"
MAX_LINKS_BYTES = 400 * 1024 * 1024
MAX_PACK_BYTES = 2 * 1024 * 1024
MIN_PAIRS = 500

# pack language -> (tatoeba code, min target chars, max target chars, ideal)
LANGUAGES = {
    "ja": ("jpn", 4, 40, 14),
    "zh": ("cmn", 4, 40, 14),
    "de": ("deu", 8, 80, 38),
    "es": ("spa", 8, 80, 38),
    "fr": ("fra", 8, 80, 38),
    "it": ("ita", 8, 80, 38),
}
ENGLISH_CODE = "eng"
MAX_ENGLISH_CHARS = 110
LICENSE = "CC BY 2.0 FR (Tatoeba default; some records CC0 1.0, marked per entry)"
ENTRY_LICENSE = "CC BY 2.0 FR"
CC0_LICENSE = "CC0 1.0"
ATTRIBUTION = "Tatoeba contributors; sentence IDs preserved"
METHOD = (
    "Length-filtered target sentences (ja/zh 4-40 chars, de/es/fr/it 8-80 "
    "chars; meta-sentences about Tatoeba/sentences excluded; sentences "
    "tagged needs-check/delete/offensive excluded), ranked by has-audio, "
    "tagged-OK, closeness to ideal learner length (ja/zh 14, de/es/fr/it 38 "
    "chars), then lowest sentence ID; direct English translation via links "
    "export (lowest English ID if several); deduplicated by normalised "
    "target and English text. Per-entry licence CC0 1.0 when the target "
    "sentence ID is in the CC0 export, else CC BY 2.0 FR."
)
# Meta-sentences (v1 problem): sentences about sentences/Tatoeba itself.
META_EN_RE = re.compile(
    r"\btatoeba\b|\bthis sentence\b|\bthe sentence\b.*\b(mean|translat)",
    re.IGNORECASE)
META_TARGET_RE = re.compile(r"tatoeba", re.IGNORECASE)
BAD_TAG_RE = re.compile(r"needs.*check|@delete|offensive|@needs", re.IGNORECASE)


def sentence_url(code):
    return f"{BASE}/per_language/{code}/{code}_sentences.tsv.bz2"


def cc0_url(code):
    return f"{BASE}/per_language/{code}/{code}_sentences_CC0.tsv.bz2"


def head_size(url):
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req) as resp:
        length = resp.headers.get("Content-Length")
        return int(length) if length else None


def download(url, dest):
    print(f"download {url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "lingua-atlas-importer/2.0"})
    total = 0
    with urllib.request.urlopen(req) as resp, open(dest, "wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            total += len(chunk)
    print(f"  -> {dest} ({total} bytes)", flush=True)
    return total


def iter_sentences(path):
    """Yield (sentence_id, text) from a headerless Tatoeba TSV.bz2 export."""
    with bz2.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) != 3:
                continue
            try:
                sid = int(parts[0])
            except ValueError:
                continue
            yield sid, parts[2].strip()


def iter_tar_lines(path):
    """Yield text lines from the first file member of a .tar.bz2 export."""
    with tarfile.open(path, "r|bz2") as tar:
        for member in tar:
            if not member.isfile():
                continue
            print(f"tar member: {member.name} ({member.size} bytes uncompressed)")
            fh = tar.extractfile(member)
            if fh is None:
                continue
            remainder = b""
            while True:
                chunk = fh.read(8 * 1024 * 1024)
                if not chunk:
                    break
                buf = remainder + chunk
                parts = buf.split(b"\n")
                remainder = parts.pop()
                for line in parts:
                    if line:
                        yield line
            if remainder:
                yield remainder


def has_cjk(text, japanese):
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            return True
        if japanese and (0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF):
            return True
    return False


def target_ok(lang, text):
    _code, min_chars, max_chars, _ideal = LANGUAGES[lang]
    if not (min_chars <= len(text) <= max_chars):
        return False
    if "http://" in text or "https://" in text or "www." in text:
        return False
    if META_TARGET_RE.search(text):
        return False
    if lang == "ja":
        return has_cjk(text, japanese=True)
    if lang == "zh":
        return has_cjk(text, japanese=False)
    return any(ch.isalpha() for ch in text)


def english_ok(text):
    return (
        3 <= len(text) <= MAX_ENGLISH_CHARS
        and any(ch.isalpha() for ch in text)
        and "http://" not in text
        and "https://" not in text
        and not META_EN_RE.search(text)
    )


def normalise(text):
    return " ".join(text.casefold().split()).strip(" .!?。！？…")


def load_candidates(lang, path):
    """All length-filtered sentences for one language: {id: text}."""
    kept = {sid: text for sid, text in iter_sentences(path)
            if target_ok(lang, text)}
    print(f"{lang}: {len(kept)} candidates after length/meta filter")
    return kept


def load_cc0_ids(path):
    return {sid for sid, _ in iter_sentences(path)}


def load_tags(path, wanted_ids):
    """Return (bad_ids, ok_ids) among wanted_ids from tags.tar.bz2."""
    bad, ok = set(), set()
    for line in iter_tar_lines(path):
        sid_raw, sep, tag_raw = line.partition(b"\t")
        if not sep:
            continue
        try:
            sid = int(sid_raw)
        except ValueError:
            continue
        if sid not in wanted_ids:
            continue
        tag = tag_raw.decode("utf-8", "replace").strip()
        if BAD_TAG_RE.search(tag):
            bad.add(sid)
        elif tag.casefold() in ("ok", "@ok") or tag.endswith(" OK"):
            ok.add(sid)
    print(f"tags: {len(bad)} bad-tagged, {len(ok)} OK-tagged candidates")
    return bad, ok


def load_audio_ids(path, wanted_ids):
    audio = set()
    for line in iter_tar_lines(path):
        sid_raw = line.split(b"\t", 1)[0]
        try:
            sid = int(sid_raw)
        except ValueError:
            continue
        if sid in wanted_ids:
            audio.add(sid)
    print(f"audio: {len(audio)} candidates with audio")
    return audio


def pair_with_english(links_path, targets, english_ids):
    """Stream links.tar.bz2; return {target_id: lowest linked English id}.

    Links may be listed in either direction, so both are checked.
    """
    best = {}
    lines = 0
    for line in iter_tar_lines(links_path):
        lines += 1
        a_raw, sep, b_raw = line.partition(b"\t")
        if not sep:
            a_raw, sep, b_raw = line.partition(b",")
            if not sep:
                continue
        try:
            a = int(a_raw)
            b = int(b_raw.strip())
        except ValueError:
            continue
        if a in targets and b in english_ids:
            if a not in best or b < best[a]:
                best[a] = b
        elif b in targets and a in english_ids:
            if b not in best or a < best[b]:
                best[b] = a
    print(f"links scanned: {lines} lines, paired targets: {len(best)}")
    return best


def fetch_english_texts(eng_path, wanted_ids):
    texts = {}
    for sid, text in iter_sentences(eng_path):
        if sid in wanted_ids:
            texts[sid] = text
            if len(texts) == len(wanted_ids):
                break
    return texts


def rank_key(lang, sid, text, audio_ids, ok_ids):
    ideal = LANGUAGES[lang][3]
    return (0 if sid in audio_ids else 1,
            0 if sid in ok_ids else 1,
            abs(len(text) - ideal),
            sid)


def build_pack(lang, candidates, pairs, english_texts, cc0_ids,
               audio_ids, ok_ids, per_language):
    ranked = sorted(
        (sid for sid in candidates if sid in pairs),
        key=lambda sid: rank_key(lang, sid, candidates[sid], audio_ids, ok_ids))
    entries = []
    seen_target = set()
    seen_english = set()
    stats = {"audio": 0, "cc0": 0}
    for sid in ranked:
        if len(entries) >= per_language:
            break
        target = candidates[sid]
        english = english_texts.get(pairs[sid])
        if english is None or not english_ok(english):
            continue
        if normalise(target) == normalise(english):
            continue
        t_key, e_key = normalise(target), normalise(english)
        if t_key in seen_target or e_key in seen_english:
            continue
        seen_target.add(t_key)
        seen_english.add(e_key)
        licence = CC0_LICENSE if sid in cc0_ids else ENTRY_LICENSE
        if sid in audio_ids:
            stats["audio"] += 1
        if licence == CC0_LICENSE:
            stats["cc0"] += 1
        entries.append([sid, target, english, licence])
    return entries, stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    script_dir = os.path.dirname(os.path.abspath(__file__))
    parser.add_argument(
        "--out-dir",
        default=os.path.join(script_dir, "..", "data", "imported"),
        help="output directory (default: ../data/imported relative to script)",
    )
    parser.add_argument("--per-language", type=int, default=3000,
                        help="pairs per language (500-10000, default 3000)")
    parser.add_argument("--imported-at", default=datetime.date.today().isoformat(),
                        help="import date YYYY-MM-DD (default: today)")
    parser.add_argument("--keep-raw", action="store_true",
                        help="keep raw downloads (default: delete after packing)")
    args = parser.parse_args(argv)
    if not (MIN_PAIRS <= args.per_language <= 10000):
        parser.error("--per-language must be between 500 and 10000")
    out_dir = os.path.normpath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    links_size = head_size(LINKS_URL)
    print(f"links.tar.bz2 size: {links_size} bytes")
    if links_size is not None and links_size > MAX_LINKS_BYTES:
        print(f"Tatoeba links export is {links_size} bytes (>400 MB limit); "
              "pairing not attempted, no example packs produced.",
              file=sys.stderr)
        return 1

    tmp_ctx = tempfile.TemporaryDirectory(prefix="tatoeba-")
    work = tmp_ctx.name
    try:
        paths = {}
        for code in [ENGLISH_CODE] + [c for c, _, _, _ in LANGUAGES.values()]:
            dest = os.path.join(work, f"{code}_sentences.tsv.bz2")
            download(sentence_url(code), dest)
            paths[code] = dest
        cc0_paths = {}
        for code in [c for c, _, _, _ in LANGUAGES.values()]:
            dest = os.path.join(work, f"{code}_sentences_CC0.tsv.bz2")
            download(cc0_url(code), dest)
            cc0_paths[code] = dest
        links_path = os.path.join(work, "links.tar.bz2")
        download(LINKS_URL, links_path)
        tags_path = os.path.join(work, "tags.tar.bz2")
        download(TAGS_URL, tags_path)
        audio_path = os.path.join(work, "sentences_with_audio.tar.bz2")
        download(AUDIO_URL, audio_path)

        english_ids = {sid for sid, _ in iter_sentences(paths[ENGLISH_CODE])}
        print(f"eng: {len(english_ids)} sentence IDs")

        candidates = {}   # lang -> {id: text}
        for lang, (code, _, _, _) in LANGUAGES.items():
            candidates[lang] = load_candidates(lang, paths[code])
        all_target_ids = set()
        for lang in LANGUAGES:
            all_target_ids.update(candidates[lang])

        bad_ids, ok_ids = load_tags(tags_path, all_target_ids)
        audio_ids = load_audio_ids(audio_path, all_target_ids)
        for lang in LANGUAGES:
            before = len(candidates[lang])
            candidates[lang] = {sid: t for sid, t in candidates[lang].items()
                                if sid not in bad_ids}
            print(f"{lang}: dropped {before - len(candidates[lang])} bad-tagged")
        targets = {}
        for lang in LANGUAGES:
            for sid in candidates[lang]:
                targets[sid] = lang

        pairs = pair_with_english(links_path, targets, english_ids)

        # Fetch English texts for the best-ranked paired IDs per language,
        # with headroom for dedup/length rejects during selection.
        wanted = set()
        for lang in LANGUAGES:
            ranked = sorted(
                (sid for sid in candidates[lang] if sid in pairs),
                key=lambda sid, lang=lang: rank_key(
                    lang, sid, candidates[lang][sid], audio_ids, ok_ids))
            print(f"{lang}: {len(ranked)} candidates with English link")
            for sid in ranked[: args.per_language * 4]:
                wanted.add(pairs[sid])
        english_texts = fetch_english_texts(paths[ENGLISH_CODE], wanted)
        print(f"eng: fetched {len(english_texts)}/{len(wanted)} needed texts")

        failures = []
        for lang, (code, _, _, _) in LANGUAGES.items():
            cc0_ids = load_cc0_ids(cc0_paths[code])
            entries, stats = build_pack(lang, candidates[lang], pairs,
                                        english_texts, cc0_ids, audio_ids,
                                        ok_ids, args.per_language)
            if len(entries) < MIN_PAIRS:
                failures.append(lang)
                print(f"{lang}: only {len(entries)} pairs (<{MIN_PAIRS}); pack skipped",
                      file=sys.stderr)
                continue
            pack = {
                "language": lang,
                "source": "Tatoeba",
                "source_url": "https://tatoeba.org/",
                "license": LICENSE,
                "attribution": ATTRIBUTION,
                "imported_at": args.imported_at,
                "count": len(entries),
                "fields": ["sentence_id", "target", "english", "license"],
                "entries": entries,
            }
            filename = f"examples-{lang}.json"
            path = os.path.join(out_dir, filename)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(pack, fh, ensure_ascii=False, separators=(",", ":"))
                fh.write("\n")
            size = os.path.getsize(path)
            if size > MAX_PACK_BYTES:
                raise RuntimeError(f"{filename} is {size} bytes (>2 MB limit)")
            print(f"{lang}: wrote {filename} count={len(entries)} size={size} "
                  f"with_audio={stats['audio']} cc0={stats['cc0']}")
        if failures:
            print(f"languages below {MIN_PAIRS} pairs: {failures}", file=sys.stderr)
            return 1
        return 0
    finally:
        if args.keep_raw:
            print(f"raw downloads kept in {work}")
        else:
            tmp_ctx.cleanup()
            print("raw downloads deleted")


if __name__ == "__main__":
    sys.exit(main())