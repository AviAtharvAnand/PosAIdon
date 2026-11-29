"""Structured, read-only queries over the MonitorWater CSV.

The AI router describes a query as JSON (filters, optional group_by, metric);
this module validates it against a whitelist of fields and runs it with pandas.
No generated code is ever executed, and every number in the result comes from
the CSV.

Spec shape:
    {"filters": [{"field": "surface_water_type", "op": "eq", "value": "River"}],
     "group_by": "month" | null,
     "metric": "count" | "median" | "mean" | "min" | "max" | "distinct_sites",
     "metric_field": "ph" | null,
     "min_count": 500 | null,
     "sort": "desc" | "asc",
     "limit": 10}
"""
import calendar
from functools import lru_cache

import pandas as pd

from panalyze import _load, _ph_cap_note, PH_KIT_CAP

# friendly name -> (dataframe column, kind, description for prompts/summaries)
FIELDS = {
    # numeric measurements
    "ph": ("ph_clean", "num", "pH (cleaned)"),
    "water_temperature_c": ("water_temperature_c", "num", "water temperature, °C (all converted to °C)"),
    "dissolved_oxygen": ("_do_combined", "num", "dissolved oxygen, mg/L and ppm combined (ppm ≈ mg/L)"),
    "dissolved_oxygen_mg_l": ("dissolved_oxygen_mg_l", "num", "dissolved oxygen recorded in mg/L"),
    "dissolved_oxygen_ppm": ("dissolved_oxygen_ppm", "num", "dissolved oxygen recorded in ppm"),
    "turbidity_jtu": ("turbidity_jtu", "num", "turbidity in JTU"),
    "turbidity_ntu": ("turbidity_ntu", "num", "turbidity in NTU"),
    "secchi_cm": ("turbidity_secchi_cm", "num", "Secchi disk depth, cm"),
    "salinity_ppt": ("salinity_ppt", "num", "salinity, ppt"),
    "nitrate_n": ("nitrate_mg_l_n", "num", "nitrate, mg/L as N"),
    "nitrate_no3": ("nitrate_mg_l_no3", "num", "nitrate, mg/L as NO3"),
    "phosphate_p": ("phosphate_mg_l_p", "num", "phosphate, mg/L as P"),
    "air_temperature_c": ("air_temperature_c", "num", "air temperature, °C"),
    "group_size": ("Number of people in your group", "num", "number of people in the monitoring group"),
    "year": ("monitoring_year", "num", "monitoring year"),
    "month": ("_month", "num", "calendar month 1-12"),
    # categorical form fields
    "site_name": ("label", "cat", "monitoring site name"),
    "waterbody_name": ("Waterbody name", "cat", "waterbody name"),
    "surface_water_type": ("Surface water type", "cat", "Stream/Creek, River, Lake, Pond, Estuary, ..."),
    "fecal_coliform": ("Fecal Coliform", "cat", "Present / Absent"),
    "macroinvertebrate_data": ("Do you have macroinvertebrate data?", "cat", "Yes / No"),
    "precipitation": ("Recent precipitation at water testing site", "cat",
                      "Clear skies, Cloudy, Rain (measurable), Snow, Sleet, Hail"),
    "land_use": ("Land surrounding water testing site", "cat",
                 "Park, Residential, Agricultural, Commercial, Industrial, Wilderness, Other"),
    "water_temperature_units": ("Water Temperature (units)", "cat", "originally reported unit: °C / °F"),
    "dissolved_oxygen_units": ("Dissolved Oxygen (units)", "cat", "originally reported unit: mg/L / ppm"),
    "turbidity_units": ("Turbidity (units)", "cat", "originally reported unit: JTU / NTU / cm"),
    "nitrate_units": ("Nitrate (units)", "cat", "originally reported unit: mg/L-N / mg/L-NO3"),
    "quality_flags": ("quality_flags", "cat", "data quality flags (use contains)"),
}

OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "contains", "in"}
METRICS = {"count", "median", "mean", "min", "max", "distinct_sites"}
OP_WORDS = {"eq": "=", "ne": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤",
            "contains": "contains", "in": "is one of"}
MAX_LIMIT = 15


def fields_line():
    """One-line list of every queryable field, for the dataset summary."""
    return "; ".join(f"{name} ({desc})" for name, (_, _, desc) in FIELDS.items())


