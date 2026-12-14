"""The layout a model may answer with: a short list of blocks the Ask page knows how to draw.

    stats   up to six stat cards, each one column of the result reduced to one number
    table   the result rows (optionally a subset of columns)
    chart   line | bar | area | scatter | histogram over named result columns
    note    a short markdown remark (bold, code, lists; rendered as text, never as HTML)

and optional `intervals`: a rate declared as k successes out of n. The console (never the model)
computes k / n and its Wilson 95% interval with `analysis.stats.wilson`, the Analysis page's own
function, and adds them to the result as the columns <name>, <name>_lo, <name>_hi, which blocks
may then name. A result with columns called `k` and `n` gets this without being asked.

Nothing here can carry code or markup: every field is a column name, an enum or plain text, the
model's JSON is validated against these classes (unknown fields refused), and `check` then verifies
that every column a block names exists in the result and has a usable type. A layout that fails is
replaced by `fallback`, which is also what a hand-typed query gets.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Format = Literal["number", "integer", "percent", "usd", "duration", "text"]
Agg = Literal["first", "sum", "avg", "min", "max", "count"]
ChartKind = Literal["line", "bar", "area", "scatter", "histogram"]

_Col = Annotated[str, Field(min_length=1, max_length=120)]
_Text = Annotated[str, Field(max_length=160)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stat(_Strict):
    label: Annotated[str, Field(min_length=1, max_length=80)]
    column: _Col
    agg: Agg = "first"
    format: Format = "number"
    caption: _Text = ""


class StatsBlock(_Strict):
    type: Literal["stats"]
    items: Annotated[list[Stat], Field(min_length=1, max_length=6)]


class TableBlock(_Strict):
    type: Literal["table"]
    title: _Text = ""
    columns: Annotated[list[_Col], Field(max_length=40)] = []
    formats: dict[str, Format] = {}
    limit: Annotated[int, Field(ge=1, le=1000)] = 200


class ChartBlock(_Strict):
    type: Literal["chart"]
    kind: ChartKind
    title: _Text = ""
    x: _Col
    y: Annotated[list[_Col], Field(max_length=6)] = []
    series: Annotated[str, Field(max_length=120)] = ""
    x_label: _Text = ""
    y_label: _Text = ""
    y_format: Format = "number"
    stacked: bool = False
    bins: Annotated[int, Field(ge=2, le=80)] = 20
    bin_width: Annotated[float, Field(gt=0)] | None = None


class NoteBlock(_Strict):
    type: Literal["note"]
    markdown: Annotated[str, Field(min_length=1, max_length=2000)]


Block = Annotated[StatsBlock | TableBlock | ChartBlock | NoteBlock, Field(discriminator="type")]


class Interval(_Strict):
    """rate = k / n per result row, with a Wilson 95% interval computed by the console."""

    name: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,59}$")] = "rate"
    k: _Col
    n: _Col


class UiSpec(_Strict):
    title: Annotated[str, Field(max_length=160)] = ""
    intervals: Annotated[list[Interval], Field(max_length=4)] = []
    blocks: Annotated[list[Block], Field(min_length=1, max_length=8)]


NUMERIC_RE = re.compile(r"^(?:Nullable\(|LowCardinality\()*(?:U?Int\d+|Float\d+|Decimal|Bool)")
TIME_RE = re.compile(r"^(?:Nullable\(|LowCardinality\()*Date")


def is_numeric(ch_type: str) -> bool:
    return bool(NUMERIC_RE.match(ch_type or ""))


def is_time(ch_type: str) -> bool:
    return bool(TIME_RE.match(ch_type or ""))


def parse(data: Any) -> tuple[UiSpec | None, list[str]]:
    """Validate a model's JSON. Returns (spec, []) or (None, reasons)."""
    try:
        return UiSpec.model_validate(data), []
    except ValidationError as exc:
        return None, [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:12]]


COMPUTED_TYPE = "Nullable(Float64)"
SMALL_N = 10


