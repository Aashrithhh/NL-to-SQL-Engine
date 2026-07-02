from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any


FormatKind = str
VizHint = str
ForcedPresentationMode = str


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, Decimal):
        return float(value)
    return None


def _guess_format(key: str, value: Any) -> FormatKind:
    key_l = key.lower()
    if isinstance(value, (date, datetime)) or "date" in key_l:
        return "date"
    if "percent" in key_l or key_l.endswith("_pct") or key_l.endswith("_percentage"):
        return "percentage"
    if "amount" in key_l or "spend" in key_l or "total" in key_l or "cost" in key_l:
        return "currency"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float) or isinstance(value, Decimal):
        return "decimal"
    return "text"


def _looks_like_date_value(value: Any) -> bool:
    if isinstance(value, (date, datetime)):
        return True
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _is_date_like_key(key: str) -> bool:
    key_l = key.lower()
    return "date" in key_l or "time" in key_l or "month" in key_l or "year" in key_l


def _numeric_compatibility_ratio(rows: list[dict[str, Any]], key: str) -> float:
    non_null = [row.get(key) for row in rows if row.get(key) is not None]
    if not non_null:
        return 0.0
    numeric = [v for v in non_null if _to_float(v) is not None]
    return len(numeric) / len(non_null)


def _date_compatibility_ratio(rows: list[dict[str, Any]], key: str) -> float:
    non_null = [row.get(key) for row in rows if row.get(key) is not None]
    if not non_null:
        return 0.0
    date_like = [v for v in non_null if _looks_like_date_value(v)]
    return len(date_like) / len(non_null)


def _find_time_key(keys: list[str], rows: list[dict[str, Any]]) -> str | None:
    for key in keys:
        if _is_date_like_key(key) and _date_compatibility_ratio(rows, key) >= 0.8:
            return key
    for key in keys:
        if _date_compatibility_ratio(rows, key) >= 0.8:
            return key
    return None


def _find_numeric_series_keys(keys: list[str], rows: list[dict[str, Any]], excluded: set[str]) -> list[str]:
    out: list[str] = []
    for key in keys:
        if key in excluded:
            continue
        if _numeric_compatibility_ratio(rows, key) >= 0.8:
            out.append(key)
    return out


def _find_categorical_key(keys: list[str], rows: list[dict[str, Any]], excluded: set[str]) -> str | None:
    for key in keys:
        if key in excluded:
            continue
        if _is_date_like_key(key):
            continue
        if _numeric_compatibility_ratio(rows, key) < 0.5:
            return key
    for key in keys:
        if key not in excluded:
            return key
    return None


