# Sachin Language World

**One world. Six languages. One personal language teacher.**

Sachin Language World is a free, static, six-language learning website —
Japanese (JLPT N5–N1), Mandarin Chinese (HSK 1–9), German, Spanish, French
and Italian (CEFR A1–C2) — in one workspace with one progress system.
Full open datasets are imported and level-tagged, so every level of every
language shows its complete word list, grammar list and character set.
No account, no tracking; progress stays in your browser.

> Rename note: the product name is **Sachin Language World** only. The
> GitHub repository/URL rename (from the v1 repo slug) is handled
> separately at publish time; the folder name on disk is unchanged.

## What's inside (v2)

- **Vocabulary explorer** — full level lists with counts per level, search,
  starter pack merged in and labelled. Click any word for a rich detail
  page: meaning, reading, TTS, **similar words** (shared kanji/hanzi,
  same reading, word family), **kanji/hanzi breakdown**, **example
  sentences** with tap-any-word lookup, **grammar spotted** in the
  sentence, save to flashcards, practice typing it.
- **Grammar studio** — original grammar packs organised by level for every
  language (see counts below): explanations, examples, common errors,
  exercises.
- **Characters** — all 13,108 kanji (search, JLPT/grade/frequency filters,
  detail, flashcards), 10,768 hanzi with pinyin/HSK level, kana grids,
  pinyin/tones, IPA, and verb conjugation tables (1,000 verbs each for
  German/Spanish/French/Italian, from Kaikki forms data).
- **Typing practice + dictation** — type the word/sentence, listen and
  type; IME-friendly, instant feedback, score and streak.
- **Chat practice** — scripted practice partner per language/topic/level
  (clearly labelled: a practice bot, not AI), suggested replies, tap-word
  dictionary, plus a tutor prompt-builder handoff for real AI chat.
- **Reading mode** — graded readings + Tatoeba sentence reader; every word
  tappable, one-tap save unknown words, reading progress.
- **Flashcards (SM-2) + drills** drawn from the full level lists.
- **Exam-style practice** — original, unofficial, never copied exam content.
- **XP, streak, daily challenge** and per-level totals on the dashboard.
- Consistent level selector across Vocabulary / Grammar / Characters /
  Flashcards / Exam.

## Dataset counts (v2, imported 2026-12-15)

Chunked JSON in `data/imported/` (each chunk ≤2 MB, lazy-loaded per
language/level; `data/imported/manifest.json` is the register, regenerated
by `scripts/build_manifest.py`).

| Language | Vocab total | Per level | Extra (unlevelled) | Grammar | Characters |
|---|---|---|---|---|---|
| Japanese (JMdict, CC BY-SA 4.0) | 219,524 | N5 704 · N4 652 · N3 2,060 · N2 1,691 · N1 2,655 | 211,762 | 200 (40/level) | 13,108 kanji (KANJIDIC2) |
| Mandarin (CC-CEDICT, CC BY-SA 4.0) | 121,840 | HSK1 506 · HSK2 750 · HSK3 953 · HSK4 972 · HSK5 1,059 · HSK6 1,123 · HSK7 1,869 · HSK8 1,869 · HSK9 1,868 | 110,871 | 393 (42–47/level) | 10,768 hanzi |
| German (Kaikki, CC BY-SA 4.0) | 14,142 | A1 897 · A2 710 · B1 1,274 · B2 1,117 · C1 1,557 · C2 1,464 | 7,123 | 180 (30/level) | 1,000-verb conjugations |
| Spanish (Kaikki) | 11,913 | A1 911 · A2 668 · B1 1,094 · B2 924 · C1 1,300 · C2 1,236 | 5,780 | 180 | 1,000-verb conjugations |
| French (Kaikki) | 13,380 | A1 933 · A2 732 · B1 1,240 · B2 1,073 · C1 1,453 · C2 1,375 | 6,574 | 180 | 1,000-verb conjugations |
| Italian (Kaikki) | 14,219 | A1 923 · A2 741 · B1 1,237 · B2 1,081 · C1 1,578 · C2 1,462 | 7,197 | 180 | 1,000-verb conjugations |

Plus Tatoeba example sentences: 3,000 per language (18,000 total,
CC BY 2.0 FR, sentence IDs preserved), and original starter packs
(285 vocab, 13 readings). **Total vocabulary: 395,018 entries;
grammar: 1,313 points.**

### Level-tagging honesty

- **Japanese JLPT**: unofficial estimates from Jonathan Waller's
  tanos.co.uk lists (CC BY) via open-anki-jlpt-decks (MIT). Official JLPT
  publishes no vocabulary/grammar list.
- **Mandarin HSK**: Complete HSK Vocabulary (MIT). HSK 7–9 is one official
  combined band; the 7/8/9 split here is an estimate by frequency.
- **German/Spanish/French/Italian CEFR**: no clearly open-licensed
  official CEFR word list exists, so levels are **frequency-based
  estimates, not official CEFR** (A1 ranks 1–1000 … C2 9001–12000,
  FrequencyWords CC BY-SA).
- Grammar packs and starter packs are original project content
  (CC BY 4.0), **AI-assisted and not human-reviewed**
  (`ai_assisted: true`, `human_reviewed: false`).

Full register: [`ATTRIBUTION.md`](ATTRIBUTION.md) /
[`data/sources.json`](data/sources.json). CC BY-SA datasets keep their
licence (not MIT); code is MIT ([`LICENSE`](LICENSE)).

## Run locally

```bash
python3 -m http.server 8000
# open http://localhost:8000/
```

Validate data: `python3 scripts/validate_data.py`
Regenerate manifest after imports: `python3 scripts/build_manifest.py`
Importers: `scripts/import_*.py` (download → tag → chunk; raw dumps are
deleted after packing and never committed).

## Deploy to GitHub Pages

Push this folder to the repository's default branch, then
**Settings → Pages → Deploy from a branch → main → / (root)**.
Hash routing + relative paths make it work under a repository subpath
unchanged. Never commit API keys or raw dataset dumps.

## Privacy

Local-first: profile, progress, flashcards, XP and settings live only in
your browser (`localStorage`). No accounts, tracking, analytics or API
keys. See [`PRIVACY.md`](PRIVACY.md).
