#!/usr/bin/env python3
"""Import the full Mandarin dataset: CC-CEDICT + HSK 3.0 levels + hanzi set.

Downloads (into a temporary directory that is deleted on exit -- no raw
downloads are kept):
  * CC-CEDICT (MDBG export, CC BY-SA 4.0), full release
    https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz
  * FrequencyWords zh_cn full list (content CC BY-SA 4.0), for ranking
    https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/
        content/2018/zh_cn/zh_cn_full.txt
    (fallback: the zh_cn_50k list v1 used)
  * Complete HSK Vocabulary (MIT), HSK 3.0 exclusive wordlists, pinned commit
    https://github.com/drkameleon/complete-hsk-vocabulary
    wordlists/exclusive/new/{1..7}.json -- "new-7" is the official combined
    HSK 7-9 band; it is split into HSK7/HSK8/HSK9 here by frequency rank
    (equal thirds). That split is an estimate, not an official division.

Writes (data/imported/; manifest.json is NOT touched -- the coordinator
regenerates it from the chunk files + report):
  * zh-HSK1.json ... zh-HSK9.json   levelled entries, one file per level
  * zh-extra-1.json, zh-extra-2...  unlevelled remainder, rank order
  * hanzi-1.json, hanzi-2...        unique hanzi from the imported entries
  * deletes the v1 zh.json and any stale zh-*/hanzi-* chunks from prior runs

Word entry layout (see "fields" in each chunk):
  [headword, reading, gloss, pos, rank, source_id, meta, level]
  headword  simplified characters (one entry per unique simplified headword;
            where CC-CEDICT lists several readings, the most learner-useful
            one is kept -- see _candidate_score)
  reading   pinyin with tone marks, converted here from numbered pinyin
  gloss     first two CC-CEDICT definitions joined with "; ", capped at
            120 chars (CL:... classifier notes move to meta.classifier)
  pos       "" -- CC-CEDICT has no part of speech; never invented
  rank      position in the FrequencyWords zh_cn list (1 = most frequent);
            words absent from that list get 1,000,000 + a sequential
            ordering key (by headword length, then headword) so they sort
            after every ranked word -- those values are sort keys, not
            measured frequency ranks
  source_id simplified + traditional (stable across re-imports)
  meta      {"traditional": ...} only when it differs from the headword,
            plus {"classifier": ...} when CC-CEDICT gives one
  level     "HSK1".."HSK9" or "" (unlevelled, in zh-extra-* chunks)

HSK words with no CC-CEDICT headword (a few dozen) are still included in
their level chunk, built from the Complete HSK Vocabulary form data
(pinyin/meanings/traditional/classifiers) so no level list has holes.

Hanzi entry layout:
  [char, pinyin, meaning, strokes, freq_rank, level, source_id]
  char      every unique CJK character in the imported headwords
  pinyin    tone-mark reading of the best single-character CC-CEDICT entry
            ("" for the handful of characters with no such entry)
  meaning   first gloss of that entry, capped at 80 chars ("" if none)
  strokes    null -- no clearly-licensed stroke dataset is used; not guessed
  freq_rank sequential 1..N derived rank: characters are ordered by their
            own FrequencyWords position when listed, else by the best
            (lowest) FrequencyWords position of an imported word containing
            them, else last (then by character)
  level     earliest HSK level of a levelled word containing the character,
            or "" if it appears in no levelled word
  source_id the character itself

Standard library only. Run:  python3 scripts/import_cedict.py
"""

import gzip
import json
import re
import sys
import tempfile
import urllib.request
from collections import Counter, defaultdict
from datetime import date, timezone, datetime
from pathlib import Path

CEDICT_URL = (
    "https://www.mdbg.net/chinese/export/cedict/"
    "cedict_1_0_ts_utf-8_mdbg.txt.gz"
)
FREQUENCY_URLS = [
    "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/"
    "content/2018/zh_cn/zh_cn_full.txt",
    "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/"
    "content/2018/zh_cn/zh_cn_50k.txt",
]
# Complete HSK Vocabulary, pinned so re-runs reproduce the same level lists.
HSK_COMMIT = "7ac65bf1a6387d35f1ade478906172a19311c7f9"
HSK_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/drkameleon/complete-hsk-vocabulary/"
    + HSK_COMMIT
    + "/wordlists/exclusive/new/{n}.json"
)
GLOSS_CAP = 120
HANZI_MEANING_CAP = 80
UNRANKED_BASE = 1_000_000
CHUNK_TARGET_BYTES = 1_750_000   # aim well under the 2 MB chunk limit
CHUNK_MAX_BYTES = 2_000_000

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "imported"

