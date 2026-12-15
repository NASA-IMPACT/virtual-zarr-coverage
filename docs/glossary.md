# Glossary

Terms used throughout this site, the report, and the design docs. Headings are alphabetized inside each group.

## NASA / CMR vocabulary

**CMR (Common Metadata Repository).** NASA's catalog of Earth-science data holdings. The survey starts from CMR and only considers entries marked `cloud_hosted=True`.

**Collection.** A logical dataset in CMR (one mission, one product). Identified by a *concept ID* like `C1996881146-POCLOUD`. The survey's verdict tables have one row per collection.

**Concept ID.** CMR's stable identifier. Collection IDs start with `C`, granule IDs start with `G`, both end with the provider short code (`-POCLOUD`, `-LPDAAC`, etc.).

**DAAC (Distributed Active Archive Center).** A NASA-funded archive that hosts a slice of EOSDIS holdings (PO.DAAC, GES DISC, LP DAAC, etc.). The "By DAAC" report table groups results by DAAC.

**EOSDIS (Earth Observing System Data and Information System).** Umbrella for NASA's Earth-science data system, including all DAACs. The survey filters CMR providers down to known EOSDIS provider codes.

**EDL (Earthdata Login).** NASA's SSO. The survey uses an EDL bearer token (`--access external`) or temporary S3 credentials minted via EDL (`--access direct`). Credentials live in `~/.netrc`.

**Granule.** A single data file in a collection (one swath, one tile, one timestamp). The survey samples up to N granules per collection across CMR's `revision_date` ordering and runs phases 3, 4a, 4b on each.

**`usage_score`.** CMR's popularity metric per collection. `--top N` ranks collections by `usage_score` so the survey targets the most-used data first.

## Survey verdicts

**`all_pass`.** Every sampled granule for the collection passed this phase.

**`partial_pass`.** Some granules passed and some failed. Surfaces flakiness and granule-level heterogeneity.

**`all_fail`.** Every sampled granule failed this phase.

**`not_attempted`.** No applicable rows in the results log (typically because an upstream phase failed and the downstream one is gated on it).

**`skipped`.** The collection was filtered out before sampling because its declared format is not array-like (PDF, shapefile, CSV, etc.) and no parser would apply.

## Sampling

**Stratified sampling.** Granules picked at evenly-spaced positional offsets in CMR's `revision_date`-sorted ordering (one per N equal-position bins). The only mode for the survey.

**Unsampled.** A collection in the database that wasn't picked up by `sample` (e.g. zero granules returned by CMR). Shown for completeness in the Stratification table.

## VirtualiZarr concepts

**Codec.** A compression or filter pipeline element (zstd, blosc, gzip, shuffle, etc.). `UNSUPPORTED_CODEC` is a frequent failure bucket.

**Cubability.** Whether the per-granule virtual datasets in one collection share enough structure (same dims, same dtypes, monotonic concat axis) to be combined into a single virtual store. Phase 5; only attempted when Phase 4a is `all_pass`.

**DMR++.** OPeNDAP's serialized data-access metadata, a sidecar XML (typically `<file>.dmrpp` next to the data file in S3) that VirtualiZarr can use as a fast manifest source. The survey records `collections.has_cloud_opendap` (UMM-S association with cloud Hyrax) and `granules.dmrpp_granule_url` (constructed `https_url + ".dmrpp"`).

**Difference.** One way a collection's sampled granules disagree (a codec change, per-granule time units, a chunk-shape change). Phase 5 lists every difference it finds. A *silent* difference does not stop a combine, so the cubability verdict alone does not show it.

**Read check.** Optional step of `attempt` (`--read-check`, with `--access external`): read every variable of a granule through the virtual store and compare it with the cached file. The only part of the survey that fetches chunk data.

**Readiness.** Where a collection stands given every feature it requires: ready as is, ready with released settings, needs a review, blocked on a feature, or not assessed.

**Remedy tier.** What it would take to read granules that differ as one array: `NO_DIFFERENCE`, `BUILD_OPTION` (released tools, built a particular way), `NEEDS_REVIEW` (a units difference someone who knows the product has to judge), `PROTOTYPE` (only with unreleased codecs or store features), `NO_KNOWN_ROUTE`. A collection's tier is that of its hardest difference. See [Differences and remedy tiers](design/architecture.md#differences-and-remedy-tiers).

**Feature.** One capability a collection requires before its granules read as one collection: a parser for its format, a codec chain that changes between granules, a units string that changes. Each has a status (released, needs review, prototype, missing, none known, not assessed). The report leads with how many collections need each feature. See [Features](design/architecture.md#features).

**Fingerprint.** A small JSON blob describing the structural shape of a virtual dataset (dims, dtypes, coordinate spans). Phase 5 compares fingerprints across granules of a collection.

**ManifestStore.** VirtualiZarr's intermediate representation: a Zarr-shaped store backed by a manifest of byte ranges into source files. Output of Phase 3.

**Parser.** Per-format reader (`HDFParser`, `NetCDF3Parser`, `FITSParser`, `DMRPPParser`, `ZarrParser`, `VirtualTIFF`) that produces a `ManifestStore` from a granule URL.

**Virtual dataset / virtual datatree.** An `xarray.Dataset` (Phase 4a) or `xarray.DataTree` (Phase 4b) backed by a `ManifestStore` instead of in-memory arrays. Reads pull byte ranges on demand.

## Snapshots

**Snapshot.** One re-run of the survey under a date-pinned dependency stack, producing a `docs/results/history/<slug>.summary.json` digest. The [Coverage over time](results/history.md) page is rendered from the accumulated set.

**Locked sample.** The fixed set of (collection, granule) pairs every snapshot is evaluated against, committed as `config/locked_sample.json`. Same JSON shape as `output/state.json` (typically with `umm_json` trimmed for size); regenerated by hand from a fresh `discover` + `sample` when the operator wants the sample set to change. Comparing snapshots is only meaningful when they share a `locked_sample_sha256`.

**Release snapshot.** A snapshot pinned to a single date via `[tool.uv] exclude-newer`. The digest captures resolved package version strings; commit `uv.lock` yourself if you need byte-exact reproduction later (`uv sync --frozen` against that lockfile).

**Preview snapshot.** A snapshot pinned to a date *and* one or more `[tool.uv.sources]` git overrides. Used to evaluate unreleased work (a VirtualiZarr branch, an xarray PR) against the same locked sample. `rev` must be a hex SHA; branches and tags are rejected because they're not reproducible.

**`exclude-newer`.** uv's [resolution-time clamp](https://docs.astral.sh/uv/reference/settings/#exclude-newer) on package release dates. Setting `[tool.uv] exclude-newer = "YYYY-MM-DD"` makes `uv lock` resolve as if no package release had a publication date after that day. The `run` subcommand reads this as the default snapshot date.

## Failure-bucket reference

The taxonomy of failure buckets (`UNSUPPORTED_CODEC`, `CONFLICTING_DIM_SIZES`, `UNDEFINED_FILL_VALUE`, etc.) lives in [the taxonomy reference](design/taxonomy.md).
