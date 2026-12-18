# What a survey run costs

A survey can be made more comprehensive along two axes: **how many collections** it covers and **how many granules** it opens in each. This page puts numbers on both, so a run can be sized before it is started.

Every run is costed three ways:

- **hours**, on one machine working through the granules in turn;
- **cost to the executor**, the compute and storage whoever runs the survey pays for;
- **cost to the data provider**, billed to the account that holds the archive: requests, data transfer out, and the extra storage charged when a read moves an object to a dearer storage tier.

Dollar figures are at market rates: public list prices, listed under [Rates used](#rates-used). They are not what anyone was billed.

The numbers are estimates made on 2026-12-04, from a CMR inventory taken on 2026-11-05. [Where the numbers come from](#where-the-numbers-come-from) lists every input and how far each can be trusted.

## The short version

- **In us-west-2 a full run is cheap for the executor and not free for the data provider.** Every array-like collection at 5 granules each takes about 26 hours on one machine and costs the executor about $2.65. It costs the data provider up to about $300, nearly all of it storage: reading an object held in S3 Intelligent-Tiering moves it to the dearest tier for a month.
- **Outside AWS the same run costs the data provider about $740 more** in data transfer, takes about three weeks, and costs the executor about $510, most of it storage for the downloaded granules.
- **Running it as Lambda functions cuts 26 hours to about 15 minutes** for about $3.50 instead of $2.65. Three collections have granules too large for a function and still need a machine.
- **A few collections with very large granules dominate the download.** Outside AWS, skipping granules over 1 GB removes about 70% of the volume and 3% of the collections.
- **Adding collections buys coverage quickly at first.** The 1,000 most-used collections are 90% of recorded use.
- **Adding granules per collection buys little for a change that persists, and a lot for rare odd granules.**

## Axis 1: how many collections

CMR lists 9,577 cloud-hosted collections. 6,022 of them are in an array format the survey reads (netCDF, HDF5, HDF4, GeoTIFF, COG) and have at least one granule. Ranked by CMR's recorded use, which is the order `discover --top N` follows:

| Scope | Share of recorded use | Share of granules |
|---|---:|---:|
| Top 100 | 44% | 10% |
| Top 500 | 75% | 36% |
| Top 1,000 | 90% | 48% |
| Top 2,000 | 98% | 62% |
| All 6,022 | 100% | 100% |

Use is concentrated, granules less so: the long tail of rarely used collections holds half the archive's granules.

## Axis 2: how many granules per collection

`sample --n-bins N` takes N granules per collection, evenly spaced through the collection's granules in order of revision date, the oldest and newest included.

What more granules buy depends on what is being looked for.

**A change that persists** (a codec switched on partway through the record and left on) puts the oldest and newest granules on opposite sides, so two granules already show it. More granules narrow down where it happened; they do not make it more likely to be seen.

**An era that comes and goes** is seen only if a granule lands inside it. With N evenly spaced granules, an era covering more than about 1/(N-1) of the record is always hit.

**Rare odd granules** scattered through the record are found by chance. If a fraction *p* of granules are odd, N granules include at least one with probability 1-(1-p)^N:

| Odd granules | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| 1 in 7 | 27% | 54% | 79% | 98% | 100% |
| 1 in 20 | 10% | 23% | 40% | 72% | 99% |
| 1 in 100 | 2% | 5% | 10% | 22% | 63% |
| 1 in 1,000 | 0.2% | 0.5% | 1% | 2.5% | 10% |

The first row is a real case: one granule in a seven-granule sample of SWOT L2 LR SSH was one line shorter than the rest, which is what another assessment's grade for that collection turned on.

Two limits apply whatever N is:

- 451 of the 6,022 collections have five granules or fewer, and 1,424 have a hundred or fewer, so a larger N stops adding granules there.
- CMR does not serve granules past position 1,000,000 in a sorted listing. For the 295 collections larger than that, samples are spread across the newest million revisions only.

## Granules opened

The count of attempts, and of CMR requests the `sample` phase makes, to within a few per collection.

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | 200 | 500 | 1,000 | 2,500 | 10,000 |
| Top 500 | 1,000 | 2,500 | 5,000 | 12,486 | 49,851 |
| Top 1,000 | 1,997 | 4,988 | 9,968 | 24,879 | 99,077 |
| Top 2,000 | 3,990 | 9,945 | 19,830 | 49,205 | 193,711 |
| All 6,022 | 11,828 | 28,877 | 56,391 | 134,779 | 493,409 |

## How time is estimated

The time for one granule is taken as the time to transfer it plus the time to parse it:

- **Parsing** uses times measured on cached granules: 0.41 s for netCDF-4 and HDF5, 0.03 s for HDF4.
- **Transfer** is the granule's size divided by a rate: 97 MB/s inside us-west-2, measured from a JupyterHub there, and 4.5 MB/s outside AWS.

This charges every run for moving the whole granule. Outside AWS that is what happens.

In region, `--access direct` does something else: the parser reads only the parts of a file it asks for, in many small requests. That moves less data, but it is not always faster. Measured on the same JupyterHub, parsing through the store took about 0.5 s for a 28 MB IMERG granule, close to what this model gives, and about 20 s for a 505 MB MERRA-2 granule, where fetching the whole file and parsing it locally would take about 6 s. Two collections are too few to model from: if every granule took 0.5 s the full N=5 run would be 4 hours, and if every one took 20 s it would be 160. The tables below use transfer plus local parse, which sits between the two and is what a run would cost if it fetched each granule whole.

A first run in region agrees with that. With `--access direct`, 20 granules from ten collections (netCDF-4, HDF5, HDF4 and GeoTIFF, from seven DAACs) took 80 seconds in all, 4.0 s per granule. At that rate the full N=5 run of about 29,000 granules is 32 hours, against the 26 the tables give.

In region, one request stream and parallel 8 MB ranges gave the same rate, so the limit was the machine's network and not S3. A machine with more network would move data faster.

## In us-west-2

One on-demand machine in the region, reading from the provider's bucket. Data transfer inside a region is free to both sides. The provider pays for requests and, where the archive is in S3 Intelligent-Tiering, for the storage tier each read object moves to.

**Hours**

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | 0.3 | 0.7 | 1.5 | 3.7 | 15 |
| Top 500 | 1.1 | 2.7 | 5.4 | 14 | 54 |
| Top 1,000 | 1.9 | 4.7 | 9.3 | 23 | 93 |
| Top 2,000 | 4.5 | 11 | 22 | 55 | 219 |
| All 6,022 | 12 | 26 | 49 | 113 | 386 |

Transfer is nine-tenths of this: of the 26 hours for every collection at N=5, about 23 are transfer and 3 are parsing.

**Cost to the executor** (machine time)

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | $0.03 | $0.07 | $0.15 | $0.37 | $1.48 |
| Top 500 | $0.11 | $0.27 | $0.55 | $1.36 | $5.44 |
| Top 1,000 | $0.19 | $0.47 | $0.94 | $2.35 | $9.35 |
| Top 2,000 | $0.45 | $1.12 | $2.24 | $5.58 | $22 |
| All 6,022 | $1.17 | $2.65 | $4.97 | $11 | $39 |

**Cost to the data provider** (S3 requests, at one request per 8 MB read)

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | <$0.01 | $0.01 | $0.02 | $0.06 | $0.24 |
| Top 500 | $0.02 | $0.04 | $0.09 | $0.22 | $0.87 |
| Top 1,000 | $0.03 | $0.07 | $0.15 | $0.37 | $1.48 |
| Top 2,000 | $0.07 | $0.18 | $0.36 | $0.89 | $3.54 |
| All 6,022 | $0.18 | $0.42 | $0.78 | $1.78 | $6.01 |

**Cost to the data provider** (storage tier, if every granule read was in the Archive Instant tier)

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | $3.42 | $8.57 | $17 | $43 | $172 |
| Top 500 | $13 | $31 | $63 | $156 | $621 |
| Top 1,000 | $21 | $53 | $106 | $263 | $1,046 |
| Top 2,000 | $51 | $128 | $255 | $636 | $2,517 |
| All 6,022 | $131 | $295 | $550 | $1,258 | $4,246 |

This is the larger of the provider's two costs by a wide margin, and it is an upper bound. See [Storage tiers](#storage-tiers) for what it assumes.

`--read-check` is not available in this mode: it compares against a local copy of the granule.

## Storage tiers

Most of NASA's cloud archive is held in S3 Intelligent-Tiering. An object there sits in one of three tiers that can be read at once, and S3 moves it between them by how recently it was read:

| Tier | When an object is in it | Storage price per GB-month |
|---|---|---:|
| Frequent Access | read in the last 30 days | $0.023 |
| Infrequent Access | not read for 30 days | $0.0125 |
| Archive Instant Access | not read for 90 days | $0.004 |

Reading an object costs nothing at the time. It moves the object back to Frequent Access, where it stays for 30 days, then Infrequent Access for 60 more, before it returns to Archive Instant. The provider pays the difference in storage over those months:

- about $0.036 for each gigabyte read from Archive Instant Access;
- about $0.011 for each gigabyte read from Infrequent Access;
- nothing for an object already in Frequent Access.

Four things follow for the survey.

**The charge is on the whole object, whatever part of it is read.** A read of a megabyte of metadata from a one-gigabyte granule is taken here to move the whole gigabyte. AWS documents which operations count as access and does not single out range reads, so this is an inference. It means `--access direct`, which reads little, costs the provider the same here as fetching each granule whole.

**The table above is a ceiling.** It prices every granule as if it were in Archive Instant Access. The survey samples evenly across each collection's revisions, so most of what it reads is likely to be old and seldom read, but some will be warmer. Priced at the Infrequent Access rate throughout, each figure is about 30% of what is shown.

**The tier of an object cannot be seen by a reader.** A HEAD request reports the storage class as Intelligent-Tiering, and says so if the object is in one of the two opt-in archive tiers. It does not say which of the three tiers above it is in. Only the bucket owner can see that, per object in an S3 Inventory report or in total in storage metrics. A HEAD request does not count as access and moves nothing.

**The same cost applies outside AWS.** A download is a read. It is in addition to the data-transfer cost in the tables below.

Ways to keep it down:

- **Run a fixed sample.** A locked sample reads the same granules on every run. Reading them again within 30 days costs the provider almost nothing more; a fresh sample pays in full each time.
- **Keep a granule size limit.** The largest granules dominate this cost as they do downloads. With a 1 GB limit, the full N=5 run is about $86 at the ceiling instead of $295.
- **Prefer breadth to depth.** Five times the granules per collection is five times this cost.
- **Ask the provider.** With an inventory report, a sample can be drawn from objects that are already in Frequent Access.

### Archive tiers

Intelligent-Tiering also has two opt-in archive tiers. An object in one cannot be read until it has been restored, which takes hours. In direct mode the survey makes a HEAD request before each read; an object in an archive tier is recorded as not assessed and is not read. None was met in the first runs in region.

## One machine or many functions

The hours above are for one machine working through granules in turn. The work divides cleanly by collection, so it can be spread out. Two ways to do that, for the in-region run:

- **Several machines.** Splitting the collections across *k* machines divides the hours by *k* and leaves the cost unchanged.
- **Lambda functions.** One function per collection, or per granule, up to 1,000 running at once.

| Run | One machine | Per collection, in Lambda | Per granule, in Lambda |
|---|---|---|---|
| Top 1,000, N=5 | 4.7 h, $0.47 | 15 min, $0.73 | 4 min, $1.41 |
| Top 500, N=25 | 14 h, $1.36 | 15 min, $1.73 | 4 min, $3.74 |
| All 6,022, N=5 | 26 h, $2.65 | 15 min, $3.51 | 7 min, $7.36 |
| All 6,022, N=25 | 113 h, $11 | 15 min, $12 | 17 min, $34 |
| All 6,022, N=100 | 386 h, $39 | 20 min, $40 | 61 min, $122 |

The Lambda figures are for 2 GB functions with 10 GB of scratch disk and an assumed 5 s start-up each. The data provider's cost is the same in every column: the same objects are read.

What the table says:

- **Lambda turns days into minutes for about the same money.** One function per collection costs 4% to 55% more than one machine and finishes in 15 to 20 minutes whatever the size of the run, because the time is set by the longest single collection, not by the total.
- **One function per granule is not better.** It pays the start-up cost many more times, which about triples the bill, and at large N it is slower too, because the 1,000-at-once limit becomes the bottleneck.
- **Sixteen machines is the middle course:** the full N=5 run in under 2 hours for the same $2.65, with nothing to repackage.

What it leaves out:

- **Three collections do not fit.** A function runs for at most 15 minutes, which at 97 MB/s is an 87 GB granule; three collections have larger ones. They need a machine, about 6 hours at N=5, and the "one machine" column includes them while the Lambda columns do not.
- **27 collections have granules over 10 GB,** the largest scratch disk a function can have. They work only if the function reads ranges in place instead of downloading the file.
- **Collections with many large granules need several functions.** At N=5, 5 collections are split across more than one; at N=100, 174.
- **The survey does not run in Lambda today.** It would need a packaged image, results written to shared storage instead of local disk, credentials in each function, and a step to merge results. That work is not costed here.
- **New AWS accounts start with a lower limit than 1,000 concurrent functions,** and the transfer rate inside a function has not been measured.

## Outside AWS

Each sampled granule is downloaded whole by `prefetch` and parsed from disk. The executor's cost is a comparable machine at the same hourly rate plus block storage for the downloaded granules for the length of the run. The provider's cost below is the data leaving their bucket for the internet. The [storage tier](#storage-tiers) cost of reading each object is on top of it, in the same amounts as in region.

**Gigabytes downloaded**, which is also the disk the cache needs:

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | 95 | 238 | 477 | 1,191 | 4,765 |
| Top 500 | 348 | 869 | 1,738 | 4,324 | 17,244 |
| Top 1,000 | 586 | 1,465 | 2,931 | 7,305 | 29,067 |
| Top 2,000 | 1,425 | 3,555 | 7,096 | 17,654 | 69,925 |
| All 6,022 | 3,639 | 8,198 | 15,291 | 34,952 | 117,944 |

**Hours**

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | 5.9 | 15 | 30 | 74 | 295 |
| Top 500 | 22 | 54 | 108 | 268 | 1,069 |
| Top 1,000 | 36 | 91 | 182 | 453 | 1,804 |
| Top 2,000 | 88 | 220 | 440 | 1,095 | 4,335 |
| All 6,022 | 226 | 509 | 949 | 2,171 | 7,329 |

`--read-check` adds about 60% to each figure, because it reads every variable back.

**Cost to the executor** (machine time plus storage)

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | $0.66 | $1.87 | $4.52 | $17 | $184 |
| Top 500 | $2.99 | $11 | $31 | $154 | $2,128 |
| Top 1,000 | $6.00 | $24 | $77 | $409 | $5,928 |
| Top 2,000 | $23 | $108 | $386 | $2,228 | $33,658 |
| All 6,022 | $113 | $509 | $1,687 | $8,533 | $95,464 |

Storage is most of this and grows with the square of the run: more gigabytes, held for more hours. Of the $509 for every collection at N=5, $457 is storage. Clearing each collection's granules once it has been attempted, which `prefetch` does not do today, would remove nearly all of it.

**Cost to the data provider** (data transfer out to the internet)

| Collections | N=2 | N=5 | N=10 | N=25 | N=100 |
|---|---:|---:|---:|---:|---:|
| Top 100 | $8.58 | $21 | $43 | $107 | $429 |
| Top 500 | $31 | $78 | $156 | $389 | $1,516 |
| Top 1,000 | $53 | $132 | $264 | $657 | $2,521 |
| Top 2,000 | $128 | $320 | $639 | $1,551 | $5,695 |
| All 6,022 | $328 | $738 | $1,350 | $3,021 | $9,056 |

These apply the published price tiers to the run's own volume, starting at $0.09 per GB. A provider already moving more than 150 TB a month pays $0.05 for each further gigabyte, which would make the full N=5 run about $410.

### Very large granules

The download is dominated by a small number of collections whose granules are tens or hundreds of gigabytes. At N=5 over all collections, the 20 heaviest account for 42% of the volume and the 100 heaviest for 64%.

`prefetch --max-granule-size` skips a collection when a sampled granule exceeds the limit. With a 1 GB limit:

| Collections | N | Download | With a 1 GB limit | Collections kept |
|---|---:|---:|---:|---:|
| Top 100 | 2 | 95 GB | 23 GB | 90 of 100 |
| Top 100 | 5 | 238 GB | 57 GB | 90 of 100 |
| Top 1,000 | 2 | 586 GB | 169 GB | 948 of 1,000 |
| Top 1,000 | 5 | 1,465 GB | 421 GB | 948 of 1,000 |
| All 6,022 | 2 | 3,639 GB | 961 GB | 5,833 of 6,022 |
| All 6,022 | 5 | 8,198 GB | 2,380 GB | 5,833 of 6,022 |

The collections skipped are not a random 3%: they include large, heavily used products, and a report from a capped run should say so.

## Sizing a run

| Aim | Run | Hours | Executor | Data provider |
|---|---|---:|---:|---:|
| A first look from a laptop | Top 100, N=2, 1 GB limit, outside AWS | 1.4 | $0.15 | $2 + up to $1 |
| Most of what people use, from outside AWS | Top 1,000, N=2, 1 GB limit, outside AWS | 11 | $1.26 | $15 + up to $6 |
| Every array collection, from outside AWS | All, N=5, outside AWS | 509 | $509 | $738 + up to $295 |
| Every array collection | All, N=5, in region | 26 | $2.65 | up to $295 |
| The same, in a quarter of an hour | All, N=5, in region, Lambda per collection | 0.25 | $3.51 | up to $295 |
| A deeper look at the most-used | Top 500, N=25, in region | 14 | $1.36 | up to $156 |
| Every array collection, in depth | All, N=25, in region | 113 | $11 | up to $1,258 |

The provider's figures are the storage-tier ceiling, plus data transfer for runs outside AWS; request charges are under a dollar throughout.

In region, the executor's cost is small enough that the choice between one machine and Lambda is about waiting, not money. The cost that should set the size of a run is the provider's. Outside AWS, the same full run costs the provider about three and a half times as much and the executor about 190 times as much, so anything beyond a first look belongs in region.

The choice that costs everywhere is depth: going from 5 to 100 granules per collection multiplies the run, and the provider's cost, by about 15 and still finds a 1-in-1,000 odd granule only one time in ten. Depth is better spent on the collections where a first pass found something, and a repeat run is better made on the same granules than on new ones.

## Rates used

Public list prices as found in December 2026. The machine rate is from third-party listings for us-west-2. The storage rate is from AWS's own pages; the request, transfer and Lambda rates are from third-party guides, and those sources quote them for US East, not Oregon. US regions usually share these prices, but check the us-west-2 pricing pages before relying on a figure.

| Item | Rate |
|---|---|
| Machine, general purpose, 2 vCPU and 8 GB (`m7i.large`, on demand, us-west-2) | $0.1008 per hour |
| Block storage (`gp3`) | $0.08 per GB-month |
| Lambda compute, x86 | $0.0000166667 per GB-second |
| Lambda requests | $0.20 per million |
| Lambda scratch disk above 512 MB | $0.0000000309 per GB-second |
| S3 GET requests | $0.0004 per thousand |
| S3 Intelligent-Tiering storage | $0.023 (Frequent Access), $0.0125 (Infrequent Access), $0.004 (Archive Instant Access) per GB-month |
| Data transfer, S3 to compute in the same region | free |
| Data transfer out to the internet | $0.09 per GB for the first 10 TB a month, then $0.085, $0.07, and $0.05 above 150 TB |

Spot machines are listed at a little under 40% of the on-demand rate, and Arm Lambda functions at about 20% less than x86. Neither is used here.

## Where the numbers come from

| Input | Source | How far to trust it |
|---|---|---|
| Collections, formats, granule counts | CMR collection search, `cloud_hosted=true`, with granule counts, taken 2026-11-05 | Counts are CMR's as of that date; the archive grows daily. |
| Granule size per collection | CMR granule metadata: a sample of granule sizes per collection, or the collection's catalogued average | Known for 4,379 of the 6,022 array collections. The other 1,643 were given the median for their format (25 to 45 MB), so their volumes are guesses. Catalogued sizes are sometimes wrong by a large factor. |
| Use ranking | CMR `community-usage-metrics`, access counts by short name and version | Covers most collections; those without a count rank last. |
| Parse time, 0.41 s (netCDF-4, HDF5) and 0.03 s (HDF4) | Median over 15 and 14 cached granules in one run on one workstation | Small samples. GeoTIFF was not measured and is given the netCDF-4 figure. |
| Transfer rate outside AWS, 4.5 MB/s | Four granules of 33 to 84 MB fetched from one workstation | One connection on one day. A second test a day later gave 8 to 13 MB/s, so the outside-AWS hours may be half what the tables show. Scale them by your own rate. |
| Transfer rate in region, 97 MB/s | Two 505 MB and two 28 MB granules read from a JupyterHub in us-west-2 on 2026-12-04, as one stream and as parallel 8 MB ranges | Four files from one provider on one machine. Both methods gave 96 to 99 MB/s once warm, which points to the machine's network as the limit. The Lambda figures assume a function gets the same rate, which has not been measured. |
| Parse time through the store in region, 0.5 s and about 20 s | The same four granules | Not used in the tables; see [How time is estimated](#how-time-is-estimated). |
| Whole-run rate in region, 4.0 s per granule | One `attempt --access direct` run of 20 granules from ten collections on the same JupyterHub | A check on the tables, not an input to them. Ten collections chosen to cover every access path, so not a typical mix. |
| Read-check time, 0.13 s per MB | Two granules | Indicative only. |
| Lambda start-up, 5 s; memory, 2 GB | Assumed | Not measured. Start-up decides how much more per-granule functions cost than per-collection ones. |
| Lambda limits: 15 minutes, 10 GB scratch disk, 1,000 at once | AWS's published quotas | The concurrency limit is adjustable and lower for new accounts. |
| Storage tier of the granules read | Assumed: all in Archive Instant Access | **Not known.** Only the bucket owner can see it. The figures are a ceiling. |
| Whether a range read moves the whole object to Frequent Access | Inferred from AWS's list of operations that count as access | Not confirmed by AWS documentation or by test. If only the bytes read were charged, direct mode would cost the provider far less than shown. |
| Prices | See [Rates used](#rates-used) | List prices from third-party listings, not a provider's actual rates. |

The grids assume every sampled granule is attempted once. They leave out retries, timeouts, CMR's own costs, and the collections `discover` skips as non-array formats.
