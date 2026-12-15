# virtual-zarr-coverage

This project surveys cloud-hosted NASA CMR collections. It finds which collections VirtualiZarr can open as a single virtual Zarr store, and what prevents this for the other collections. The intended readers are NASA program staff, DAAC operators, and VirtualiZarr maintainers.

A virtual Zarr store gives access to the existing files of a collection as one array. The files are not copied or changed.

For each collection, the survey takes a sample of granules. It tries to parse each granule, open it in xarray, and combine the granules. The report lists each problem that the survey finds. Examples are a parser failure, a codec or chunk shape that changes between granules, and time units that are different in each file. The report records each problem as a feature that the collection requires. It also records whether released software supports that feature.

The table below is an example of the output. It is from a test on a small number of collections. It is not a survey result.

| Collection | Readiness | Features required |
|---|---|---|
| `GPM_3IMERGDF` | Ready as is | None |
| `M2TMNXAER` | Ready with released settings | Time units that are set in each granule |
| `SWOT_L2_LR_SSH_EXPERT_D` | Ready with released settings | A reader setting for this collection. A new dimension to join the granules along. |
| `Daymet_Daily_V4R1_2129` | Blocked on a feature | A codec chain that changes between granules. A chunk length that changes along the join axis. |
| `MOD09GA` | Blocked on a feature | An HDF4 file layout that the HDF4 parser cannot read |

For each feature, the report also gives the number of collections and granules that require it. It gives the number of collections for which it is the only missing feature.

> **What this measures.** The survey examines a sample of granules from each collection. "Ready" means that the survey found no problem in the sample. By default, the survey checks that VirtualiZarr can build a virtual reference and that the granules are consistent with each other. It does not read data values. With `--read-check`, the survey reads each variable through the virtual reference and compares it with the source file. A feature with the status *prototype* works only with codecs or store features that are not released.

The published results are from a pilot run on a small number of collections. Results for all array-like collections are not published.

## How it works

The pipeline has five phases:

1. **Discover**: get the collections from CMR.
2. **Sample**: select granules from each collection, spread across its revisions.
3. **Parsability**: test whether VirtualiZarr can produce a `ManifestStore` from a granule URL.
4. **Datasetability** and **Datatreeability**: test whether the `ManifestStore` can be loaded as an `xarray.Dataset` or an `xarray.DataTree`.
5. **Cubability**: test whether the sampled granules are consistent enough to combine into one virtual store. If they are not, record how they differ.

Each failure is assigned to a category in the failure taxonomy.

## Quick start

```bash
uv sync
uv run vzc discover --top 20
uv run vzc sample --n-bins 2
uv run vzc prefetch
uv run vzc attempt --access external
uv run vzc render
```

Earthdata Login credentials are required in `~/.netrc`. On AWS compute in us-west-2, omit `prefetch` and use `--access direct`.

To test a new environment, use the ten collections in `config/smoke_collections.csv`:

```bash
uv run vzc discover --short-names config/smoke_collections.csv
```

In us-west-2, a run on all array-like collections with five granules per collection takes approximately 26 hours on one machine. Outside AWS, the same run downloads approximately 8 TB. Outside AWS, use the survey only for small runs. See [the cost of a run](https://nasa-impact.github.io/virtual-zarr-coverage/design/cost/).

## Documentation

The documentation site is at <https://nasa-impact.github.io/virtual-zarr-coverage/>:

- [Survey results](https://nasa-impact.github.io/virtual-zarr-coverage/results/): the readiness and required features of each collection, with totals for each DAAC and format.
- [Usage and run modes](https://nasa-impact.github.io/virtual-zarr-coverage/): the command for each phase, the `--access` modes, `--read-check`, overrides, how to reproduce one failure, and the granule cache.
- [Glossary](https://nasa-impact.github.io/virtual-zarr-coverage/glossary/) and [failure taxonomy](https://nasa-impact.github.io/virtual-zarr-coverage/design/taxonomy/): definitions of terms and failure categories.
- [Architecture](https://nasa-impact.github.io/virtual-zarr-coverage/design/architecture/): the design of the survey.
- [Cost of a run](https://nasa-impact.github.io/virtual-zarr-coverage/design/cost/): hours and cost for different numbers of collections and granules.
- [Contributing](https://nasa-impact.github.io/virtual-zarr-coverage/contributing/): development setup, tests, how to regenerate the committed figures, and how to extend the taxonomy.

## License

Distributed under the terms of the [MIT](https://spdx.org/licenses/MIT.html) license.
