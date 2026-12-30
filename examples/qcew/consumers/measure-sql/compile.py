"""Reference consumer for the QCEW layer employment-wages: a structured request
becomes SQL in the neutral dialect, or a refusal with its reason. No model, no network.

Request keys: ``measure`` (a layer measure id), ``area`` (one code) or ``areas`` (``{kind:
county, state: "10"}``: one row per county of a state), ``industry``, ``ownership``, ``year``,
``qtr`` (quarterly measures) and optional ``level`` (agglvl_code; derived when absent).

A request the published rows cannot answer is refused: ``compile`` raises ``Refusal`` and the
message is the reason. Refused are a cell BLS publishes at no aggregation level, a quarter
after the last one in which the level holds records (``records_through`` in the level matrix),
a C area the layer does not list as an MSA or a MicroSA, and a breakdown other than the
counties of a state. A cell that has no record for another reason still comes back as no
value and no withheld cell: the consumer sees the request, not the rows. For
the establishment count the companion says so: it counts the rows that are no record
(F-0002), where the companion of the other quarterly measures counts withheld cells.

What it takes from the layer: every measure expression and its companion, the predicate
concepts among the default filters of the measure's entity, the predicate concept a measure
applies on top of them, the level matrix with its
``records_through``, the kind of every C area, the area-kind predicates and the distinct rule
for area titles. What it keeps itself: the shapes of the area and industry codes, the two
ownership codes that are overlapping totals, and the join condition behind ``qtrly.to-area``.
"""

from typing import Any

import sqlglot
from sqlglot import exp

# own_code 8 and 9 are totals over other ownership codes (the ownership title file); the level
# matrix has a row for each level they are published at
OWNERSHIP_TOTALS = {"8": "total_government", "9": "total_ui_covered"}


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


def _checked_level(request: dict[str, Any], layer: Any, geography: str, annual: bool) -> str:
    """The level of the request, or a refusal when the level holds no records in its period."""
    row = _matrix_row(layer, geography, request["industry"], request["ownership"])
    through = row["records_through"]
    if through != "open":
        # an annual row needs every quarter of its year
        asked = f"{request['year']}q{4 if annual else request['qtr']}"
        if asked > through:
            period = request["year"] if annual else asked
            cell = f"{row['geography']}, {row['industry_level']}, {row['ownership']}"
            raise Refusal(
                f"level {row['agglvl_code']} ({cell}) holds records through {through} and the "
                f"request is for {period}: level_matrix in the layer, F-0012"
            )
    return row["agglvl_code"]


def _condition(predicate: str) -> str:
    """The predicate as one condition among others, in its own words: a function stays the one
    the engine knows. An OR at its top would free a row from the conditions beside it, and a
    comment or a semicolon at its end would cut them off."""
    try:
        parsed = sqlglot.parse(predicate)
    except sqlglot.errors.SqlglotError:
        return predicate  # two fields compared, one with a name SQL does not read
    statements = [s for s in parsed if s and not isinstance(s, exp.Semicolon)]
    if len(statements) != 1 or isinstance(statements[0], exp.Alias):
        raise ValueError(f"the predicate {predicate!r} is not one condition")
    text = predicate
    for token in reversed(sqlglot.tokenize(predicate)):
        if token.token_type != sqlglot.TokenType.SEMICOLON:
            break
        text = predicate[: token.start].rstrip()
    alone = isinstance(statements[0], exp.Connector) and not isinstance(statements[0], exp.And)
    # the line break ends a comment
    return f"({text}\n)" if alone or "--" in text else text


def _predicates(layer: Any, measure: Any) -> list[str]:
    """What leaves withheld cells out: the predicate concepts among the default filters of the
    measure's entity, and the concept the measure applies on top of them, when it names one."""
    entity = measure.grain.entity
    filters = next(e for e in layer.entities if e.entity == entity).default_filters or []
    ids = [f for f in filters if _get(layer.concepts, f).predicate is not None]
    if measure.applies is not None and measure.applies not in ids:
        ids.append(measure.applies)
    return [_condition(_get(layer.concepts, i).predicate) for i in ids]


def compile(request: dict[str, Any], layer: Any) -> str:
    measure = _get(layer.measures, request["measure"])
    entity = measure.grain.entity
    companion = _get(layer.measures, measure.companion) if measure.companion else None
    excluded = _predicates(layer, measure) if measure.suppressed == "exclude" else []
    filters = [
        f"{entity}.industry_code = {_quote(request['industry'])}",
        f"{entity}.own_code = {_quote(request['ownership'])}",
        f"{entity}.year = {_quote(request['year'])}",
    ]
    if entity == "qtrly":
        filters.append(f"{entity}.qtr = {_quote(request['qtr'])}")
    if "areas" in request:
        return _by_area(request, layer, measure, excluded, companion, entity, filters)
    area = request["area"]
    lvl = request.get("level") or _checked_level(
        request, layer, _geography(layer, area), entity == "annual"
    )
    where = " AND ".join(
        [f"{entity}.area_fips = {_quote(area)}", *filters, f"{entity}.agglvl_code = {_quote(lvl)}"]
    )
    # aggregation none: already an aggregate (a formula), or read at its grain (one row)
    value = measure.expression if measure.aggregation == "none" else f"SUM({measure.expression})"
    sql = f"SELECT (SELECT {value} FROM {entity} WHERE {' AND '.join([where, *excluded])}) AS value"
    if companion is not None:
        count = f"SELECT SUM({companion.expression}) FROM {entity} WHERE {where}"
        sql += f", ({count}) AS {companion.id}"
    return sql


def _by_area(
    request: dict[str, Any],
    layer: Any,
    measure: Any,
    excluded: list[str],
    companion: Any,
    entity: str,
    filters: list[str],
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
    lvl = request.get("level") or _checked_level(request, layer, "county", entity == "annual")
    where = " AND ".join(
        [
            _condition(kind.predicate.replace("qtrly.", f"{entity}.")),
            f"substr({entity}.area_fips, 1, 2) = {_quote(areas['state'])}",
            *filters,
            f"{entity}.agglvl_code = {_quote(lvl)}",
        ]
    )
    # suppressed: include reads every row by the measure's expression; exclude leaves the
    # withheld cells out
    value = f"SUM({measure.expression})"
    if excluded:
        value = f"SUM(CASE WHEN {' AND '.join(excluded)} THEN {measure.expression} END)"
    columns = ["area_titles.area_fips", "area_titles.area_title", f"{value} AS value"]
    if companion is not None:
        columns.append(f"SUM({companion.expression}) AS {companion.id}")
    return (
        f"SELECT {', '.join(columns)} FROM {entity} "
        f"JOIN (SELECT DISTINCT {fields} FROM area_titles) AS area_titles "
        f"ON {entity}.area_fips = area_titles.area_fips "
        f"WHERE {where} GROUP BY area_titles.area_fips, area_titles.area_title"
    )
