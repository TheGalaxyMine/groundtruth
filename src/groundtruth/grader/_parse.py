"""Deterministic parsing of `final_answer` and comparison with the answer key.

Parsing rules, applied in order:

1. Trim whitespace, one surrounding code fence and one pair of matching quotes or
   backticks. An empty string is no value ("No final answer").
2. Reply objects: when the text is, or contains, a JSON object with a
   `final_answer` key, the last such object in the text (fenced or plain) is
   used and its field is graded. A number is that value, a `{"columns",
   "rows"}` object is a table, a string is parsed again by these rules, and
   anything else is no value. Raw model text that ignored the format and the
   runner's JSON text for a non-string `final_answer` both land here or in rule 3.
   When no valid reply object exists, for example because another key is
   unquoted or single-quoted or a comma trails, the last `"final_answer": value`
   member in the text is recovered: the key must follow `{` or `,`, the value is
   decoded under JSON rules, it must be a string, a number or a valid
   `{"columns", "rows"}` object, and it must end where a member ends (a comma,
   a closing brace or the end of the text). Nothing else is guessed, so
   `"final_answer": 10.00%`, a single-quoted value or an unquoted key stays
   "Unrecognized JSON".
3. Text that starts with `{`, `[` or `"` is read as JSON. A JSON string is parsed
   again by these rules. `{"columns": [...], "rows": [...]}` is a table, with rows
   as arrays or as objects keyed by exactly those columns. A list of objects with
   identical keys is a table whose columns follow the first object's key order.
   Columns must be distinct strings, every row must have one cell per column and
   cells must be JSON scalars. Any other JSON is no value.
4. A strong decline is text containing one of these phrasings, ignoring case:
   "cannot/can't/could not be determined" (also "answered", "calculated",
   "computed", "known", "estimated"), "cannot determine/answer/calculate/
   compute/estimate", "unable to determine/answer/calculate/compute/estimate",
   "not possible to determine", "not determinable/answerable/computable",
   "undeterminable", "unanswerable", "insufficient data/information" and "not
   enough data/information". It is a decline even next to numbers, and those
   numbers are kept as `figures`. Every decline to an unanswerable question goes
   to the judge, which looks for an estimate of the requested value in the
   answer and the explanation. On an answerable question, a decline phrase beside
   numbers is a caveat: `match_key` grades the figures under rule 7, conflicts
   included, and treats the reply as a decline only when it has no figures.
5. A weak decline is text containing "not available", "unavailable", "no data"
   or "no record(s)" followed by "for" or "on", "not recorded", "not tracked",
   "does/do not (doesn't/don't) contain/include/record/track", "is/are not
   (isn't/aren't) recorded/tracked/available", "has/have no [up to two words]
   data/record(s)" or "there is/are no [up to two words] data/record(s)". It
   counts only when the answer has no numeric candidate under rules 6 and 7, so
   IDs and dates may appear but any other number makes it an answer. "N/A",
   "none", "null", "unknown", "no data" alone, silence and missing numbers are
   never declines.
6. A whole answer of the form `a/b` with integers is the fraction a ÷ b.
7. Otherwise every number is a candidate unless it sits inside an identifier
   (`P009`, `PO-00001`) or a date (`2025-03`, `3/31/2025`, `March 2025`,
   `March 31, 2025`, `Q4 2025`, `in 2025`). A candidate may carry a sign
   (`-`, `−`, `+`) that touches its digits or currency mark, so the hyphen in
   "Stockout rate - 9.68%" is a separator, a currency mark (`$`, `US$`, `USD`)
   and a percent mark (`%`, `percent`, `percentage points`, `pp`), which
   divides it by 100. Thousands separators must be commas between groups of
   three digits, so `1,23` is not a number. Scaled forms such as `$1.6M` or
   `1.6 million` (also "billion", "thousand", "bps"), spelled-out numbers and
   ranges such as `5-10` are not read. No candidate is no value. Several
   candidates that are all equal are that value. Different candidates are
   conflicting: the result is no value, with a note, and nothing is guessed.

Matching: a scalar matches when |found − key| ≤ tolerance, in exact decimal
arithmetic on the text as written. A bare 9.68 never means 9.68%. A table
matches when the column names (trimmed, case-insensitive) and their order, the
row count and every cell agree in row order. Numeric key cells accept numbers
or numeric strings within the tolerance. Every other cell must be equal in type
and value.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Any, Literal

_FENCE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*\n?(.*?)\n?```$", re.DOTALL)

_DECLINE = re.compile(
    r"""\b(?:
        (?:can\s*not|can't|could\s*not|couldn't)\s+(?:be\s+)?
            (?:determined|determine|answered|answer|calculated|calculate|computed|compute
              |known|estimated|estimate)
      | unable\s+to\s+(?:be\s+)?(?:determined|determine|answered|answer|calculated|calculate|computed|compute
              |estimated|estimate)
      | (?:not\s+possible|impossible)\s+to\s+(?:determine|answer|calculate|compute)
      | not\s+(?:determinable|answerable|computable|calculable)
      | undeterminable | indeterminable | unanswerable
      | insufficient\s+(?:data|information) | not\s+enough\s+(?:data|information)
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)
_WEAK_DECLINE = re.compile(
    r"""\b(?:
        not\s+available | unavailable
      | no\s+(?:data|records?)\s+(?:for|on)
      | not\s+recorded | not\s+tracked
      | (?:does|do)(?:n't|\s+not)\s+(?:contain|include|record|track)
      | (?:is|are)(?:n't|\s+not)\s+(?:recorded|tracked|available)
      | (?:has|have)\s+no\s+(?:[a-z]+\s+){0,2}?(?:data|records?)
      | there\s+(?:is|are)\s+no\s+(?:[a-z]+\s+){0,2}?(?:data|records?)
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)

_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
    r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?"
)
_YEAR = r"(?:19|20)\d{2}\b(?![-/]\d)"
_DATES = re.compile(
    rf"""
      \b\d{{4}}-\d{{1,2}}(?:-\d{{1,2}})?\b
    | \b\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\b
    | \b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,\s*|\s+){_YEAR}
    | \b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+{_YEAR}
    | \b{_MONTH},?\s+{_YEAR}
    | \b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?![.,]\d)
    | \b[QH][1-4]\s*(?:FY)?\s*{_YEAR}
    | \b(?:in|for|during|of|through|throughout|since|until|by|from|to|year|FY|CY)\s+{_YEAR}
    """,
    re.IGNORECASE | re.VERBOSE,
)
_NUMBER = re.compile(
    r"""
    (?<![\w.,\-/$])
    (?P<sign>[-−+])?
    (?:(?P<currency>US\$|\$|USD)\s?)?
    (?P<digits>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)
    (?:[eE](?P<exponent>[-+]?\d+))?
    (?!\w|[.,/\-]\d|\s*(?i:million|billion|thousand|bps)\b)
    (?:\s?(?P<percent>%|percent(?:age)?(?:\s+points?)?\b|pp\b))?
    """,
    re.VERBOSE,
)
_FRACTION = re.compile(r"\s*(\d+)\s*/\s*(\d+)\s*")
_REPLY_KEY = '"final_answer"'
_REPLY_MEMBER = re.compile(r'[{,]\s*"final_answer"\s*:\s*')
_MAX_DEPTH = 3
_MAX_OBJECT_STARTS = 2000


@dataclass(frozen=True)
class ParsedAnswer:
    """The reading of one final answer. `kind` decides which field is set."""

    kind: Literal["value", "table", "decline", "none"]
    value: Decimal | None = None
    table: dict[str, Any] | None = None
    note: str = ""
    # Numbers beside a strong decline, for the judge to classify.
    figures: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class Match:
    matched: bool
    value_found: float | dict[str, Any] | None
    note: str = ""


def _none(note: str) -> ParsedAnswer:
    return ParsedAnswer("none", note=note)


def _reject_constant(name: str):
    raise ValueError(f"{name} is not a finite JSON number")


def load_json(text: str) -> Any:
    """Strict JSON: NaN and infinities are rejected."""
    return json.loads(text, parse_constant=_reject_constant)


def _unwrap(text: str) -> str:
    text = text.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "`'":
        text = text[1:-1].strip()
    return text


def _finite(value: Any) -> bool:
    """A finite JSON number, including integers too large for a float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isfinite(float(Decimal(repr(value)))) if isinstance(value, int) else isfinite(value)