def _count(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number == number and number == int(number) and number >= 0 else None


def auto_intervals(columns: list[dict[str, str]]) -> list[Interval]:
    """A result with numeric columns named `k` and `n` is a rate: it gets `rate`, `rate_lo`, `rate_hi`."""
    types = {c["name"]: c.get("type", "") for c in columns}
    if is_numeric(types.get("k", "")) and is_numeric(types.get("n", "")):
        return [Interval(name="rate", k="k", n="n")]
    return []


def apply_intervals(spec: UiSpec, view: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """(the result with the declared rates and their Wilson 95% intervals added as columns, problems).

    The arithmetic is `analysis.stats.wilson`, the function behind the Analysis page, so a rate
    shown here and there for the same counts carries the same interval. A row whose counts are not
    whole numbers with 0 <= k <= n and n > 0 gets NULL for all three. A result column that already
    has one of the three names is replaced: what is drawn is always the console's own figure."""
    from analysis import stats as S

    base_cols = [c for c in view.get("columns", []) if not c.get("computed")]
    keep = [i for i, c in enumerate(view.get("columns", [])) if not c.get("computed")]
    rows = [[row[i] for i in keep] for row in view.get("rows", [])]
    types = {c["name"]: c.get("type", "") for c in base_cols}
    index = {c["name"]: i for i, c in enumerate(base_cols)}
    problems: list[str] = []
    wanted = list(spec.intervals) or auto_intervals(base_cols)
    columns = [dict(c) for c in base_cols]
    meta: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in wanted:
        bad = [f"intervals: no column named {col!r} in the result (columns: {', '.join(types) or 'none'})"
               for col in (item.k, item.n) if col not in types]
        bad += [f"intervals: {col!r} is {types[col]}, not a count" for col in (item.k, item.n) if col in types and not is_numeric(types[col])]
        if item.name in seen or item.name in (item.k, item.n):
            bad.append(f"intervals: the name {item.name!r} is already used")
        if bad:
            problems.extend(bad)
            continue
        seen.add(item.name)
        names = (item.name, f"{item.name}_lo", f"{item.name}_hi")
        slots = []
        for name in names:
            if name in index:
                columns[index[name]] = {"name": name, "type": COMPUTED_TYPE, "computed": True}
            else:
                index[name] = len(columns)
                columns.append({"name": name, "type": COMPUTED_TYPE, "computed": True})
            slots.append(index[name])
        ki, ni = index[item.k], index[item.n]
        smallest: int | None = None
        for row in rows:
            row.extend([None] * (len(columns) - len(row)))
            k, n = _count(row[ki]), _count(row[ni])
            values: tuple[float | None, float | None, float | None] = (None, None, None)
            if k is not None and n is not None and n > 0 and k <= n:
                p = S.wilson(k, n)
                values = (p.rate, p.lo, p.hi)
                smallest = n if smallest is None else min(smallest, n)
            for slot, value in zip(slots, values, strict=True):
                row[slot] = value
        meta.append({"name": names[0], "lo": names[1], "hi": names[2], "k": item.k, "n": item.n, "method": "wilson", "conf": 0.95,
                     "min_n": smallest})
    for row in rows:
        row.extend([None] * (len(columns) - len(row)))
    return {**view, "columns": columns, "rows": rows, "intervals": meta}, problems


def warnings(spec: UiSpec, view: dict[str, Any]) -> list[str]:
    """Things a reader should know before trusting the picture: a comparison with one group left,
    rates resting on very few runs."""
    columns, rows = view.get("columns", []), view.get("rows", [])
    index = {c["name"]: i for i, c in enumerate(columns)}
    out: list[str] = []
    for block in spec.blocks:
        if isinstance(block, ChartBlock) and block.series and block.series in index and len(rows) > 1:
            groups = {str(row[index[block.series]]) for row in rows}
            if len(groups) == 1:
                cut = " The query hit its row limit, so other groups were probably cut off." if view.get("truncated") else \
                      " If you expected more, a LIMIT in the query may have dropped the others."
                out.append(f"The chart is split by {block.series}, but the result holds only one value of it ({next(iter(groups))})." + cut)
    for item in view.get("intervals") or []:
        if item.get("min_n") is not None and item["min_n"] < SMALL_N:
            out.append(f"Some values of {item['name']} rest on fewer than {SMALL_N} rows (smallest {item['n']} = {item['min_n']}): "
                       "read the interval, not the point.")
    return list(dict.fromkeys(out))


def check(spec: UiSpec, columns: list[dict[str, str]]) -> list[str]:
    """Why `spec` cannot be drawn over a result with these columns ([] when it can)."""
    types = {c["name"]: c.get("type", "") for c in columns}
    problems: list[str] = []

    def known(name: str, where: str) -> bool:
        if name not in types:
            problems.append(f"{where}: no column named {name!r} in the result (columns: {', '.join(types) or 'none'})")
            return False
        return True

    for i, block in enumerate(spec.blocks):
        where = f"blocks[{i}] ({block.type})"
        if isinstance(block, StatsBlock):
            for item in block.items:
                if known(item.column, where) and item.agg in ("sum", "avg") and not is_numeric(types[item.column]):
                    problems.append(f"{where}: {item.agg} needs a numeric column, {item.column!r} is {types[item.column]}")
        elif isinstance(block, TableBlock):
            for name in [*block.columns, *block.formats]:
                known(name, where)
        elif isinstance(block, ChartBlock):
            known(block.x, where)
            if block.series:
                known(block.series, where)
            if block.kind == "histogram":
                if block.x in types and not is_numeric(types[block.x]):
                    problems.append(f"{where}: a histogram bins a numeric column, {block.x!r} is {types[block.x]}")
                continue
            if not block.y:
                problems.append(f"{where}: a {block.kind} chart needs at least one y column")
            if block.series and len(block.y) > 1:
                problems.append(f"{where}: use either several y columns or one y column split by `series`, not both")
            for name in block.y:
                if known(name, where) and not is_numeric(types[name]):
                    problems.append(f"{where}: y column {name!r} is {types[name]}, not a number")
            if block.kind == "scatter" and block.x in types and not (is_numeric(types[block.x]) or is_time(types[block.x])):
                problems.append(f"{where}: a scatter needs a numeric or time x column, {block.x!r} is {types[block.x]}")
    return problems


def fallback(columns: list[dict[str, str]], rows: list[list[Any]], title: str = "") -> UiSpec:
    """A plain layout computed from the result alone: a chart of the first measure when the shape is
    obvious (measures of different scale never share an axis), and the table."""
    blocks: list[Any] = []
    columns = [c for c in columns if not c.get("computed")]
    intervals = auto_intervals(columns)
    numeric = [c["name"] for c in columns if is_numeric(c.get("type", ""))]
    times = [c["name"] for c in columns if is_time(c.get("type", ""))]
    labels = [c["name"] for c in columns if c["name"] not in numeric and c["name"] not in times]
    measure, fmt = (["rate"], "percent") if intervals else (numeric[:1], "number")
    if len(rows) == 1 and numeric:
        items = [Stat(label="rate", column="rate", format="percent")] if intervals else []
        blocks.append(StatsBlock(type="stats", items=(items + [Stat(label=name, column=name) for name in numeric if name != "rate"])[:6]))
    elif len(rows) > 1 and numeric:
        # a time column with two or more label columns would repeat every x: the table says it better
        if times and len(labels) <= 1:
            blocks.append(ChartBlock(type="chart", kind="line", x=times[0], y=measure, y_format=fmt, series=labels[0] if labels else ""))
        elif not times and labels and len(rows) <= 40:
            blocks.append(ChartBlock(type="chart", kind="bar", x=labels[0], y=measure, y_format=fmt,
                                     series=labels[1] if len(labels) == 2 else ""))
    blocks.append(TableBlock(type="table"))
    return UiSpec(title=title[:160], intervals=intervals, blocks=blocks)
