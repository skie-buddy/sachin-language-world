#!/usr/bin/env python3
"""Import Kaikki/Wiktextract (Wiktionary) datasets for Sachin Language World.

v2: streams each per-language JSONL.gz dump from kaikki.org (the raw dump is
never written to disk), keeps headwords in the top of the FrequencyWords 2018
list, tags each entry with a CEFR level estimated from its frequency rank,
and writes level chunks plus a verb-conjugation file:

    data/imported/{de,es,fr,it}-{A1,A2,B1,B2,C1,C2}.json
    data/imported/{de,es,fr,it}-extra-{1,2,...}.json   (rank beyond C2 band)
    data/imported/conj-{de,es,fr,it}.json              (top verbs, forms)

Level method: no clearly openly-licensed official CEFR word list was found
for de/es/fr/it (e.g. the Goethe-Institut Wortlisten are copyrighted, free to
download but not licensed for republication), so levels are a
"frequency-based estimate, not official CEFR", derived from FrequencyWords
rank bands: A1 1-1000, A2 1001-2000, B1 2001-4000, B2 4001-6000,
C1 6001-9000, C2 9001-12000, extra (level "") beyond 12000.

Entry shape (fields): [headword, reading (IPA), gloss, pos, rank, source_id,
meta {article/gender/plural/feminine}, level]. Sorted by rank within chunk.
Each chunk <= 2 MB. The old single-file {lang}.json and any stale chunks are
deleted. manifest.json is NOT touched here; the coordinator regenerates it.

Sources / licences:
  - Kaikki / Wiktextract (Wiktionary content), CC BY-SA 4.0
    https://kaikki.org/dictionary/<Language>/
  - FrequencyWords (hermitdave), content CC BY-SA 4.0
    https://github.com/hermitdave/FrequencyWords

Stdlib only. Usage:
  python3 scripts/import_kaikki.py de [--freq-limit 30000] [--limit 16000]
                                      [--conj-limit 1000]
  python3 scripts/import_kaikki.py all
"""
import argparse
import datetime
import email.utils
import gzip
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "imported"

LANGS = {
    "de": "German",
    "es": "Spanish",
    "fr": "French",
    "it": "Italian",
}
KAIKKI_URL = "https://kaikki.org/dictionary/{name}/kaikki.org-dictionary-{name}.jsonl.gz"
FREQ_URL = ("https://raw.githubusercontent.com/hermitdave/FrequencyWords/"
            "master/content/2018/{code}/{code}_50k.txt")

MAX_CHUNK_BYTES = 2 * 1024 * 1024
EXTRA_CHUNK_ENTRIES = 6000
LEVEL_BANDS = [("A1", 1000), ("A2", 2000), ("B1", 4000),
               ("B2", 6000), ("C1", 9000), ("C2", 12000)]
LEVEL_METHOD = ("frequency-based estimate, not official CEFR: "
                "A1 ranks 1-1000, A2 1001-2000, B1 2001-4000, "
                "B2 4001-6000, C1 6001-9000, C2 9001-12000 "
                "(FrequencyWords 2018 rank); beyond 12000 = extra, level ''")

# POS that are not learner vocabulary.
EXCLUDE_POS = {"character", "prefix", "suffix", "infix", "interfix", "root",
               "diacritic", "punct", "symbol", "romanization", "name",
               "abbrev", "initialism", "contraction"}
# Glosses that merely point at another lemma (inflected forms etc.).
FORM_OF_RE = re.compile(
    r"^(inflection|plural|singular|feminine|masculine|neuter|genitive|dative|"
    r"accusative|nominative|past participle|present participle|gerund|"
    r"first-person|second-person|third-person|alternative form|obsolete form|"
    r"misspelling|synonym) of\b", re.IGNORECASE)
# Proper-name glosses that slip through with a content POS.
PROPER_NAME_RE = re.compile(
    r"^(a|the) (male|female|unisex) given name\b|^a surname\b|"
    r"^a (city|town|village|municipality|river|mountain) (in|of)\b",
    re.IGNORECASE)