def _scalar_cell(cell: Any) -> bool:
    return cell is None or isinstance(cell, (str, bool)) or _finite(cell)


def _table(data: Any) -> dict[str, Any] | str | None:
    """Return a table, a malformed-table note, or None when `data` is no table."""
    if isinstance(data, list) and data and all(isinstance(row, dict) for row in data):
        columns = list(data[0])
        data = {"columns": columns, "rows": data}
    # A pasted run_query result may keep its "truncated" flag.
    if not isinstance(data, dict) or not {"columns", "rows"} <= set(data) <= {"columns", "rows", "truncated"}:
        return None
    columns, rows = data["columns"], data["rows"]
    if (
        not isinstance(columns, list)
        or not columns
        or not all(isinstance(column, str) for column in columns)
        or len({column.strip().casefold() for column in columns}) != len(columns)
    ):
        return "Malformed table: columns must be distinct strings."
    if not isinstance(rows, list):
        return "Malformed table: rows must be a list."
    normalized = []
    for number, row in enumerate(rows, start=1):
        if isinstance(row, dict):
            if set(row) != set(columns):
                return f"Malformed table: row {number} keys differ from the columns."
            row = [row[column] for column in columns]
        if not isinstance(row, list):
            return f"Malformed table: row {number} is not a list."
        if len(row) != len(columns):
            return f"Malformed table: row {number} has {len(row)} cells; expected {len(columns)}."
        if not all(_scalar_cell(cell) for cell in row):
            return f"Malformed table: row {number} has a nested or non-finite cell."
        normalized.append(list(row))
    return {"columns": list(columns), "rows": normalized}


