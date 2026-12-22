"""Reference consumer for the QCEW layer employment-wages: a structured request
becomes SQL in the neutral dialect, or a refusal with its reason. No model, no network.

Request keys: ``measure`` (a layer measure id), ``area`` (one code) or ``areas`` (``{kind:
county, state: "10"}``: one row per county of a state), ``industry``, ``ownership``, ``year``,
``qtr`` or ``qtrs`` (quarterly measures: one quarter, or several quarters of the year) and
optional ``level`` (agglvl_code; derived when absent).

The answer is a value and one counter per rule of no value of the measure (D-038), in columns
named by the companions: no status column. A row that matches a rule gives no value and is
counted by the first rule it matches, so a value beside a counter above 0 is the aggregate of
the other rows. When no row matches the request at all, every column is NULL, the counters
too; a cell whose only row is no record comes back as no value, 0 withheld cells and 1 row
without a record.

A request the published rows cannot answer is refused: ``compile`` raises ``Refusal`` and the
message is the reason. Refused are a cell BLS publishes at no aggregation level, a quarter
after the last one in which the level holds records (``records_through`` in the level matrix),
a C area the layer does not list as an MSA or a MicroSA, a breakdown other than the counties
of a state, and several quarters for a measure that is not aggregated over ``qtr``
(``non_additive_over``): a level of four quarters is not their sum.

What it takes from the layer: every measure expression, its rules of no value (concept and
companion) and the fields it is not aggregated over, the level matrix with its
``records_through``, the kind of every C area, the area-kind predicates and the distinct rule
for area titles. What it keeps itself: the shapes of the area and industry codes, the two
ownership codes that are overlapping totals, the measure it points to when it refuses a level
over several quarters, and the join condition behind ``qtrly.to-area``.
"""

from typing import Any

# own_code 8 and 9 are totals over other ownership codes (the ownership title file); the level
# matrix has a row for each level they are published at
OWNERSHIP_TOTALS = {"8": "total_government", "9": "total_ui_covered"}
# where the level of a year is, for a level the layer does not aggregate over quarters
YEAR_LEVEL = {"employment_month3": "annual_employment", "employment_avg": "annual_employment"}


class Refusal(ValueError):
    """A request the consumer does not answer. The message is the reason."""


def _get(items: Any, key: str) -> Any:
    found = next((i for i in items or [] if i.id == key), None)
    if found is None:
        raise ValueError(f"the layer has no {key!r}")
    return found


def _quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _rows(layer: Any, concept: str) -> list[dict[str, str]]:
    table = _get(layer.concepts, concept).values_table
    return [dict(zip(table.columns, map(str, row), strict=True)) for row in table.rows]


def _geography(layer: Any, area: str) -> str:
    if area.startswith("CS"):
        return "csa"
    if area.startswith("C"):
        kinds = {row["area_fips"]: row["kind"] for row in _rows(layer, "cbsa_kind")}
        if area not in kinds:
            raise Refusal(
                f"area {area}: the code does not tell an MSA from a MicroSA (F-0009), and "
                "cbsa_kind in the layer does not list it"
            )
        return kinds[area]
    if area.startswith("US"):
        return "nation"
    return "state" if area[2:] == "000" else "county"


def _industry_level(industry: str) -> str:
    if industry == "10":
        return "total"
    if industry in ("101", "102"):
        return "domain"
    if len(industry) == 4 and industry.startswith("10"):
        return "supersector"
    if "-" in industry or len(industry) == 2:
        return "sector"
    return f"naics{len(industry)}"


def _ownership(industry_level: str, ownership: str) -> str:
    if ownership in OWNERSHIP_TOTALS:
        return OWNERSHIP_TOTALS[ownership]
    return "total" if industry_level == "total" and ownership == "0" else "by_ownership"


def _matrix_row(layer: Any, geography: str, industry: str, ownership: str) -> dict[str, str]:
    industry_level = _industry_level(industry)
    wanted = {
        "geography": geography,
        "industry_level": industry_level,
        "ownership": _ownership(industry_level, ownership),
    }
    for row in _rows(layer, "level_matrix"):
        if all(row[k] == v for k, v in wanted.items()):
            return row
    cell = ", ".join(wanted.values())
    raise Refusal(
        f"level_matrix in the layer has no level for ({cell}): BLS publishes no such cell"
    )


def level(layer: Any, area: str, industry: str, ownership: str) -> str:
    """agglvl_code looked up in the layer's level matrix (the A4 table)."""
    return _matrix_row(layer, _geography(layer, area), industry, ownership)["agglvl_code"]


def _quarters(request: dict[str, Any], measure: Any) -> list[str]:
    """The quarters of a quarterly request, or a refusal when the measure is not aggregated
    over ``qtr`` and the request names several (D-038)."""
    quarters = sorted({str(q) for q in request.get("qtrs") or [request["qtr"]]})
    if len(quarters) > 1 and "qtr" in (measure.non_additive_over or []):
        pointer = YEAR_LEVEL.get(measure.id)
        raise Refusal(
            f"{measure.id} is not aggregated over qtr (non_additive_over in the layer, D-038) "
            f"and the request names {len(quarters)} quarters of {request['year']}: a level of "
            "several quarters is not their sum"
            + (f". {pointer} holds the level of the year" if pointer else "")
        )
    return quarters


