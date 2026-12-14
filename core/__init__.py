"""Shared foundation used by every other package: config loading, ClickHouse access, contracts.

`core` holds no experiment logic. It exists so that `harness`, `pipeline`, `funnel`, `analysis`
and `console` can share plumbing without importing each other (see the import-graph
test, I-2 / I-7).
"""