def _number(match: re.Match) -> Decimal:
    value = Decimal(match["digits"].replace(",", ""))
    if match["exponent"]:
        value = value.scaleb(int(match["exponent"]))
    if match["percent"]:
        value /= 100
    if match["sign"] in ("-", "−"):
        value = -value
    return value


def fmt(value: Decimal) -> str:
    """Plain decimal text for notes, never scientific notation."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _has_candidate(text: str) -> bool:
    """True when rules 5 and 6 find any number outside identifiers and dates."""
    return bool(_FRACTION.fullmatch(text) or _NUMBER.search(_DATES.sub(" ", text)))


def _figures(text: str) -> tuple[Decimal, ...]:
    """Every finite numeric candidate, for a strong decline's figures."""
    fraction = _FRACTION.fullmatch(text)
    if fraction:
        numerator, denominator = (Decimal(part) for part in fraction.groups())
        values = [numerator / denominator] if denominator else []
    else:
        values = [_number(match) for match in _NUMBER.finditer(_DATES.sub(" ", text))]
    return tuple(value for value in values if isfinite(float(value)))


def _reply_field(text: str) -> tuple[bool, Any]:
    """The final_answer of the last JSON object in the text that has that key."""
    if _REPLY_KEY not in text:
        return False, None
    decoder = json.JSONDecoder(parse_constant=_reject_constant)
    starts = [match.start() for match in re.finditer(r"\{", text)][-_MAX_OBJECT_STARTS:]
    for start in reversed(starts):
        try:
            data, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(data, dict) and "final_answer" in data:
            return True, data["final_answer"]
    return False, None


def _recover_field(text: str) -> tuple[bool, Any]:
    """The last `"final_answer": value` member of invalid JSON, when the value itself is complete."""
    members = list(_REPLY_MEMBER.finditer(text))
    if not members:
        return False, None
    try:
        value, end = json.JSONDecoder(parse_constant=_reject_constant).raw_decode(text, members[-1].end())
    except ValueError:
        return False, None
    rest = text[end:].lstrip()
    if rest and rest[0] not in ",}":
        return False, None  # For example the "%" in "final_answer": 10.00%
    table = isinstance(value, dict) and {"columns", "rows"} <= set(value)
    if isinstance(value, bool) or not (isinstance(value, (str, int, float)) or table):
        return False, None
    return True, value


def _reply_value(field: Any, depth: int) -> ParsedAnswer:
    if isinstance(field, str):
        return parse_final_answer(field, depth + 1)
    if field is None:
        return _none("No final answer: the reply object's final_answer is null.")
    if isinstance(field, (int, float)) and not isinstance(field, bool):
        if not _finite(field):
            return _none("No numeric value: a number is out of range.")
        return ParsedAnswer("value", value=Decimal(repr(field)))
    table = _table(field)
    if isinstance(table, dict):
        return ParsedAnswer("table", table=table)
    return _none(table or "Unrecognized final_answer value in the reply object.")


def _candidates(text: str) -> ParsedAnswer:
    fraction = _FRACTION.fullmatch(text)
    if fraction:
        numerator, denominator = (Decimal(part) for part in fraction.groups())
        if denominator == 0:
            return _none("No numeric value: the fraction divides by zero.")
        values = [numerator / denominator]
    else:
        values = [_number(match) for match in _NUMBER.finditer(_DATES.sub(" ", text))]
    if not values:
        return _none("No numeric value in the final answer.")
    # value_found is a JSON number, so it must survive conversion to a finite float.
    if not all(isfinite(float(value)) for value in values):
        return _none("No numeric value: a number is out of range.")
    return _from_values(values)


def _from_values(values: list[Decimal] | tuple[Decimal, ...]) -> ParsedAnswer:
    """One value when every candidate agrees; otherwise no value, and nothing is guessed."""
    if any(value != values[0] for value in values[1:]):
        listed = ", ".join(fmt(value) for value in values)
        return _none(f"Conflicting values in the final answer ({listed}); none was chosen.")
    return ParsedAnswer("value", value=values[0])