def _checked_level(
    request: dict[str, Any], layer: Any, geography: str, last_quarter: str | None
) -> str:
    """The level of the request, or a refusal when the level holds no records in its period.
    ``last_quarter`` is the last quarter asked for, None for an annual row."""
    row = _matrix_row(layer, geography, request["industry"], request["ownership"])
    through = row["records_through"]
    annual = last_quarter is None
    if through != "open":
        # an annual row needs every quarter of its year
        asked = f"{request['year']}q{4 if annual else last_quarter}"
        if asked > through:
            period = request["year"] if annual else asked
            cell = f"{row['geography']}, {row['industry_level']}, {row['ownership']}"
            raise Refusal(
                f"level {row['agglvl_code']} ({cell}) holds records through {through} and the "
                f"request is for {period}: level_matrix in the layer, F-0012"
            )
    return row["agglvl_code"]


def _rules(layer: Any, measure: Any) -> list[tuple[str, str]]:
    """(predicate, companion id) of each rule of no value of the measure, in order (D-038)."""
    return [
        (_get(layer.concepts, rule.concept).predicate, rule.companion)
        for rule in measure.no_value_when or []
    ]


def _case(rules: list[tuple[str, str]], taken: str, other: str) -> str:
    """A CASE over the predicates in order: ``taken`` for a row a rule matches, ``other`` for
    the rest. A predicate that is NULL on a row does not match, so the row falls through."""
    whens = " ".join(f"WHEN {predicate} THEN {taken}" for predicate, _ in rules)
    return f"CASE {whens} ELSE {other} END"


def _counter(rules: list[tuple[str, str]], at: int) -> str:
    """1 for a row that rule ``at`` is the first to match, else 0: one row, one counter."""
    earlier = " ".join(f"WHEN {predicate} THEN 0" for predicate, _ in rules[:at])
    return f"CASE {earlier} WHEN {rules[at][0]} THEN 1 ELSE 0 END".replace("  ", " ")


def compile(request: dict[str, Any], layer: Any) -> str:
    measure = _get(layer.measures, request["measure"])
    entity = measure.grain.entity
    rules = _rules(layer, measure)
    filters = [
        f"{entity}.industry_code = {_quote(request['industry'])}",
        f"{entity}.own_code = {_quote(request['ownership'])}",
        f"{entity}.year = {_quote(request['year'])}",
    ]
    last_quarter = None
    if entity == "qtrly":
        quarters = _quarters(request, measure)
        last_quarter = quarters[-1]
        if len(quarters) == 1:
            filters.append(f"{entity}.qtr = {_quote(quarters[0])}")
        else:
            filters.append(f"{entity}.qtr IN ({', '.join(_quote(q) for q in quarters)})")
    if "areas" in request:
        return _by_area(request, layer, measure, rules, entity, filters, last_quarter)
    area = request["area"]
    lvl = request.get("level") or _checked_level(
        request, layer, _geography(layer, area), last_quarter
    )
    where = " AND ".join(
        [f"{entity}.area_fips = {_quote(area)}", *filters, f"{entity}.agglvl_code = {_quote(lvl)}"]
    )
    # aggregation none: already an aggregate (a formula), or read at its grain (one row)
    value = measure.expression if measure.aggregation == "none" else f"SUM({measure.expression})"
    # the value reads the rows no rule matches; each counter reads every row of the cell
    kept = [f"{_case(rules, '0', '1')} = 1"] if rules else []
    sql = f"SELECT (SELECT {value} FROM {entity} WHERE {' AND '.join([where, *kept])}) AS value"
    for at, (_, companion) in enumerate(rules):
        count = f"SELECT SUM({_counter(rules, at)}) FROM {entity} WHERE {where}"
        sql += f", ({count}) AS {companion}"
    return sql


def _by_area(
    request: dict[str, Any],
    layer: Any,
    measure: Any,
    rules: list[tuple[str, str]],
    entity: str,
    filters: list[str],
    last_quarter: str | None,
) -> str:
    areas = request["areas"]
    if areas.get("kind") != "county" or measure.aggregation != "sum":
        raise Refusal(
            "the consumer answers one area code or the counties of one state, for summed "
            f"measures; it has no breakdown of kind {areas.get('kind')!r} (F-0009)"
        )
    kind = _get(layer.concepts, "area_kind_county")
    distinct = _get(layer.concepts, "distinct_areas")
    fields = ", ".join(distinct.distinct)
    lvl = request.get("level") or _checked_level(request, layer, "county", last_quarter)
    where = " AND ".join(
        [
            kind.predicate.replace("qtrly.", f"{entity}."),
            f"substr({entity}.area_fips, 1, 2) = {_quote(areas['state'])}",
            *filters,
            f"{entity}.agglvl_code = {_quote(lvl)}",
        ]
    )
    # a row that a rule of no value matches stays in its group, gives no value and is counted
    value = f"SUM({measure.expression})"
    if rules:
        value = f"SUM({_case(rules, 'NULL', measure.expression)})"
    columns = ["area_titles.area_fips", "area_titles.area_title", f"{value} AS value"]
    columns += [f"SUM({_counter(rules, at)}) AS {rules[at][1]}" for at in range(len(rules))]
    return (
        f"SELECT {', '.join(columns)} FROM {entity} "
        f"JOIN (SELECT DISTINCT {fields} FROM area_titles) AS area_titles "
        f"ON {entity}.area_fips = area_titles.area_fips "
        f"WHERE {where} GROUP BY area_titles.area_fips, area_titles.area_title"
    )