GENDER_TAGS = {"masculine": "m", "feminine": "f", "neuter": "n"}
# Letter-name homographs of function words (es de = letter D, it mi = mu)
# inherit the function word's rank; they are not learner vocabulary.
LETTER_NAME_RE = re.compile(
    r"name of the .*letter|(Greek|Hebrew|Latin[- ]script) letter", re.IGNORECASE)
DE_ARTICLE = {"m": "der", "f": "die", "n": "das"}
# Cheap prefilter: Kaikki lines start {"word": "...", ...}; only JSON-parse
# lines whose headword is in the frequency list.
WORD_RE = re.compile(rb'^\{"word": "((?:[^"\\]|\\.)*)"')


def level_for_rank(rank):
    for level, max_rank in LEVEL_BANDS:
        if rank <= max_rank:
            return level
    return ""


def fetch_frequency(code, limit):
    """Return {lowercased word: rank} for the top `limit` FrequencyWords rows."""
    url = FREQ_URL.format(code=code)
    ranks = {}
    with urllib.request.urlopen(url, timeout=60) as resp:
        for i, raw in enumerate(resp, start=1):
            if i > limit:
                break
            parts = raw.decode("utf-8", "replace").split()
            if not parts:
                continue
            word = parts[0].lower()
            if word not in ranks:
                ranks[word] = i
    return ranks


def clean_gloss(entry):
    """First real sense gloss, whitespace-collapsed, <=120 chars. '' if none."""
    for sense in entry.get("senses") or []:
        tags = sense.get("tags") or []
        if "form-of" in tags or "alt-of" in tags:
            continue
        if "obsolete" in tags or "archaic" in tags:
            continue
        for gloss in sense.get("glosses") or []:
            gloss = re.sub(r"\s+", " ", gloss).strip()
            if not gloss or FORM_OF_RE.match(gloss):
                continue
            if len(gloss) > 120:
                gloss = gloss[:119].rsplit(" ", 1)[0].rstrip(",;:") + "…"
            return gloss
    return ""


def extract_ipa(entry):
    ipas = [s["ipa"] for s in entry.get("sounds") or []
            if isinstance(s, dict) and s.get("ipa")]
    if not ipas:
        return ""
    for ipa in ipas:  # prefer phonemic /.../ over phonetic [...]
        if ipa.startswith("/"):
            return ipa
    ipa = ipas[0]
    if ipa.startswith("[") and ipa.endswith("]"):
        ipa = "/" + ipa[1:-1] + "/"
    return ipa


def extract_gender(code, entry):
    if entry.get("pos") != "noun":
        return ""
    # Head-template first arg: de "n,,^er", es/fr/it "f", "m-p", "mf", ...
    for tmpl in entry.get("head_templates") or []:
        arg = str((tmpl.get("args") or {}).get("1", "")).strip()
        m = re.match(r"^(mf|m|f|n)\b", arg)
        if m:
            return "m/f" if m.group(1) == "mf" else m.group(1)
    for sense in entry.get("senses") or []:
        found = [GENDER_TAGS[t] for t in sense.get("tags") or [] if t in GENDER_TAGS]
        if found:
            return found[0]
    return ""


def extract_form(entry, want_tags, forbid_tags=()):
    """First form whose tags include all want_tags and none of forbid_tags."""
    fallback = ""
    for form in entry.get("forms") or []:
        tags = set(form.get("tags") or [])
        value = (form.get("form") or "").strip()
        if not value or " " in value or value in ("-", "—"):
            continue
        if tags & set(forbid_tags):
            continue
        if set(want_tags) <= tags:
            if tags == set(want_tags):
                return value
            fallback = fallback or value
    return fallback


def build_meta(code, entry):
    meta = {}
    gender = extract_gender(code, entry)
    if gender:
        meta["gender"] = gender
        if code == "de" and gender in DE_ARTICLE:
            meta["article"] = DE_ARTICLE[gender]
    if entry.get("pos") == "noun":
        plural = extract_form(entry, ["plural"],
                              forbid_tags=["definite", "diminutive", "alternative"])
        if plural and plural != entry.get("word"):
            meta["plural"] = plural
    if entry.get("pos") in ("adj", "noun"):
        feminine = extract_form(entry, ["feminine"],
                                forbid_tags=["plural", "diminutive", "alternative"])
        if feminine and feminine != entry.get("word"):
            meta["feminine"] = feminine
    # Keep a stable, spec-shaped key order.
    order = ["article", "gender", "plural", "feminine"]
    return {k: meta[k] for k in order if k in meta}


