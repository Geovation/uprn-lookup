# UPRN lookup

A first-stage local pipeline for bringing public datasets together by Unique
Property Reference Number (UPRN). Choose sources to build a local SQLite or
DuckDB working database and query it as JSON. It does not claim complete
coverage of all public data; ready-made databases are not published.

## Getting started

Python 3.9+ is required. SQLite builds have no third-party dependencies.
For DuckDB, first install the optional package:

```sh
python3 -m pip install -r requirements-duckdb.txt
```

Open the [data selector](docs/data-selector.html), select the sources and
database format, and run the generated commands in the repository directory.
The selector only generates commands; it does not run them, upload data, or
download files. EPC requires a publisher API token, and Price Paid Data
requires agreement to the publisher's download terms.

National data can be many gigabytes. Allow substantial space for downloads,
extracted CSVs, databases and indexes. DuckDB builds first create a SQLite
database and temporarily export its tables to CSV, so they need additional
space. Full national builds have not yet been benchmarked.

## Commands

Download and build the selected sources, then look up a UPRN:

```sh
python3 uprn_lookup.py fetch --sources os_open_uprn ons_nsul
python3 uprn_lookup.py build-selected --sources os_open_uprn ons_nsul
python3 uprn_lookup.py lookup lookup.sqlite 100023336956
```

Replace the source names with any combination in the table below. `fetch`
downloads and extracts publisher data under `data/sources/`; `build-selected`
works from this local cache without network access. The commands for DuckDB
use `--format duckdb` on `build-selected` and produce `lookup.duckdb`. Use
`--output PATH` to choose another output, or `--data-dir PATH` on **both**
commands to use another cache. Existing outputs are never overwritten.

`hmlr_inspire` and `hmlr_price_paid` automatically include `hmlr_uprn`,
which is needed to connect those datasets to UPRNs. A missing cache, failed
download, invalid source schema or checksum mismatch fails the command rather
than producing a partial database. Builds record release and SHA-256
provenance for each input. A computed SHA-256 verifies the local cache; it
does not independently authenticate the publisher. OS also supplies an MD5
checksum, which is checked on download.