@lru_cache(maxsize=1)
def _frame():
    df = _load()
    df["_month"] = df["monitoring_datetime"].dt.month
    df["_do_combined"] = df["dissolved_oxygen_mg_l"].fillna(df["dissolved_oxygen_ppm"])
    df["Number of people in your group"] = pd.to_numeric(df["Number of people in your group"], errors="coerce")
    for column in ("air_temperature_c", "turbidity_secchi_cm"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    return df


def validate_spec(raw):
    """Return a cleaned spec, or None if anything is outside the whitelist."""
    if not isinstance(raw, dict):
        return None
    filters = []
    for item in raw.get("filters") or []:
        if not isinstance(item, dict):
            return None
        field, op, value = item.get("field"), str(item.get("op", "eq")).lower(), item.get("value")
        if field not in FIELDS or op not in OPS or value is None:
            return None
        kind = FIELDS[field][1]
        if kind == "num" and op in {"gt", "gte", "lt", "lte", "eq", "ne"}:
            try:
                value = float(value)
            except (TypeError, ValueError):
                return None
        if op == "in" and not isinstance(value, list):
            value = [value]
        filters.append({"field": field, "op": op, "value": value})

    group_by = raw.get("group_by") or None
    if group_by is not None and group_by not in FIELDS:
        return None
    metric = str(raw.get("metric") or "count").lower()
    if metric not in METRICS:
        return None
    metric_field = raw.get("metric_field") or None
    if metric in {"median", "mean", "min", "max"}:
        if metric_field not in FIELDS or FIELDS[metric_field][1] != "num":
            return None
    elif metric_field is not None and metric_field not in FIELDS:
        metric_field = None

    try:
        min_count = int(raw["min_count"]) if raw.get("min_count") is not None else None
    except (TypeError, ValueError):
        min_count = None
    try:
        limit = max(5, min(MAX_LIMIT, int(raw.get("limit") or 10)))
    except (TypeError, ValueError):
        limit = 10
    sort = "asc" if str(raw.get("sort", "desc")).lower() == "asc" else "desc"
    return {"filters": filters, "group_by": group_by, "metric": metric,
            "metric_field": metric_field, "min_count": min_count, "sort": sort, "limit": limit}


def _mask(df, f):
    column, kind, _ = FIELDS[f["field"]]
    series, op, value = df[column], f["op"], f["value"]
    if kind == "num" and op not in {"contains", "in"}:
        return {"eq": series == value, "ne": series.notna() & (series != value),
                "gt": series > value, "gte": series >= value,
                "lt": series < value, "lte": series <= value}[op]
    text = series.astype("string").str.strip().str.lower()
    if op == "contains":
        return text.str.contains(str(value).strip().lower(), regex=False, na=False)
    if op == "in":
        wanted = {str(v).strip().lower() for v in value}
        if kind == "num":
            return series.isin([float(v) for v in value])
        return text.isin(wanted).fillna(False)
    if op == "eq":
        return text.eq(str(value).strip().lower()).fillna(False)
    if op == "ne":
        return series.notna() & text.ne(str(value).strip().lower()).fillna(False)
    return text.notna() & False


def _describe(spec):
    parts = [f"{f['field']} {OP_WORDS[f['op']]} {f['value']}" for f in spec["filters"]]
    what = spec["metric"] if spec["metric"] in {"count", "distinct_sites"} else f"{spec['metric']} of {spec['metric_field']}"
    text = f"{what} of records" + (f" where {' AND '.join(parts)}" if parts else " (all records)")
    if spec["group_by"]:
        text += f", grouped by {spec['group_by']}"
        if spec["min_count"]:
            text += f" (groups with at least {spec['min_count']} values)"
    return text


def _group_label(field, value):
    if field == "month" and pd.notna(value):
        return calendar.month_name[int(value)]
    if field == "year" and pd.notna(value):
        return str(int(value))
    return str(value)


def _fmt(value, metric):
    if metric in {"count", "distinct_sites"}:
        return f"{int(value):,}"
    return f"{value:.2f}"


def run_query(spec):
    df = _frame()
    mask = pd.Series(True, index=df.index)
    for f in spec["filters"]:
        mask &= _mask(df, f).fillna(False).astype(bool)
    rows = df[mask]
    metric, metric_field, group_by = spec["metric"], spec["metric_field"], spec["group_by"]
    value_column = FIELDS[metric_field][0] if metric_field else None

    lines = ["CUSTOM QUERY RESULT (computed from the full MonitorWater CSV; numbers are exact):",
             f"Query: {_describe(spec)}",
             f"Records matching the filters: {len(rows):,} of {len(df):,}"]

    def aggregate(frame):
        if metric == "count":
            return len(frame) if value_column is None else int(frame[value_column].notna().sum())
        if metric == "distinct_sites":
            return frame["site_key"].nunique()
        values = frame[value_column].dropna()
        return getattr(values, metric)() if len(values) else float("nan")

    if group_by is None:
        result = aggregate(rows)
        n_values = int(rows[value_column].notna().sum()) if value_column else len(rows)
        lines.append(f"Result: {_fmt(result, metric) if pd.notna(result) else 'no values'}"
                     + (f" (from {n_values:,} values)" if metric not in {"count", "distinct_sites"} else ""))
    else:
        group_column = FIELDS[group_by][0]
        # Sites are a name AT a GPS point (as in the ranking analysis), so records
        # from different places that share a name are never merged.
        keys = [group_column, "site_key"] if group_by == "site_name" else group_column
        grouped = rows.dropna(subset=[group_column]).groupby(keys)
        table = pd.DataFrame({
            "value": grouped.apply(aggregate, include_groups=False),
            "n": grouped.apply(lambda g: int(g[value_column].notna().sum()) if value_column else len(g),
                               include_groups=False),
        })
        if spec["min_count"]:
            table = table[table["n"] >= spec["min_count"]]
        table = table.dropna(subset=["value"]).sort_values("value", ascending=spec["sort"] == "asc")
        if table.empty:
            lines.append("Result: no groups meet the conditions.")
        else:
            # Always show every group tied with the top value.
            top_value = table["value"].iloc[0]
            ties = table[table["value"] == top_value]
            shown = table.head(max(spec["limit"], len(ties)))
            lines.append(f"Groups: {len(table):,} (showing {len(shown):,}, "
                         f"{'lowest' if spec['sort'] == 'asc' else 'highest'} first)")
            for key, row in shown.iterrows():
                extra = "" if metric == "count" and value_column is None else f" (n={int(row['n']):,})"
                if group_by == "site_name":
                    name, site_key = key
                    label = f"{name} [GPS: {site_key}]"
                else:
                    label = _group_label(group_by, key)
                lines.append(f"- {label}: {_fmt(row['value'], metric)}{extra}")
            if len(ties) > 1:
                lines.append(f"TIE: {len(ties)} groups share the "
                             f"{'lowest' if spec['sort'] == 'asc' else 'highest'} value "
                             f"({_fmt(top_value, metric)}): "
                             + ", ".join(k[0] if group_by == "site_name" else _group_label(group_by, k)
                                         for k in ties.index)
                             + ". Report all of them, not a single winner.")
            if metric == "count" and value_column is None:
                lines.append(f"Total across all groups: {int(table['value'].sum()):,} records"
                             + (f"; {rows['site_key'].nunique():,} distinct GPS points" if group_by == "site_name" else ""))

    lines += _notes(spec, rows)
    return {"context": "\n".join(lines), "chart": []}


def _notes(spec, rows):
    used = {f["field"] for f in spec["filters"]} | {spec["metric_field"], spec["group_by"]}
    notes = []
    if "dissolved_oxygen" in used:
        do_filters = [f for f in spec["filters"] if f["field"] == "dissolved_oxygen"]
        mg = rows["dissolved_oxygen_mg_l"].notna()
        ppm = rows["dissolved_oxygen_ppm"].notna() & ~mg
        notes.append(
            f"DO UNITS: dissolved_oxygen combines mg/L and ppm readings (PosAIdon treats ppm ≈ mg/L, "
            f"which holds for dilute freshwater). Of the matching records, {int(mg.sum()):,} are mg/L "
            f"and {int(ppm.sum()):,} are ppm. Say that units were combined and give both counts."
            + (" Many ppm values come from colour kits that read in whole steps." if do_filters else "")
        )
    ph_filtered = any(f["field"] == "ph" for f in spec["filters"])
    if ph_filtered or (spec["metric_field"] == "ph" and spec["metric"] in {"min", "max"}):
        ph = rows["ph_clean"]
        zeros = int((ph == 0).sum())
        if zeros:
            unflagged = int(((ph == 0) & rows["quality_flags"].isna()).sum())
            notes.append(
                f"IMPLAUSIBLE VALUES: {zeros:,} matching pH readings are exactly 0 ({unflagged:,} carry no "
                "quality flag). pH 0 is not physically plausible for natural water; these are likely data-entry "
                "errors and should not be trusted."
            )
        if int((ph == PH_KIT_CAP).sum()):
            notes.append(_ph_cap_note())
    if spec["group_by"] == "site_name" or any(f["field"] == "site_name" for f in spec["filters"]):
        notes.append("SITES: names are labels. One GPS point can hold several names (e.g. surface and "
                     "bottom samples), so list every matching name rather than only one.")
    notes.append("These are descriptive counts of volunteer records with uneven sampling; they do not "
                 "establish water safety.")
    return notes
