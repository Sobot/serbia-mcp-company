# Data

## Source

`GET https://openapi.apr.gov.rs/api/opendata/companies` returns one JSON document (checked
2026-12-01):

```json
{
  "DatumPreseka": "2026-11-30",
  "Podaci": {
    "07461429": {
      "PoslovnoIme": "ПОШТА СРБИЈЕ ДРУШТВО С ОГРАНИЧЕНОМ ОДГОВОРНОШЋУ, БЕОГРАД",
      "SifraOpstine": "70203", "NazivOpstine": "ПАЛИЛУЛА (БЕОГРАД)",
      "NazivStatus": "Активан", "DatumOsnivanja": "1989-12-28",
      "NazivPravneForme": "Друштво са ограниченом одговорношћу", "SifraDelatnosti": "5310"
    }
  }
}
```

Facts about the file:

- **Size:** 58 MB, downloaded in about 6 s.
- **Contents:** 134,203 companies.
- **Statuses:** active 125,059; in liquidation 6,037; in forced liquidation 1,704; in bankruptcy 1,403.
- **Legal forms:** 13 (DOO 126,738), across 192 municipalities.
- **Headers:** the response has no ETag, Last-Modified or Content-Length. `DatumPreseka` changes daily.
- **TLS:** the server does not send its intermediate certificate (`SSL2BUY EMEA RSA Domain Validation Secure Server CA`,
  issued by Sectigo R46). The package ships that public certificate in `certs/` and adds it to certifi's roots.
  Verification stays on, and the intermediate is valid until 2034.

### Source quirks

These are handled at build time:

- Names come in either script (10,570 are Cyrillic) and mostly carry legal-form boilerplate
  ("DRUŠTVO SA OGRANIČENOM ODGOVORNOŠĆU ZA PROIZVODNJU I TRGOVINU …"). The build stores a
  separate distinctive core name (see [search.md](search.md)).
- Municipality codes are RGZ codes (70203, 89010 …).
- City seats are written `НИШ (ГРАД)` or `Београд (град)`. City parts are written either
  `ПАЛИЛУЛА (НИШ)` or plainly (`ЗЕМУН`, `МЕДИЈАНА`), so `normalize.CITY_PARTS` maps the plain
  ones to their city.
- Activity codes are mostly **KD2025** (NACE Rev. 2.1); 72 companies still carry a KD2010 code
  that KD2025 dropped. `data/activity.csv` holds both lists, with KD2025 taking precedence. It is
  regenerated with `scripts/make_activity_csv.py` from the Statistical Office's open data.
- The **MB check digit** is `(9·d1 + 4·d2 + 5·d3 + 6·d4 + 7·d5 + 8·d6 + 9·d7) mod 11`, with 10
  written as 0. It fits 134,202 of 134,203 MBs. The exception, `00006666`, is a foreign
  representative office, so a failed check is only a hint in `not_found` errors and never a
  reason to refuse a lookup.

### Not in the file

PIB, street address, officers, history, entrepreneurs (preduzetnici) and deleted companies are
not in the file. Because there are no officers, no personal data is stored beyond the person
names that are part of some partnership names.

## Caching and refresh

| Layer | Location | Reused when | Rebuilt or downloaded again when |
| --- | --- | --- | --- |
| Raw download | `~/.cache/serbia-company-mcp/raw/<UTC time>/companies.json` + `manifest.json` | The newest snapshot is younger than `SERBIA_COMPANY_MAX_AGE` (30 days) | It is older, or `--force` is given. Only the 2 newest snapshots are kept |
| Built DB | `~/.local/share/serbia-company-mcp/companies-<sha12>-s<schema>-n<norm>.sqlite` + `current.sqlite` link | A file with the same key exists | The content sha, the schema version or the normaliser version changes |
| CI raw cache | `actions/cache`, key `apr-raw-<YYYY-MM>` | Same month | New month, or a forced run |
| Release | GitHub Release `data-<key>`: `.sqlite.zst`, `.sha256`, manifest | The tag exists, so the Data workflow stops early | A new key |

- **Content key.** The key's `<sha12>` comes from `cache.canonical_sha256`. It hashes the
  companies sorted by MB, with sorted keys and compact JSON, and leaves out `DatumPreseka`. Two
  downloads with identical content therefore get the same key even when the file's byte order
  differs.
- **Atomic writes.** The manifest is written last and atomically, so a folder without it is
  incomplete and gets cleaned up. Databases are written to `.tmp` and renamed. A failed download
  leaves the previous snapshot in place.
- **Database lookup order.** The server takes the first of these that exists:
  1. `SERBIA_COMPANY_DB` (Cloud Run sets it to the file baked into the image).
  2. The local `current` link.
  3. The newest compatible `data-*` release, checked against its sha256.

  If none exists, it exits with instructions. It never builds at serve time.

## SQLite schema

| Table | Columns |
| --- | --- |
| `meta` | `source_sha256`, `snapshot_date`, `downloaded_at`, `origin` (`apr-opendata` or `local`, never a path), `schema_version`, `normalizer_version`, `built_at`, `built_by`, `counts` (JSON with `by_status`, `unknown_activity_codes`, `mb_checksum_failures`) |
| `municipality` | `code` PK, `name_cyr`, `name_lat`, `norm` ('palilula nis'), `base_norm` ('palilula'), `city_norm` ('nis'), `n_companies` |
| `legal_form` | `id`, `name_cyr`, `name_lat`, `abbr` (DOO, AD, OD …), `norm` |
| `activity` | `code` PK (sections, divisions, groups, classes), `classification` (KD2025/KD2010), `section`, `name_cyr`, `name_lat`, `norm` |
| `company` | `rowid` = int(MB), `mb`, `name` (verbatim), `name_script`, `name_lat` (only for Cyrillic names), `core_norm`, `compact`, `municipality_code`, `status` (contract enum), `status_label` (verbatim), `legal_form_id`, `founded`, `activity_code` |
| `company_fts` | FTS5, **contentless**, with columns `core`, `name`, `place`; `unicode61 remove_diacritics 2`, `prefix='2 3 4'` |

Indexes cover municipality+status, activity, legal form, founding date and `compact`. The
build ends with ANALYZE, an FTS optimize and VACUUM. The server opens the file with
`mode=ro&immutable=1` and memory mapping on.

Measured on 2026-12-01:

| | |
| --- | --- |
| Full build | 15 s |
| Database | 64 MB (17 MB as zstd -19) |
| Docker image | 296 MB |
| Container memory under load | about 100 MiB |

## Release assets

The Data workflow publishes `data-companies-<sha12>-s<schema>-n<norm>` with these assets:

- `<key>.sqlite.zst`
- `<key>.sqlite.zst.sha256` (sha256sum format, over the compressed file)
- `<key>.manifest.json`

The release notes give the snapshot date and counts. `data pull` accepts only releases whose
key suffix matches this code's schema and normaliser versions.