# --- verb conjugation extraction -------------------------------------------
PERSON_TAGS = {"first-person": "1", "second-person": "2", "third-person": "3"}
NUMBER_TAGS = {"singular": "sg", "plural": "pl"}
# Tense/mood tags kept, in display/priority order. "past" covers de Präteritum
# and fr/it passé simple / passato remoto (tagged past/historic variants).
TENSE_ORDER = ["present", "imperfect", "preterite", "past", "future",
               "conditional", "pluperfect"]
MOOD_ORDER = ["indicative", "subjunctive", "imperative"]
FORM_FORBID = {"table-tags", "inflection-template", "romanization",
               "alternative", "obsolete", "archaic", "dated", "rare",
               "dialectal", "definite", "indefinite", "compound",
               "multiword-construction", "error-unrecognized-form",
               "voseo", "formal", "negative", "literary", "canonical",
               "second-person-semantically"}
MAX_FORMS = 40


def form_key(tags):
    """Compact key like '1sg-present-indicative', 'past-participle', or None
    if the form is not a useful learner form."""
    tagset = set(tags)
    if tagset & FORM_FORBID:
        return None
    if "infinitive" in tagset:
        return "infinitive"
    if "past-participle" in tagset or ("participle" in tagset and "past" in tagset):
        return "past-participle"
    if "present-participle" in tagset or ("participle" in tagset and "present" in tagset):
        return "present-participle"
    if "gerund" in tagset:
        return "gerund"
    if "auxiliary" in tagset:
        return "auxiliary"
    person = next((PERSON_TAGS[t] for t in tags if t in PERSON_TAGS), "")
    number = next((NUMBER_TAGS[t] for t in tags if t in NUMBER_TAGS), "")
    if not person or not number:
        return None
    tense = next((t for t in TENSE_ORDER if t in tagset), "")
    mood = next((t for t in MOOD_ORDER if t in tagset), "")
    pn = f"{person}{number}"
    if mood == "imperative":
        return f"{pn}-imperative"
    if tense and (mood or tense == "conditional"):
        return "-".join([pn, tense] + ([mood] if mood else []))
    if mood == "subjunctive" and not tense:  # de Konjunktiv I
        return f"{pn}-subjunctive"
    return None


def form_priority(key):
    """Usefulness order; the ~40-form cap drops the least useful first."""
    if key == "infinitive":
        return (0, 9, key)
    if key in ("past-participle", "gerund", "auxiliary", "present-participle"):
        return (1, 9, key)
    if key.endswith("-present-indicative"):
        group = 2
    elif key.endswith(("-preterite-indicative", "-past-indicative")):
        group = 3
    elif key.endswith("-imperfect-indicative"):
        group = 4
    elif key.endswith("-future-indicative"):
        group = 5
    elif "conditional" in key:
        group = 6
    elif key.endswith("-present-subjunctive") or re.fullmatch(r"\d(sg|pl)-subjunctive", key):
        group = 7
    elif key.endswith("-imperative"):
        group = 8
    else:  # imperfect/past subjunctive etc.
        group = 9
    m = re.match(r"(\d)(sg|pl)-", key)
    person_i = {(1, "sg"): 0, (2, "sg"): 1, (3, "sg"): 2,
                (1, "pl"): 3, (2, "pl"): 4, (3, "pl"): 5}.get(
                    (int(m.group(1)), m.group(2)), 9) if m else 9
    return (group, person_i, key)


def extract_conjugations(code, entry):
    forms = {}
    for form in entry.get("forms") or []:
        value = (form.get("form") or "").strip()
        if code == "it":
            # Italian Kaikki forms carry stress marks (fàccio); the link
            # target is the plain spelling (faccio). Legit final accents
            # (farò, è) have no plain link target and are kept.
            links = form.get("links") or []
            if links and len(links[0]) > 1 and links[0][1]:
                value = str(links[0][1]).split("#")[0].strip()
        if not value or " " in value or value in ("-", "—"):
            continue
        key = form_key(form.get("tags") or [])
        if key is None:
            continue
        # First variant wins: Kaikki lists the standard conjugation table
        # before archaic/clipped/voseo/enclitic alternates (it fo, es sos,
        # sernos), so later variants for a key are ignored.
        if key not in forms:
            forms[key] = value
    if "infinitive" not in forms and entry.get("word"):
        forms["infinitive"] = entry["word"]
    ordered = sorted(forms.items(), key=lambda kv: form_priority(kv[0]))
    return dict(ordered[:MAX_FORMS])