WORD_FIELDS = ["headword", "reading", "gloss", "pos", "rank",
               "source_id", "meta", "level"]
HANZI_FIELDS = ["char", "pinyin", "meaning", "strokes", "freq_rank",
                "level", "source_id"]

FREQUENCY_SOURCE = {
    "name": "FrequencyWords (hermitdave)",
    "url": "https://github.com/hermitdave/FrequencyWords",
    "license": "CC BY-SA 4.0",
    "attribution": (
        "Frequency ranking from FrequencyWords by hermitdave "
        "(content CC BY-SA 4.0), derived from OpenSubtitles"
    ),
}
LEVEL_SOURCE = {
    "name": "Complete HSK Vocabulary (drkameleon)",
    "url": "https://github.com/drkameleon/complete-hsk-vocabulary",
    "commit": HSK_COMMIT,
    "license": "MIT",
    "attribution": (
        "HSK 3.0 level lists from Complete HSK Vocabulary by Yanis "
        "Zafirópulos (drkameleon), MIT License"
    ),
    "note": (
        "Levels 1-6 are the source's exclusive HSK 3.0 lists. Official "
        "HSK 7-9 is one combined band (source list 'new-7'); HSK7/HSK8/"
        "HSK9 here are an estimated split of that band into equal thirds "
        "by frequency rank, not an official division."
    ),
}

# ---------------------------------------------------------------- pinyin ---

_TONE_MARKS = {
    "a": "āáǎà", "e": "ēéěè", "i": "īíǐì",
    "o": "ōóǒò", "u": "ūúǔù", "ü": "ǖǘǚǜ",
    "A": "ĀÁǍÀ", "E": "ĒÉĚÈ", "I": "ĪÍǏÌ",
    "O": "ŌÓǑÒ", "U": "ŪÚǓÙ", "Ü": "ǕǗǙǛ",
}
_VOWELS = "aeiouüAEIOUÜ"


def _tone_syllable(syllable: str) -> str:
    """Convert one numbered-pinyin syllable (e.g. 'xue2', 'nu:3') to tone marks."""
    m = re.match(r"^(.*?)([1-5])$", syllable)
    if not m:
        # No tone digit (e.g. the erhua 'r' or a separator): just normalise ü.
        return syllable.replace("u:", "ü").replace("U:", "Ü").replace("v", "ü")
    body, tone = m.group(1), int(m.group(2))
    body = body.replace("u:", "ü").replace("U:", "Ü").replace("v", "ü")
    if tone == 5:  # neutral tone: no mark
        return body
    # Tone-mark placement: 'a'/'e' wins, then 'ou' -> 'o', else last vowel.
    idx = -1
    for ch in "aAeE":
        if ch in body:
            idx = body.index(ch)
            break
    if idx < 0 and "ou" in body.lower():
        idx = body.lower().index("ou")
    if idx < 0:
        for i in range(len(body) - 1, -1, -1):
            if body[i] in _VOWELS:
                idx = i
                break
    if idx < 0:  # syllabic consonant (m, ng, r ...): nothing to mark
        return body
    marked = _TONE_MARKS[body[idx]][tone - 1]
    return body[:idx] + marked + body[idx + 1:]


def pinyin_tone_marks(numbered: str) -> str:
    """'Zhong1 guo2' -> 'Zhōngguó'; syllables are joined without spaces."""
    parts = []
    for token in numbered.split():
        # A token may contain an apostrophe joining syllables (Xi1'an1).
        parts.append("'".join(_tone_syllable(s) for s in token.split("'")))
    return "".join(parts)


# --------------------------------------------------------------- CEDICT ----

_LINE_RE = re.compile(r"^(\S+) (\S+) \[([^\]]*)\] /(.*)/\s*$")


def parse_cedict(text: str):
    """Return (header_dict, {simplified: [entry, ...]}, parsed_line_count)."""
    header = {}
    by_simplified = defaultdict(list)
    lines = 0
    for line in text.splitlines():
        if line.startswith("#"):
            m = re.match(r"#!\s*([^=]+)=(.*)$", line)
            if m:
                header[m.group(1).strip()] = m.group(2).strip()
            continue
        m = _LINE_RE.match(line)
        if not m:
            continue
        lines += 1
        traditional, simplified, pinyin, defs_raw = m.groups()
        definitions = [d.strip() for d in defs_raw.split("/") if d.strip()]
        if not definitions:
            continue
        by_simplified[simplified].append({
            "traditional": traditional,
            "simplified": simplified,
            "pinyin_numbered": pinyin,
            "definitions": definitions,
        })
    return header, by_simplified, lines