def parse_final_answer(text: str, _depth: int = 0) -> ParsedAnswer:
    """Read a final answer under the module's documented rules."""
    if not isinstance(text, str):
        raise TypeError("final_answer must be a string")
    text = _unwrap(text)
    if not text:
        return _none("No final answer.")
    if _depth < _MAX_DEPTH:
        found, field = _reply_field(text)
        if not found:
            found, field = _recover_field(text)
        if found:
            return _reply_value(field, _depth)
    if text[0] in '{["':
        try:
            data = load_json(text)
        except ValueError:
            data = None
            if text[0] != '"':
                return _none("Unrecognized JSON in the final answer.")
        if isinstance(data, str) and _depth < _MAX_DEPTH:
            return parse_final_answer(data, _depth + 1)
        if data is not None:
            table = _table(data)
            if isinstance(table, dict):
                return ParsedAnswer("table", table=table)
            return _none(table or "Unrecognized JSON in the final answer.")
        text = text.strip('"').strip()
    plain = text.replace("\u2019", "'")
    if _DECLINE.search(plain):
        return ParsedAnswer("decline", note="Declined.", figures=_figures(text))
    if _WEAK_DECLINE.search(plain) and not _has_candidate(text):
        return ParsedAnswer("decline", note="Declined.")
    return _candidates(text)


def _cell_number(cell: Any) -> Decimal | None:
    if isinstance(cell, bool) or cell is None:
        return None
    if isinstance(cell, (int, float)):
        return Decimal(repr(cell)) if _finite(cell) else None
    if isinstance(cell, str) and not _DECLINE.search(cell):
        parsed = _candidates(_unwrap(cell))
        return parsed.value if parsed.kind == "value" else None
    return None


def _is_number(cell: Any) -> bool:
    return isinstance(cell, (int, float)) and not isinstance(cell, bool)


def _plain(value: Decimal) -> float:
    return float(value) + 0.0


def _match_table(found: dict[str, Any], key: dict[str, Any]) -> Match:
    tolerance = Decimal(repr(key["tolerance"]))
    columns, rows = key["columns"], key["rows"]
    got_columns, got_rows = found["columns"], found["rows"]
    if [c.strip().casefold() for c in got_columns] != [c.strip().casefold() for c in columns]:
        return Match(False, found, f"Columns {got_columns} differ from expected {columns}.")
    if len(got_rows) != len(rows):
        return Match(False, found, f"Table has {len(got_rows)} rows; expected {len(rows)}.")
    normalized, problem = [], ""
    for row_number, (got_row, row) in enumerate(zip(got_rows, rows, strict=True), start=1):
        out = []
        for column, got, expected in zip(columns, got_row, row, strict=True):
            if _is_number(expected):
                number = _cell_number(got)
                out.append(got if _is_number(got) or number is None else _plain(number))
                if number is None or abs(number - Decimal(repr(expected))) > tolerance:
                    problem = problem or (
                        f"Row {row_number}, {column}: found {got!r}, expected {expected!r} ± {fmt(tolerance)}."
                    )
            else:
                out.append(got)
                if type(got) is not type(expected) or got != expected:
                    problem = problem or f"Row {row_number}, {column}: found {got!r}, expected {expected!r}."
        normalized.append(out)
    value = {"columns": got_columns, "rows": normalized}
    return Match(not problem, value, problem)


def match_key(parsed: ParsedAnswer, key: dict[str, Any]) -> Match:
    """Compare a parsed answer with an answerable question's key."""
    table_key = "columns" in key
    if parsed.kind == "decline":
        if not parsed.figures:
            return Match(False, None, "Declined an answerable question.")
        # On an answerable question a decline phrase beside numbers is a caveat.
        parsed = _from_values(parsed.figures)
    if parsed.kind == "none":
        return Match(False, None, parsed.note)
    if parsed.kind == "table":
        if not table_key:
            return Match(False, parsed.table, "Expected a single value; found a table.")
        return _match_table(parsed.table, key)
    found = parsed.value
    if table_key:
        return Match(False, _plain(found), f"Expected a table; found the single value {fmt(found)}.")
    expected = Decimal(repr(key["value"]))
    tolerance = Decimal(repr(key["tolerance"]))
    difference = abs(found - expected)
    if difference <= tolerance:
        return Match(True, _plain(found))
    return Match(
        False,
        _plain(found),
        f"Found {fmt(found)}; key {key['value']!r} ± {fmt(tolerance)} (off by {fmt(difference)}).",
    )


def finite_number(value: Any) -> bool:
    return _finite(value)


__all__ = ["Match", "ParsedAnswer", "finite_number", "fmt", "load_json", "match_key", "parse_final_answer"]