For Price Paid Data, [read the publisher's terms](https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads#using-or-publishing-our-price-paid-data).
Downloading signifies agreement to those terms. If you agree, explicitly add
`--accept-price-paid-terms` to the `fetch` command; the selector adds it only
when its agreement box is checked.

### EPC access

Sign in to [the EPC service](https://get-energy-performance-data.communities.gov.uk/guidance/energy-certificate-data-apis)
with GOV.UK One Login and obtain a bearer token. Set `EPC_API_TOKEN` in your
shell before running `fetch --sources epc`. For example, in bash or zsh:

```sh
read -rs EPC_API_TOKEN
export EPC_API_TOKEN
python3 uprn_lookup.py fetch --sources epc
unset EPC_API_TOKEN
```

Paste the token after the `read` command and press Enter; input is not echoed.
Do not commit the token or put it in a command, URL or shell history. The
downloader retrieves the domestic and non-domestic bulk CSV archives through
the [publisher API](https://get-energy-performance-data.communities.gov.uk/api-technical-documentation/download/domestic).
It does not send the bearer token to a different host on redirect. Publisher
authentication, rate limits and data terms still apply.

### Releases and local data

- OS downloads use the current OS Downloads API release and its published MD5.
- NSUL is pinned to September 2026, epoch 128, and BDUK to its May 2026
  England and Wales release. Their pinned URLs/releases are in
  [`uprnlib/catalog.py`](uprnlib/catalog.py); maintainers need to update and verify them.
- EPC uses the publisher's bulk-file update timestamp. Both certificate
  types must be fetched before an EPC build.
- HMLR transaction lookups fetch the currently published month and **retain
  previously downloaded months**. A first run does not backfill months that
  were never collected. Run `fetch` regularly to accumulate history; the
  publisher may remove older files. Overlapping transactions are not
  reconciled and may appear more than once.
- Price Paid uses the complete snapshot for the current publisher month.
  `build-selected` uses the newest cached snapshot, not monthly changes.

Publisher data is not committed to this repository. The ignored `data/`
cache contains the original extracted CSVs, including restricted address
fields in EPC and Price Paid files. The lookup excludes those fields, but the
local cache remains subject to each publisher's terms; protect it accordingly.
Do not edit cached CSVs: receipt checks detect changes. To refresh a damaged
cache, remove the specific affected release directory and run `fetch` again.
Cached releases are reused, so a publisher reissue under the same release
identifier needs the same manual refresh; for OS, a changed publisher checksum
is detected and reported instead of silently reusing the cache.

### Advanced: supplied CSV files

The original manifest interface remains available for releases supplied by an
operator. Paths are relative to the manifest, and each file needs its actual
publisher release and optionally a SHA-256:

```json
{"sources": [{"source": "os_open_uprn", "release": "2026-09", "path": "os-uprn.csv"}]}
```

```sh
python3 uprn_lookup.py build manifest.json lookup.sqlite
python3 uprn_lookup.py lookup lookup.sqlite 100023336956
```

List every CSV part separately. Use non-overlapping source releases; the
pipeline does not reconcile updates. Each file must contain at least one row.
Do not modify inputs during a build. An unknown UPRN returns empty arrays;
identifiers remain strings, and source values are not necessarily current or
definitive. The database is a working format, not yet a stable public API.

For a publisher URL whose SHA-256 is independently known, a streaming,
checksum-verified download is also available:

```sh
python3 uprn_lookup.py download 'https://publisher.example/release.csv' data/release.csv --sha256 '<sha256>'
```

Obtain the URL and checksum independently from the publisher. HTTPS requires
a working, up-to-date Python certificate trust store; fix its CA
configuration if certificate verification fails.

## Tests

Run `python3 -m unittest discover -s tests`. DuckDB-specific tests run when
the optional package is installed. Download tests use synthetic publisher
responses, not full national datasets.

## Supported sources

| Manifest source | Input and coverage | Included |
| --- | --- | --- |
| `os_open_uprn` | [OS Open UPRN](https://www.ordnancesurvey.co.uk/products/os-open-uprn), headered CSV, Great Britain | UPRN and coordinates |
| `ons_nsul` | [ONS National Statistics UPRN Lookup](https://geoportal.statistics.gov.uk/), headered CSV, Great Britain | Geography fields, excluding address and postcode columns; ONS uses best-fit allocation for most geographies |
| `epc` | [Energy performance of buildings data](https://get-energy-performance-data.communities.gov.uk/), domestic and non-domestic EPCs, England and Wales; API token required | Certificate number, UPRN source, dates and available energy ratings; rows without a UPRN are counted and skipped |
| `bduk_omr` | [BDUK open market review and plans](https://www.gov.uk/government/collections/open-market-review-omr-determinations-and-bduk-plans), headered CSV, England and Wales | Published connectivity, subsidy status and intervention fields; excludes postcode |
| `os_linked_usrn` | [OS Open Linked Identifiers](https://www.ordnancesurvey.co.uk/products/os-open-linked-identifiers), `BLPU_UPRN_Street_USRN_11` CSV, Great Britain | USRN and source confidence |
| `os_linked_building_toid` | OS Open Linked Identifiers, `BLPU_UPRN_TopographicArea_TOID_5` CSV | Building/topographic-area TOID and source confidence |
| `os_linked_road_toid` | OS Open Linked Identifiers, `BLPU_UPRN_RoadLink_TOID_9` CSV | Road-link TOID and source confidence |
| `hmlr_uprn` | [HMLR transaction-to-UPRN lookup](https://www.gov.uk/government/statistical-data-sets/transaction-unique-identifier-and-uprn-look-up-table-dataset), headerless CSV, England and Wales | Publisher-linked transaction identifiers |
| `hmlr_inspire` | [HMLR transaction-to-INSPIRE lookup](https://www.gov.uk/government/statistical-data-sets/transaction-unique-identifier-and-inspire-id-look-up-table-dataset), headerless CSV, England and Wales | INSPIRE IDs linked through a shared transaction |
| `hmlr_price_paid` | [HMLR Price Paid Data](https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads), headerless **complete snapshot** CSV, England and Wales | Price, date, type, tenure, new-build and category; no address |

Use the CSV files described above, not the surrounding ZIP archives, EPC
recommendations files, or arbitrary OS relationship files. NSUL column names
are preserved in lowercase; inspect the particular release's user guide for
definitions and its attribution requirements. Files must be UTF-8. EPC data
must use the current `CERTIFICATE_NUMBER`, `UPRN` and `UPRN_SOURCE` headers.
BDUK releases are split into local-authority CSVs, which the downloader
handles automatically; list each separately when using a manual manifest.
The [BDUK technical guide](https://www.gov.uk/government/publications/may-2026-omr-and-premises-in-bduk-plans-england-and-wales/uprn-level-release-user-guide-and-technical-note-for-premises-in-bduk-plans)
describes coverage gaps, reference dates and interpretation; current/future
gigabit flags are not a guarantee of actual service. This adapter selects known
fields rather than automatically importing new columns.

HMLR's two lookup datasets were introduced in 2026 and do **not** backfill
older transactions. Retain the monthly releases you need. A transaction can
have multiple UPRNs and multiple INSPIRE IDs; the cross-product is returned
as **candidates via a shared transaction**, not as evidence that each UPRN
corresponds to each polygon. INSPIRE covers freehold registered property
only, its identifiers can change, and this pipeline does not perform
point-in-polygon or address matching. The full Price Paid snapshot supplies
prices only where a transaction-to-UPRN lookup is available; monthly
additions, changes and deletions are not supported. Missing links do not mean
that a transaction, property or certificate does not exist.

EPC UPRNs may be assessor-supplied or address-matched and may be incorrect;
`uprn_source` is retained. The pipeline does not establish certificate
validity. Data can have differing release dates and geographical coverage;
lookup results expose the release and checksum of each contributing file.

## Further open-data candidates

These are candidates for future adapters, not currently selectable. All cover
Scotland and contain UPRNs; they describe particular types of premises rather
than every property. The Spatial Hub lists them as open data. Resource dates
below are not the same as the catalogue's metadata-update date.

| Candidate | Potential lookup | Resource date |
| --- | --- | --- |
| [Care homes for older people](https://data.spatialhub.scot/dataset/care_homes_for_older_people-is) | Care-home identifiers and UPRNs | February 2026 |
| [NHS hospitals](https://data.spatialhub.scot/dataset/nhs_hospitals-is) | Hospital codes and UPRNs | August 2024 |
| [GP practices](https://data.spatialhub.scot/dataset/gp_practices-is) | Practice codes and address-matched UPRNs | September 2020 |
| [Pharmacies](https://data.spatialhub.scot/dataset/pharmacies-is) | Pharmacy records and address-matched UPRNs | September 2020 |

Confirm the current resource schema, licence details and attribution before
implementing or publishing an adapter. Older records may no longer be current;
address matches are not definitive.

## Licensing and attribution

Check each downloaded release and its current terms before reuse or
publication. The software's MIT licence does not apply to the source data.
In particular, [EPC address fields](https://get-energy-performance-data.communities.gov.uk/guidance/licensing-restrictions)
and [Price Paid address fields](https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads#using-or-publishing-our-price-paid-data)
have additional restrictions and are not intentionally imported. NSUL
address/postcode-named fields are excluded; check the release schema and
licence before publishing any output.

Required attributions vary by source and year of supply. For ONS UPRN
products see [ONS licences](https://www.ons.gov.uk/methodology/geography/licences);
for OS data see the supplied licence; for HMLR data see the linked publisher
pages. The BDUK publication page states that content is available under OGL
v3 except where otherwise stated; check the relevant release for exceptions
and attribution. Any future published dataset must include the applicable attributions,
licences, release dates and data-quality caveats.