def _parse_classifier_list(raw: str):
    """'個|个[ge4],位[wei4]' -> ['个', '位'] (simplified, pinyin dropped)."""
    out = []
    for part in raw.split(","):
        part = re.sub(r"\[[^\]]*\]", "", part).strip()
        if "|" in part:  # traditional|simplified -> keep simplified
            part = part.split("|")[-1]
        if part:
            out.append(part)
    return out


def split_classifier(definitions):
    """Separate CL:... notes from glosses.

    Handles both standalone 'CL:...' definitions and embedded notes such as
    'computer (CL:臺|台[tai2])'. Returns (glosses, classifier_or_None) where
    classifier is the simplified classifier characters, e.g. '个, 位'.
    """
    glosses, classifiers = [], []
    for d in definitions:
        if d.startswith("CL:"):
            classifiers.extend(_parse_classifier_list(d[3:]))
            continue
        for raw in re.findall(r"\(CL:([^)]*)\)", d):
            classifiers.extend(_parse_classifier_list(raw))
        d = re.sub(r"\s*\(CL:[^)]*\)", "", d).strip(" ;")
        if d:
            glosses.append(d)
    return glosses, (", ".join(classifiers) if classifiers else None)


# Common polyphonic characters: the reading a learner meets first when the
# character stands alone. Only used to break ties between CEDICT entries.
_PREFERRED_READING = {
    "行": "xing2", "重": "zhong4", "为": "wei4", "还": "hai2",
    "长": "chang2", "乐": "le4", "着": "zhe5", "发": "fa1",
    "干": "gan1", "种": "zhong3", "少": "shao3", "好": "hao3",
    "教": "jiao1", "觉": "jue2", "空": "kong1", "都": "dou1",
    "得": "de2", "地": "de5", "了": "le5", "的": "de5",
    "吗": "ma5", "吧": "ba5", "呢": "ne5", "啊": "a5", "哦": "o5",
    "么": "me5", "哪": "na3", "那": "na4", "这": "zhe4", "给": "gei3",
    "和": "he2", "只": "zhi3", "中": "zhong1", "难": "nan2",
    "过": "guo4", "当": "dang1", "应": "ying1", "答": "da2",
    "系": "xi4", "结": "jie2",
}


def _candidate_score(entry) -> float:
    """Lower is better. Penalises surnames, variants and proper-name senses."""
    glosses, _ = split_classifier(entry["definitions"])
    if not glosses:
        return 100.0
    score = 0.0
    first = glosses[0].lower()
    if all(g.lower().startswith("surname") for g in glosses):
        score += 50
    elif first.startswith("surname"):
        score += 20
    if first.startswith(("variant of", "old variant of", "see ", "see also")):
        score += 15
    if first.startswith("used in"):
        score += 8
    if first.startswith("abbr."):
        score += 4
    # Capitalised pinyin marks a proper name in CEDICT; prefer common senses
    # when both exist (e.g. 王 wang2 'king' over Wang2 surname), but a lone
    # proper entry (中国 Zhong1 guo2) is still kept.
    if entry["pinyin_numbered"][:1].isupper():
        score += 3
    preferred = _PREFERRED_READING.get(entry["simplified"])
    if preferred and entry["pinyin_numbered"] == preferred:
        score -= 10
    score -= min(len(glosses), 4) * 0.1  # richer entries slightly preferred
    return score


def weak_entry_kind(entry):
    """Classify entries that make poor flashcards (still imported in extra).

    Returns 'surname' / 'person-name' / 'cross-reference' / 'no-gloss' / None.
    """
    glosses, _ = split_classifier(entry["definitions"])
    if not glosses:
        return "no-gloss"
    if all(g.lower().startswith("surname") for g in glosses):
        return "surname"
    if all("(name)" in g for g in glosses):
        return "person-name"
    if all(g.lower().startswith(("variant of", "old variant of", "see "))
           for g in glosses):
        return "cross-reference"
    return None


def cap_text(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    cut = text[:cap - 1]
    for sep in ("; ", " "):
        idx = cut.rfind(sep)
        if idx >= cap // 2:
            cut = cut[:idx]
            break
    return cut.rstrip(" ;,") + "…"


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x3400 <= o <= 0x4DBF or 0x4E00 <= o <= 0x9FFF
            or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x323AF)


