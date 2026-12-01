# Normalisation and search

## One normaliser for build and query

`normalize.py` folds every name the same way when building and when querying. As a result,
`ПОШТА СРБИЈЕ`, `Pošta Srbije` and `posta srbije` produce the same tokens. Any change to it
must bump `NORMALIZER_VERSION`, which forces a rebuild.

1. NFC, then lowercase.
2. Transliterate Cyrillic to Latin (љ→lj, њ→nj, џ→dž, ђ→đ).
3. Fold to plain Latin: č/ć→c, š→s, ž→z, đ→dj. FTS5's `remove_diacritics` cannot fold đ,
   which is why folding happens before indexing and the folded text goes into shadow columns.
4. Punctuation becomes spaces, so `D.O.O.` becomes `d o o` and `AMA-COFFEE` becomes `ama coffee`.

The core functions (`to_latin`, `fold`, `tokens`) are the same as serbia-address-mcp's, so a
place name folds identically in both servers.

## The core name

Most registered names wrap the distinctive part in boilerplate, for example
`DRUŠTVO SA OGRANIČENOM ODGOVORNOŠĆU ZA PROIZVODNJU I TRGOVINU MIVA, KOVIN`. `core_name()`
extracts the distinctive part in three steps:

1. Cut at the last legal-form marker (`DOO`, `D.O.O.`, `AD`, `A.D.`, `OD`, `KD`), unless that
   marker is the first word. Whatever follows it is the seat and status (`… DOO BEOGRAD - U STEČAJU`).
2. Drop `LEGAL_NOISE` words: legal forms, connectives and generic activity words such as
   *proizvodnju, trgovinu, usluge, promet, export-import*. The list was seeded from the most
   frequent tokens in the 2026-11 register.
3. Drop trailing words that name the company's own municipality or city.

The result for the example above is `miva`. If nothing would be left, the full name is used
instead, so every company has a core.

The FTS table has three columns:

| Column | Holds | bm25 weight |
| --- | --- | --- |
| `core` | The core name | 10 |
| `name` | The full folded name | 2 |
| `place` | Municipality and city | 1 |

`compact` stores the core without spaces, so `amacoffee` matches `AMA COFFEE`.

## A query, step by step

1. **MB.** Eight digits, with spaces or dots allowed, are looked up by primary key.
2. **Parse.**
   - **Place.** Only the text after the **last** comma can be a place, and only if it names a
     municipality or city; registered names are full of commas. Otherwise, the last one to three
     words become the place if they name one (`posta srbije bg`, `… novi sad`). Place aliases:
     bg, ns, ni, kg …
   - **Legal forms.** They are dropped from the query, dotted ones included (`d.o.o.`, `a.d.`).
   - **Core.** The query's core is cut with the same `core_name()` as the build, so pasting a
     full registered name lands on its company's core.
3. **Candidates.**
   - An exact `compact` match comes first.
   - Then FTS5 stages run until one returns rows: core AND, then full name AND, then the core
     with one word dropped, then core OR. Terms are prefix terms (`"posta"*`), except one-letter
     words.
   - Every stage applies the SQL filters: municipality codes (a city expands to all its
     municipalities), statuses, legal form, activity prefix or section, and founding dates.
4. **Rerank** bm25 (lower is better):

   | Adjustment | When |
   | --- | --- |
   | −20 | The core equals the query |
   | −15 | Equal with spaces removed |
   | −5 | All query words found |
   | −3 per word | A query word equals a whole name word (`pošta` is the word POŠTA, not the start of POSTANCI) |
   | −2 per word | Query words match the start of the name, in order |
   | +0.5 per word | Extra words in the core |
   | +6 per word | A query word the name lacks |
   | −3 | The company is active |
   | −6 | The place matches |

5. **Page.** `limit` is 1–20, and `offset` goes up to 200. `page.total` is the exact count for
   the stage that answered.

If a place filter leaves nothing, the place words are added back to the name, the search runs
again without the filter, and a caveat says so. The match levels are `exact`, `all_words`,
`partial` and `filter` (a listing with no query).

## Measured on the full register (2026-11-30, 134,203 companies)

| Test, 1,000 random active companies | Top 1 | Top 5 |
| --- | --- | --- |
| Core name + town (`miva, Kovin`) | 99.6% | 100% |
| Core name only | 98.2% | 100% |
| Full registered name, pasted | 99.6% | 99.9% |
| Cyrillic name vs its Latin transliteration (200) | same answer 200/200 | |

Latency over 1,000 queries: p50 0.6 ms, p95 9 ms. `tests/test_full_db.py` checks all of these.

## Known limits

- There is no typo tolerance beyond prefixes (no trigram table).
- Popular names that differ from the registered one (`NIS` for Naftna industrija Srbije) only
  match when the words are in the registered name.
- Without a town, a short generic name such as "delta" matches many companies. They are ranked
  by bm25 and status, and a caveat names how many share the core.
