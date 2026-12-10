# discover

Phase 1: enumerate CMR collections into `output/state.json`. Supports
cloud-hosted enumeration, top-N per provider (`usage_score`-ranked),
top-N total, and an explicit `short_name[,version]` list read from a CSV.

::: vzc.discover
    handler: python