# ------------------------------------------------------------- downloads ---

def fetch(url: str) -> bytes:
    req = urllib.request.Request(
        url, headers={"User-Agent": "SachinLanguageWorld-importer/2.0 (stdlib)"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def fetch_first(urls):
    """Return (url_used, bytes) for the first URL that downloads."""
    errors = []
    for url in urls:
        try:
            return url, fetch(url)
        except Exception as exc:  # noqa: BLE001 - report and try fallback
            errors.append(f"{url}: {exc}")
    raise RuntimeError("all downloads failed:\n" + "\n".join(errors))


# ----------------------------------------------------------------- build ---

def build(cedict_text, frequency_text, frequency_url, hsk_lists):
    """hsk_lists: {1..7: [complete-hsk entry dicts]} (7 = combined 7-9 band).

    Returns (chunks, stats) where chunks is [(filename, pack_dict), ...].
    """
    header, by_simplified, cedict_lines = parse_cedict(cedict_text)

    version_bits = []
    if header.get("version"):
        v = header["version"]
        if header.get("subversion"):
            v += "." + header["subversion"]
        version_bits.append(v)
    if header.get("date"):
        version_bits.append(header["date"])
    version = " ".join(version_bits) or "unknown (no header version/date)"
    imported_at = datetime.now(timezone.utc).date().isoformat()

    # Frequency positions (first occurrence wins).
    freq_rank = {}
    for pos, line in enumerate(frequency_text.splitlines(), start=1):
        parts = line.split()
        if parts and parts[0] not in freq_rank:
            freq_rank[parts[0]] = pos

    # HSK level per word; the combined 7-9 band is split further below,
    # once ranks exist. Later lists never override an earlier level.
    hsk_source_counts = {}
    level_of = {}
    hsk_only_forms = {}
    for n in range(1, 8):
        words = []
        for item in hsk_lists[n]:
            word = item.get("simplified", "").strip()
            if word and word not in level_of:
                level_of[word] = n
                words.append(word)
                if word not in by_simplified and item.get("forms"):
                    hsk_only_forms[word] = item["forms"][0]
        hsk_source_counts[n] = len(words)

    # One entry per unique simplified headword (best reading), plus HSK
    # words CC-CEDICT does not list at all.
    headwords = sorted(set(by_simplified) | set(hsk_only_forms))
    unranked = [w for w in headwords if w not in freq_rank]
    unranked.sort(key=lambda w: (len(w), w))
    rank_of = {w: freq_rank[w] for w in headwords if w in freq_rank}
    for i, w in enumerate(unranked, start=1):
        rank_of[w] = UNRANKED_BASE + i

    # Split the combined HSK 7-9 band into equal thirds by frequency rank.
    band = sorted((w for w, n in level_of.items() if n == 7),
                  key=lambda w: rank_of[w])
    third = (len(band) + 2) // 3
    for i, w in enumerate(band):
        level_of[w] = 7 + min(i // third, 2) if third else 7

    entries_by_level = defaultdict(list)
    weak_kinds = Counter()
    gloss_capped = 0
    for word in headwords:
        level_num = level_of.get(word)
        level = f"HSK{level_num}" if level_num else ""
        if word in by_simplified:
            best = min(by_simplified[word], key=_candidate_score)
            kind = weak_entry_kind(best)
            if kind:
                weak_kinds[kind] += 1
            glosses, classifier = split_classifier(best["definitions"])
            gloss = "; ".join(glosses[:2])
            reading = pinyin_tone_marks(best["pinyin_numbered"])
            traditional = best["traditional"]
        else:
            form = hsk_only_forms[word]
            numeric = form.get("transcriptions", {}).get("numeric", "")
            if re.search(r"[1-5]", numeric):
                reading = pinyin_tone_marks(numeric)
            else:
                reading = form.get("transcriptions", {}).get(
                    "pinyin", "").replace(" ", "")
            gloss = "; ".join(form.get("meanings", []))
            classifiers = form.get("classifiers") or []
            classifier = ", ".join(classifiers) if classifiers else None
            traditional = form.get("traditional", word)
        if len(gloss) > GLOSS_CAP:
            gloss_capped += 1
            gloss = cap_text(gloss, GLOSS_CAP)
        meta = {}
        if traditional != word:
            meta["traditional"] = traditional
        if classifier:
            meta["classifier"] = classifier
        entries_by_level[level].append([
            word, reading, gloss, "", rank_of[word],
            word + traditional, meta, level,
        ])

    frequency_source = dict(FREQUENCY_SOURCE, file_url=frequency_url)
    chunks = []

    def word_pack(level, entries):
        return {
            "language": "zh",
            "source": "CC-CEDICT",
            "source_url": "https://cc-cedict.org/",
            "license": "CC BY-SA 4.0",
            "attribution": (
                "CC-CEDICT, via MDBG; HSK levels from Complete HSK "
                "Vocabulary (MIT); frequency ranking from FrequencyWords "
                "(CC BY-SA 4.0)"
            ),
            "frequency_source": frequency_source,
            "level_source": LEVEL_SOURCE,
            "level": level,
            "version": version,
            "imported_at": imported_at,
            "count": len(entries),
            "fields": WORD_FIELDS,
            "entries": entries,
        }

    def add_chunked(stem, level, entries, pack_fn):
        """Split rank-sorted entries into <=CHUNK_TARGET_BYTES files.

        A single named chunk keeps the bare stem (zh-HSK1.json); split
        remainders are numbered (zh-extra-1.json, hanzi-1.json, ...).
        """
        groups, current, current_bytes = [], [], 4096  # header allowance
        for entry in entries:
            size = len(json.dumps(entry, ensure_ascii=False,
                                  separators=(",", ":")).encode()) + 1
            if current and current_bytes + size > CHUNK_TARGET_BYTES:
                groups.append(current)
                current, current_bytes = [], 4096
            current.append(entry)
            current_bytes += size
        if current or not groups:
            groups.append(current)
        numbered = stem.endswith("-") or len(groups) > 1
        names = []
        for i, group in enumerate(groups, start=1):
            name = f"{stem}{i}.json" if numbered else f"{stem}.json"
            pack = pack_fn(level, group)
            payload = json.dumps(pack, ensure_ascii=False,
                                 separators=(",", ":")).encode()
            if len(payload) > CHUNK_MAX_BYTES:
                raise RuntimeError(f"{name} too large: {len(payload)} bytes")
            chunks.append((name, pack, len(payload)))
            names.append(name)
        return names

    level_files = {}
    for n in range(1, 10):
        level = f"HSK{n}"
        entries = sorted(entries_by_level[level], key=lambda e: e[4])
        level_files[level] = add_chunked(
            f"zh-{level}", level, entries, word_pack)
    extra_entries = sorted(entries_by_level[""], key=lambda e: e[4])
    extra_files = add_chunked("zh-extra-", "", extra_entries, word_pack)

    # ---- hanzi set, derived from the imported headwords ------------------
    earliest_level = {}
    best_word_rank = {}
    all_chars = set()
    for level, entries in entries_by_level.items():
        level_num = int(level[3:]) if level else None
        for entry in entries:
            for ch in entry[0]:
                if not is_cjk(ch):
                    continue
                all_chars.add(ch)
                if level_num and (ch not in earliest_level
                                  or level_num < earliest_level[ch]):
                    earliest_level[ch] = level_num
                if entry[4] < UNRANKED_BASE and (
                        ch not in best_word_rank
                        or entry[4] < best_word_rank[ch]):
                    best_word_rank[ch] = entry[4]

    def hanzi_order_key(ch):
        if ch in freq_rank:
            return (0, freq_rank[ch], ch)
        if ch in best_word_rank:
            return (1, best_word_rank[ch], ch)
        return (2, 0, ch)

    hanzi_entries = []
    hanzi_level_counts = Counter()
    hanzi_no_entry = 0
    hanzi_weak_meaning = Counter()
    for seq, ch in enumerate(sorted(all_chars, key=hanzi_order_key), start=1):
        pinyin, meaning = "", ""
        if ch in by_simplified:
            best = min(by_simplified[ch], key=_candidate_score)
            kind = weak_entry_kind(best)
            if kind:
                hanzi_weak_meaning[kind] += 1
            glosses, _ = split_classifier(best["definitions"])
            pinyin = pinyin_tone_marks(best["pinyin_numbered"])
            meaning = cap_text(glosses[0], HANZI_MEANING_CAP) if glosses else ""
        else:
            hanzi_no_entry += 1
        level_num = earliest_level.get(ch)
        level = f"HSK{level_num}" if level_num else ""
        hanzi_level_counts[level or "unlevelled"] += 1
        hanzi_entries.append(
            [ch, pinyin, meaning, None, seq, level, ch])

    def hanzi_pack(_level, entries):
        return {
            "language": "zh",
            "source": "CC-CEDICT (character set derived)",
            "source_url": "https://cc-cedict.org/",
            "license": "CC BY-SA 4.0",
            "attribution": (
                "Character set, readings and meanings derived from "
                "CC-CEDICT, via MDBG; HSK levels from Complete HSK "
                "Vocabulary (MIT); frequency ordering from "
                "FrequencyWords (CC BY-SA 4.0)"
            ),
            "frequency_source": frequency_source,
            "level_source": LEVEL_SOURCE,
            "version": version,
            "imported_at": imported_at,
            "count": len(entries),
            "fields": HANZI_FIELDS,
            "entries": entries,
        }

    hanzi_files = add_chunked("hanzi-", "", hanzi_entries, hanzi_pack)

    stats = {
        "cedict_header": header,
        "cedict_version": version,
        "cedict_parsed_lines": cedict_lines,
        "cedict_unique_simplified": len(by_simplified),
        "multi_reading_headwords": sum(
            1 for v in by_simplified.values() if len(v) > 1),
        "collapsed_extra_readings": cedict_lines - len(by_simplified),
        "hsk_source_counts": {str(k): v for k, v in hsk_source_counts.items()},
        "hsk_words_not_in_cedict_added": len(hsk_only_forms),
        "hsk_7_9_band_split": {
            f"HSK{n}": len(entries_by_level[f"HSK{n}"]) for n in (7, 8, 9)},
        "level_counts": {f"HSK{n}": len(entries_by_level[f"HSK{n}"])
                         for n in range(1, 10)},
        "extra_count": len(extra_entries),
        "total_word_entries": sum(len(v) for v in entries_by_level.values()),
        "frequency_list_size": len(freq_rank),
        "frequency_url_used": frequency_url,
        "ranked_entries": len(headwords) - len(unranked),
        "unranked_entries": len(unranked),
        "weak_entries_included": dict(weak_kinds),
        "glosses_capped_at_120": gloss_capped,
        "level_files": level_files,
        "extra_files": extra_files,
        "hanzi_files": hanzi_files,
        "hanzi_total": len(hanzi_entries),
        "hanzi_level_counts": dict(hanzi_level_counts),
        "hanzi_without_single_char_entry": hanzi_no_entry,
        "hanzi_weak_meaning_kinds": dict(hanzi_weak_meaning),
        "chunks": [{"file": name, "count": pack["count"], "bytes": size}
                   for name, pack, size in chunks],
        "total_bytes": sum(size for _, _, size in chunks),
    }
    return chunks, stats


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Raw downloads live only in this temp dir and are deleted on exit.
    with tempfile.TemporaryDirectory(prefix="cedict-import-") as tmpdir:
        tmp = Path(tmpdir)
        cedict_gz = tmp / "cedict.txt.gz"
        cedict_gz.write_bytes(fetch(CEDICT_URL))
        with gzip.open(cedict_gz, "rt", encoding="utf-8") as fh:
            cedict_text = fh.read()

        frequency_url, frequency_bytes = fetch_first(FREQUENCY_URLS)
        (tmp / "frequency.txt").write_bytes(frequency_bytes)
        frequency_text = frequency_bytes.decode("utf-8")

        hsk_lists = {}
        for n in range(1, 8):
            raw = fetch(HSK_URL_TEMPLATE.format(n=n))
            (tmp / f"hsk-new-{n}.json").write_bytes(raw)
            hsk_lists[n] = json.loads(raw.decode("utf-8"))
    # temp dir (all raw downloads) deleted here

    chunks, stats = build(cedict_text, frequency_text, frequency_url,
                          hsk_lists)

    # Remove v1 pack + stale chunks from earlier runs of this importer.
    removed = []
    for stale in [OUT_DIR / "zh.json",
                  *OUT_DIR.glob("zh-HSK*.json"),
                  *OUT_DIR.glob("zh-extra-*.json"),
                  *OUT_DIR.glob("hanzi-*.json")]:
        if stale.exists():
            stale.unlink()
            removed.append(stale.name)
    for name, pack, _size in chunks:
        payload = json.dumps(pack, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")
        tmp_pack = OUT_DIR / (name + ".tmp")
        tmp_pack.write_bytes(payload)
        tmp_pack.replace(OUT_DIR / name)
    stats["removed_stale_files"] = removed
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