def richness(entry, gloss, ipa, meta):
    return (bool(ipa) * 2 + len(meta) * 2 + min(len(entry.get("senses") or []), 5)
            + min(len(gloss), 60) / 60.0)


def write_pack(path, pack):
    path.write_text(json.dumps(pack, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8")
    size = path.stat().st_size
    if size > MAX_CHUNK_BYTES:
        raise RuntimeError(f"{path.name} is {size} bytes (>2 MB limit)")
    return size


def base_pack(code, name, version):
    return {
        "language": code,
        "source": "Kaikki / Wiktextract (Wiktionary)",
        "source_url": f"https://kaikki.org/dictionary/{name}/",
        "license": "CC BY-SA 4.0",
        "attribution": "Wiktionary contributors via Wiktextract/Kaikki",
        "version": version or datetime.date.today().isoformat(),
        "imported_at": datetime.date.today().isoformat(),
        "frequency_source": "FrequencyWords (CC BY-SA 4.0)",
        "level_method": LEVEL_METHOD,
    }


def import_language(code, freq_limit, limit, conj_limit):
    name = LANGS[code]
    ranks = fetch_frequency(code, freq_limit)
    print(f"[{code}] frequency words (top {freq_limit}): {len(ranks)}", flush=True)

    url = KAIKKI_URL.format(name=name)
    best = {}  # (word, pos) -> (richness, row, conjugations-or-None)
    scanned = matched = 0
    version = ""
    with urllib.request.urlopen(url, timeout=120) as resp:
        last_mod = resp.headers.get("Last-Modified")
        if last_mod:
            version = email.utils.parsedate_to_datetime(last_mod).date().isoformat()
        with gzip.GzipFile(fileobj=resp) as gz:
            for line in gz:
                scanned += 1
                m = WORD_RE.match(line)
                if m:
                    try:
                        word = json.loads(b'"' + m.group(1) + b'"')
                    except ValueError:
                        continue
                    if word.lower() not in ranks:
                        continue
                try:
                    entry = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                word = entry.get("word") or ""
                rank = ranks.get(word.lower())
                if rank is None or entry.get("lang_code") not in (code, None):
                    continue
                pos = entry.get("pos") or ""
                if not pos or pos in EXCLUDE_POS or " " in word:
                    continue
                gloss = clean_gloss(entry)
                if (not gloss or len(word) == 1 or LETTER_NAME_RE.search(gloss)
                        or PROPER_NAME_RE.search(gloss)):
                    continue
                matched += 1
                ipa = extract_ipa(entry)
                meta = build_meta(code, entry)
                row = [word, ipa, gloss, pos, rank,
                       f"{code}:{word}:{pos}", meta, level_for_rank(rank)]
                key = (word, pos)
                score = richness(entry, gloss, ipa, meta)
                if key not in best or score > best[key][0]:
                    conj = extract_conjugations(code, entry) if pos == "verb" else None
                    best[key] = (score, row, conj)
    print(f"[{code}] scanned {scanned} dump entries, {matched} candidate rows, "
          f"{len(best)} unique word+pos", flush=True)

    items = list(best.values())
    # Case-folded matching inflates capitalised lexemes that share spelling
    # with a lowercase function word (de Ich/ich, Es/es): their frequency
    # rank really belongs to the function word, so drop the capitalised
    # variant when the exact-lowercase function word also matched.
    function_pos = {"pron", "det", "prep", "conj", "particle", "interj",
                    "article", "num"}
    lower_function = {r[0] for _, r, _ in items
                      if r[0] == r[0].lower() and r[3] in function_pos}
    items = [it for it in items
             if not (it[1][0] != it[1][0].lower()
                     and it[1][0].lower() in lower_function)]
    # All POS kept (function words are core A1 vocabulary); best by rank.
    items.sort(key=lambda it: (it[1][4], it[1][0].lower(), it[1][3]))
    selected = items[:limit]
    rows = [r for _, r, _ in selected]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Delete the old single file and any stale chunks for this language.
    for stale in [OUT_DIR / f"{code}.json",
                  *OUT_DIR.glob(f"{code}-[A-C][12].json"),
                  *OUT_DIR.glob(f"{code}-extra-*.json"),
                  OUT_DIR / f"conj-{code}.json",
                  *OUT_DIR.glob(f"conj-{code}-*.json")]:
        if stale.exists():
            stale.unlink()

    fields = ["headword", "reading", "gloss", "pos", "rank",
              "source_id", "meta", "level"]
    by_level = {level: [] for level, _ in LEVEL_BANDS}
    extra = []
    for row in rows:
        (by_level[row[7]] if row[7] else extra).append(row)

    written = []
    for level, _ in LEVEL_BANDS:
        chunk = by_level[level]
        pack = {**base_pack(code, name, version), "level": level,
                "count": len(chunk), "fields": fields, "entries": chunk}
        path = OUT_DIR / f"{code}-{level}.json"
        size = write_pack(path, pack)
        written.append((path.name, len(chunk), size))
    for i in range(0, len(extra), EXTRA_CHUNK_ENTRIES):
        chunk = extra[i:i + EXTRA_CHUNK_ENTRIES]
        pack = {**base_pack(code, name, version), "level": "",
                "count": len(chunk), "fields": fields, "entries": chunk}
        path = OUT_DIR / f"{code}-extra-{i // EXTRA_CHUNK_ENTRIES + 1}.json"
        size = write_pack(path, pack)
        written.append((path.name, len(chunk), size))

    # Conjugations: top verbs by rank among the selected entries.
    verbs = []
    for _, row, conj in selected:
        if row[3] != "verb" or not conj or len(conj) < 3:
            continue
        verbs.append({
            "infinitive": row[0],
            "gloss": row[2],
            "level": row[7],
            "rank": row[4],
            "source_id": row[5],
            "forms": conj,
        })
        if len(verbs) >= conj_limit:
            break
    conj_pack = {
        "language": code,
        "source": "Kaikki / Wiktextract (Wiktionary)",
        "source_url": f"https://kaikki.org/dictionary/{name}/",
        "license": "CC BY-SA 4.0",
        "attribution": "Wiktionary contributors via Wiktextract/Kaikki",
        "version": version or datetime.date.today().isoformat(),
        "imported_at": datetime.date.today().isoformat(),
        "level_method": LEVEL_METHOD,
        "count": len(verbs),
        "verbs": verbs,
    }
    conj_path = OUT_DIR / f"conj-{code}.json"
    conj_size = write_pack(conj_path, conj_pack)
    written.append((conj_path.name, len(verbs), conj_size))

    nouns = [r for r in rows if r[3] == "noun"]
    gender_pct = (100.0 * sum(1 for r in nouns if r[6].get("gender")) / len(nouns)
                  if nouns else 0.0)
    ipa_pct = 100.0 * sum(1 for r in rows if r[1]) / max(len(rows), 1)
    print(f"[{code}] total={len(rows)} version={version} nouns={len(nouns)} "
          f"gender_cov={gender_pct:.1f}% ipa_cov={ipa_pct:.1f}% "
          f"verbs={len(verbs)}", flush=True)
    for fname, count, size in written:
        print(f"[{code}]   {fname} count={count} bytes={size}", flush=True)
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("language", choices=[*LANGS, "all"],
                        help="language code (de/es/fr/it) or 'all'")
    parser.add_argument("--freq-limit", type=int, default=30000,
                        help="consider headwords in the frequency top N (default 30000)")
    parser.add_argument("--limit", type=int, default=16000,
                        help="keep at most N entries, best by rank (default 16000)")
    parser.add_argument("--conj-limit", type=int, default=1000,
                        help="verbs in conj-{lang}.json, best by rank (default 1000)")
    args = parser.parse_args(argv)
    codes = list(LANGS) if args.language == "all" else [args.language]
    for code in codes:
        import_language(code, args.freq_limit, args.limit, args.conj_limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())