def _build_timeline_block(keys: list[str], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(rows) < 2:
        return None
    x_key = _find_time_key(keys, rows)
    if not x_key:
        return None
    y_keys = _find_numeric_series_keys(keys, rows, excluded={x_key})
    if not y_keys:
        return None
    series = []
    for key in y_keys[:3]:
        fmt = _guess_format(key, rows[0].get(key))
        series.append({"key": key, "label": _titleize(key), "format": fmt})
    points: list[dict[str, Any]] = []
    for row in rows:
        x_raw = row.get(x_key)
        x_fmt = format_value(x_raw, "date")
        point: dict[str, Any] = {"x": x_fmt}
        has_metric = False
        for s in series:
            value = row.get(s["key"])
            n = _to_float(value)
            point[s["key"]] = n
            if n is not None:
                has_metric = True
        if has_metric:
            points.append(point)
    if len(points) < 2:
        return None
    return {
        "type": "timeline",
        "x_key": x_key,
        "x_label": _titleize(x_key),
        "series": series,
        "points": points,
        "row_count": len(rows),
    }


def _build_bar_chart_block(keys: list[str], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not rows:
        return None
    x_key = _find_categorical_key(keys, rows, excluded=set())
    if not x_key:
        return None
    y_keys = _find_numeric_series_keys(keys, rows, excluded={x_key})
    if not y_keys:
        return None
    series = []
    for key in y_keys[:3]:
        fmt = _guess_format(key, rows[0].get(key))
        series.append({"key": key, "label": _titleize(key), "format": fmt})
    bars: list[dict[str, Any]] = []
    for row in rows:
        x_raw = row.get(x_key)
        if x_raw is None:
            continue
        bar: dict[str, Any] = {"x": str(x_raw)}
        has_metric = False
        for s in series:
            value = row.get(s["key"])
            n = _to_float(value)
            bar[s["key"]] = n
            if n is not None:
                has_metric = True
        if has_metric:
            bars.append(bar)
    if not bars:
        return None
    return {
        "type": "chart_bar",
        "x_key": x_key,
        "x_label": _titleize(x_key),
        "series": series,
        "bars": bars,
        "row_count": len(rows),
    }


def format_value(value: Any, fmt: FormatKind) -> str:
    if value is None:
        return "-"
    if fmt == "text":
        return str(value)
    if fmt == "date":
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d")
        if isinstance(value, date):
            return value.strftime("%Y-%m-%d")
        return str(value)

    n = _to_float(value)
    if n is None:
        return str(value)

    if fmt == "currency":
        return f"${n:,.2f}"
    if fmt == "percentage":
        # If value looks like ratio, show as percentage.
        if abs(n) <= 1:
            n = n * 100
        return f"{n:,.2f}%"
    if fmt == "integer":
        return f"{int(round(n)):,}"
    return f"{n:,.4f}".rstrip("0").rstrip(".")


def _titleize(name: str) -> str:
    return name.replace("_", " ").strip()


def build_presentation(
    user_message: str,
    rows: list[dict[str, Any]],
    viz_hint: VizHint = "none",
    force_mode: ForcedPresentationMode = "auto",
) -> dict[str, Any]:
    """Build a structured, UI-friendly response payload.

    Output schema:
    {
      "version": 1,
      "blocks": [
        {"type": "narrative", "text": "..."},
        {"type": "kpi", "label": "...", "value": 123, "format": "currency"},
        {"type": "list", "title": "...", "items": ["...", "..."]},
        {"type": "table", "columns": [...], "rows": [...]}
      ]
    }
    """
    if not rows:
        return {
            "version": 1,
            "blocks": [
                {
                    "type": "narrative",
                    "text": "I checked the data, but nothing came back for that. Try adjusting filters or broadening the question.",
                }
            ],
        }

    blocks: list[dict[str, Any]] = []
    row_count = len(rows)
    first = rows[0]
    keys = list(first.keys())

    blocks.append(
        {
            "type": "narrative",
            "text": f"I found {row_count:,} matching row{'s' if row_count != 1 else ''} for: {user_message.strip()}",
        }
    )

    # Hint-driven chart blocks are only emitted when strict compatibility checks pass.
    if force_mode == "timeline" or viz_hint == "timeline":
        timeline = _build_timeline_block(keys, rows)
        if timeline is not None:
            blocks.append(timeline)
            return {"version": 1, "blocks": blocks}
    if force_mode == "bar" or viz_hint == "bar":
        bar = _build_bar_chart_block(keys, rows)
        if bar is not None:
            blocks.append(bar)
            return {"version": 1, "blocks": blocks}

    # Single metric response
    if row_count == 1 and len(keys) == 1:
        key = keys[0]
        value = first.get(key)
        fmt = _guess_format(key, value)
        blocks.append(
            {
                "type": "kpi",
                "label": _titleize(key),
                "value": value,
                "display": format_value(value, fmt),
                "format": fmt,
            }
        )
        return {"version": 1, "blocks": blocks}

    # Small one-row response -> KPI blocks for numeric fields
    if row_count == 1 and len(keys) <= 6:
        for key in keys:
            value = first.get(key)
            fmt = _guess_format(key, value)
            if fmt in ("currency", "percentage", "integer", "decimal"):
                blocks.append(
                    {
                        "type": "kpi",
                        "label": _titleize(key),
                        "value": value,
                        "display": format_value(value, fmt),
                        "format": fmt,
                    }
                )
        if len(blocks) > 1:
            return {"version": 1, "blocks": blocks}

    # Small result set -> list block (disabled when table or an explicit bar chart is requested).
    if (
        force_mode != "table"
        and viz_hint != "bar"
        and force_mode != "bar"
        and row_count <= 10
        and len(keys) <= 4
    ):
        items: list[str] = []
        for row in rows:
            parts: list[str] = []
            for key in keys:
                val = row.get(key)
                fmt = _guess_format(key, val)
                parts.append(f"{_titleize(key)}: {format_value(val, fmt)}")
            items.append(", ".join(parts))
        blocks.append({"type": "list", "title": "Results", "items": items})
        return {"version": 1, "blocks": blocks}

    # Default tabular block
    columns = []
    for key in keys:
        fmt = _guess_format(key, first.get(key))
        columns.append({"key": key, "label": _titleize(key), "format": fmt})

    table_rows: list[dict[str, Any]] = []
    for row in rows[:100]:
        out: dict[str, Any] = {}
        for c in columns:
            key = c["key"]
            out[key] = {
                "raw": row.get(key),
                "display": format_value(row.get(key), c["format"]),
            }
        table_rows.append(out)

    blocks.append(
        {
            "type": "table",
            "columns": columns,
            "rows": table_rows,
            "row_count": row_count,
            "truncated": row_count > 100,
        }
    )
    return {"version": 1, "blocks": blocks}
