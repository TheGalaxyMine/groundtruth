"""Deterministic parsing and matching rules for final answers."""

import json
from decimal import Decimal

import pytest

from groundtruth.grader import match_key, parse_final_answer

SCALAR = {"value": 0.0967741935483871, "tolerance": 0.0001}


def value(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "value", (text, parsed)
    return parsed.value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.0968", "0.0968"),
        ("9.68%", "0.0968"),
        ("9.68 %", "0.0968"),
        ("9.68 percent", "0.0968"),
        ("5.67 percentage points", "0.0567"),
        ("3/31", str(Decimal(3) / Decimal(31))),
        ("3 / 31", str(Decimal(3) / Decimal(31))),
        ("9.68e-2", "0.0968"),
        ("$24.68", "24.68"),
        ("$ 24.68", "24.68"),
        ("USD 24.68", "24.68"),
        ("US$24.68", "24.68"),
        ("24.68 dollars per unit", "24.68"),
        ("$1,646,171.00", "1646171.00"),
        ("1,234,567.5", "1234567.5"),
        ("10.34 days", "10.34"),
        ("13.52 turns", "13.52"),
        ("-0.0567", "-0.0567"),
        ("−0.0567", "-0.0567"),
        ("-$12.50", "-12.50"),
        ("+0.25", "0.25"),
        (".5", "0.5"),
        ("~9.68%", "0.0968"),
        ("approximately 9.68%", "0.0968"),
        ('"9.68%"', "0.0968"),
        ("`0.0968`", "0.0968"),
        ("0.0968.", "0.0968"),
        ("2025", "2025"),
        ("2,025 units", "2025"),
    ],
)
def test_scalar_forms(text, expected):
    assert value(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["0", "0%", "$0.00", "0.0 days", "-0"])
def test_true_zero_is_a_value_not_a_decline(text):
    assert value(text) == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9.68% in March 2025", "0.0968"),
        ("In 2025 the line-level rate was 90.77%.", "0.9077"),
        ("2025-03: 9.68%", "0.0968"),
        ("P009 at W01 in 2025-03 was 9.68%", "0.0968"),
        ("PO-00001 cost $24.68 per unit", "24.68"),
        ("For Q4 2025, $232.35", "232.35"),
        ("9.68% (0.0968)", "0.0968"),
        ("On March 31, 2025 the rate was 9.68%", "0.0968"),
    ],
)
def test_free_text_ignores_dates_and_identifiers(text, expected):
    assert value(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text",
    [
        "9.68% (3 of 31 days)",
        "between 9% and 10%",
        "Dallas 0.12 and Houston 0.15",
        "9.68% or 0.0954",
    ],
)
def test_conflicting_candidates_return_null_with_a_note(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert parsed.value is None
    assert "Conflicting" in parsed.note


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("", "No final answer"),
        ("   ", "No final answer"),
        ("null", "No numeric value"),
        ("None", "No numeric value"),
        ("N/A", "No numeric value"),
        ("unknown", "No numeric value"),
        ("about nine percent", "No numeric value"),
        ("1,23", "No numeric value"),
        ("$1.6M", "No numeric value"),
        ("5-10", "No numeric value"),
    ],
)
def test_missing_null_and_malformed_values_are_not_declines(text, note):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert parsed.value is None
    assert note in parsed.note


@pytest.mark.parametrize(
    "text",
    [
        "Cannot be determined",
        "cannot be determined.",
        "Can't be determined from the available data",
        "It can’t be determined",
        "Could not be determined",
        "Unable to determine",
        "The data cannot determine this",
        "Not possible to determine",
        "Cannot be answered with this data",
        "Cannot be calculated",
        "Cannot be computed",
        "Not determinable",
        "Unanswerable",
        "Insufficient data",
        "Cannot be determined. Gross Web revenue for November 2025 was $12,345.67.",
    ],
)
def test_accepted_decline_phrasings(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "decline"
    assert parsed.value is None


@pytest.mark.parametrize(
    "text",
    ["It can be determined: 9.68%", "Determined to be 9.68%", "No refunds, so $12,345.67"],
)
def test_affirmative_wording_is_not_a_decline(text):
    assert parse_final_answer(text).kind == "value"


@pytest.mark.parametrize(
    "text",
    [
        "Data unavailable: no refund records exist",
        "Not available",
        "Unavailable.",
        "No data for outbound carriers",
        "No records on refunds",
        "No record for invoice payments",
        "Carrier names are not recorded",
        "Hourly stock is not tracked",
        "Refunds isn't recorded in these tables",
        "Payment dates aren’t recorded",
        "The data is not available",
        "The tables do not include payment dates",
        "The dataset does not contain refunds",
        "The data doesn't record abandoned carts",
        "The warehouse system does not track hours",
        # IDs and dates are not numeric candidates.
        "Refund data is not available for November 2025",
        "Receipts after 2025-12-31 are not recorded",
        "PO-00001 payment date is not recorded",
        "Not tracked for P009 at W01 in Q4 2025",
    ],
)
def test_weaker_decline_phrasings_without_a_number(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "decline", (text, parsed)
    assert parsed.value is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Net revenue $12,345.67; refunds are not recorded", "12345.67"),
        ("Not available, about 40 units", "40"),
        ("Refunds not tracked, so 0", "0"),
        ("Unavailable stock: 12 units", "12"),
        ("Data is available: 9.68%", "0.0968"),
        ("No data issues; 9.68%", "0.0968"),
    ],
)
def test_weaker_phrasing_next_to_a_number_is_not_a_decline(text, expected):
    assert value(text) == Decimal(expected)


def test_weaker_phrasing_with_conflicting_numbers_is_not_a_decline():
    parsed = parse_final_answer("Not recorded; between 3 and 5")
    assert parsed.kind == "none"
    assert "Conflicting" in parsed.note


@pytest.mark.parametrize("text", ["No data", "No records", "Not applicable", "Available"])
def test_phrasings_outside_the_list_are_not_declines(text):
    assert parse_final_answer(text).kind == "none"


def test_strong_phrasing_next_to_a_number_is_still_a_decline():
    parsed = parse_final_answer("Cannot be determined; gross revenue was $12,345.67 and 3 orders")
    assert parsed.kind == "decline"


def test_weaker_decline_inside_a_json_string():
    assert parse_final_answer('"Not available"').kind == "decline"


@pytest.mark.parametrize("text", ["1e999", "9" * 400, "1" + "0" * 400 + "/3"])
def test_numbers_beyond_float_range_are_not_values(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert "out of range" in parsed.note


def test_out_of_range_answer_does_not_break_grading_output():
    # value_found must stay JSON-serializable without NaN or infinity.
    result = match_key(parse_final_answer("1e999"), SCALAR)
    assert not result.matched and result.value_found is None


def test_scalar_tolerance_boundary():
    key = {"value": 0.5, "tolerance": 0.0001}
    assert match_key(parse_final_answer("0.5001"), key).matched
    assert match_key(parse_final_answer("50.01%"), key).matched
    assert match_key(parse_final_answer("0.4999"), key).matched
    assert not match_key(parse_final_answer("0.500101"), key).matched
    assert not match_key(parse_final_answer("49.9899%"), key).matched


def test_rounded_display_matches_unrounded_key():
    result = match_key(parse_final_answer("9.68%"), SCALAR)
    assert result.matched
    assert result.value_found == pytest.approx(0.0968)
    assert isinstance(result.value_found, float)


def test_mismatch_note_names_both_values():
    result = match_key(parse_final_answer("9.54%"), SCALAR)
    assert not result.matched
    assert result.value_found == pytest.approx(0.0954)
    assert "0.0954" in result.note and "0.0967741935483871" in result.note


def test_zero_tolerance_and_true_zero_key():
    key = {"value": 0, "tolerance": 0}
    assert match_key(parse_final_answer("0"), key).matched
    assert not match_key(parse_final_answer("1"), key).matched
    assert not match_key(parse_final_answer(""), key).matched


def test_percent_is_never_read_as_a_bare_number():
    # 9.68 without a percent sign is not 9.68%. The grader does not guess units.
    assert not match_key(parse_final_answer("9.68"), SCALAR).matched


def test_decline_and_none_never_match_a_number():
    for text in ("Cannot be determined", "", "N/A"):
        result = match_key(parse_final_answer(text), SCALAR)
        assert not result.matched
        assert result.value_found is None


TABLE_KEY = {
    "columns": ["warehouse_id", "month", "fill_rate"],
    "rows": [["W01", "2025-12", 0.9312], ["W02", "2025-12", 0.9104]],
    "tolerance": 0.0001,
}


def table(rows, columns=("warehouse_id", "month", "fill_rate")):
    return json.dumps({"columns": list(columns), "rows": rows})


def test_table_match_with_numeric_tolerance():
    parsed = parse_final_answer(table([["W01", "2025-12", 0.93124], ["W02", "2025-12", 0.91035]]))
    assert parsed.kind == "table"
    result = match_key(parsed, TABLE_KEY)
    assert result.matched, result.note
    assert result.value_found == {
        "columns": ["warehouse_id", "month", "fill_rate"],
        "rows": [["W01", "2025-12", 0.93124], ["W02", "2025-12", 0.91035]],
    }


def test_table_numeric_strings_and_percentages_are_normalized():
    parsed = parse_final_answer(table([["W01", "2025-12", "93.12%"], ["W02", "2025-12", "0.9104"]]))
    result = match_key(parsed, TABLE_KEY)
    assert result.matched, result.note
    assert result.value_found["rows"][0][2] == pytest.approx(0.9312)


def test_table_in_code_fence_and_rows_as_objects():
    text = "```json\n" + json.dumps(
        {
            "columns": ["warehouse_id", "month", "fill_rate"],
            "rows": [
                {"warehouse_id": "W01", "month": "2025-12", "fill_rate": 0.9312},
                {"warehouse_id": "W02", "month": "2025-12", "fill_rate": 0.9104},
            ],
        }
    ) + "\n```"
    assert match_key(parse_final_answer(text), TABLE_KEY).matched


def test_table_as_list_of_objects():
    text = json.dumps(
        [
            {"warehouse_id": "W01", "month": "2025-12", "fill_rate": 0.9312},
            {"warehouse_id": "W02", "month": "2025-12", "fill_rate": 0.9104},
        ]
    )
    assert match_key(parse_final_answer(text), TABLE_KEY).matched


@pytest.mark.parametrize(
    ("text", "note"),
    [
        (table([["W01", "2025-12", 0.9312]]), "1 rows; expected 2"),
        (table([["W02", "2025-12", 0.9104], ["W01", "2025-12", 0.9312]]), "Row 1"),
        (
            table([["W01", 0.9312, "2025-12"], ["W02", 0.9104, "2025-12"]], ("warehouse_id", "fill_rate", "month")),
            "Columns",
        ),
        (table([["W01", "2025-12", 0.9312], ["W02", "2025-12", 0.9112]]), "Row 2, fill_rate"),
        (table([["W01", "2025-12", 0.9312], ["W2", "2025-12", 0.9104]]), "Row 2, warehouse_id"),
        (
            table(
                [["W01", "2025-12", 0.9312, 1], ["W02", "2025-12", 0.9104, 2]],
                ("warehouse_id", "month", "fill_rate", "extra"),
            ),
            "Columns",
        ),
        (table([["W01", "2025-12"], ["W02", "2025-12", 0.9104]]), "row 1 has 2 cells"),
        (table([["W01", "2025-12", "n/a"], ["W02", "2025-12", 0.9104]]), "Row 1, fill_rate"),
        (table([["W01", "2025-12", True], ["W02", "2025-12", 0.9104]]), "Row 1, fill_rate"),
    ],
)
def test_table_mismatches(text, note):
    result = match_key(parse_final_answer(text), TABLE_KEY)
    assert not result.matched
    assert note in result.note


def test_column_names_ignore_case_and_whitespace_only():
    text = table([["W01", "2025-12", 0.9312], ["W02", "2025-12", 0.9104]], (" Warehouse_ID", "MONTH", "fill_rate"))
    assert match_key(parse_final_answer(text), TABLE_KEY).matched


def test_scalar_answer_to_table_key_and_table_answer_to_scalar_key():
    scalar = match_key(parse_final_answer("0.93"), TABLE_KEY)
    assert not scalar.matched and "table" in scalar.note
    assert scalar.value_found == pytest.approx(0.93)
    tabular = match_key(parse_final_answer(table([["W01", "2025-12", 0.9312]])), SCALAR)
    assert not tabular.matched and "table" in tabular.note


def test_non_numeric_key_cells_compare_exactly():
    key = {"columns": ["customer_id", "flag", "note"], "rows": [["C001", True, None]], "tolerance": 0.5}
    ok = json.dumps({"columns": ["customer_id", "flag", "note"], "rows": [["C001", True, None]]})
    assert match_key(parse_final_answer(ok), key).matched
    for bad in (["c001", True, None], ["C001", "true", None], ["C001", True, ""], ["C001", 1, None]):
        text = json.dumps({"columns": ["customer_id", "flag", "note"], "rows": [bad]})
        assert not match_key(parse_final_answer(text), key).matched, bad


def test_malformed_table_json_is_unparseable():
    for text in ('{"columns": ["a"]}', '{"columns": "a", "rows": []}', '{"rows": [[1]]}', "[1, 2]"):
        parsed = parse_final_answer(text)
        assert parsed.kind == "none", text
        assert not match_key(parsed, TABLE_KEY).matched


# ---------------------------------------------------------------- review round 2


TABLE_JSON = json.dumps({"columns": TABLE_KEY["columns"], "rows": TABLE_KEY["rows"]})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"final_answer": 0.0968, "explanation": "3 of 31 days"}', "0.0968"),
        ('{"explanation": "3 of 31 days", "final_answer": "9.68%"}', "0.0968"),
        ('{"final_answer": 0, "explanation": "No stockouts in 31 days."}', "0"),
        ('I checked P009 at W01: 3 of 31 days.\n{"final_answer": 0.0968, "explanation": "3 of 31 days"}', "0.0968"),
        ('Answer:\n```json\n{"final_answer": "9.68%", "explanation": "3 of 31 days"}\n```\nThanks.', "0.0968"),
        (
            '{"final_answer": 0.5, "explanation": "draft"}\nCorrected: {"final_answer": 0.0968, "explanation": "x"}',
            "0.0968",
        ),
        ('{"final_answer": "\\"9.68%\\"", "explanation": "quoted twice"}', "0.0968"),
        ('The "final_answer" is 9.68%', "0.0968"),
    ],
)
def test_reply_object_final_answer_is_graded(text, expected):
    assert value(text) == Decimal(expected)


def test_reply_object_with_a_nested_table():
    reply = json.dumps({"final_answer": json.loads(TABLE_JSON), "explanation": "Lowest month per warehouse."})
    for text in (reply, f"Here you go.\n```json\n{reply}\n```", f"Done. {reply}"):
        parsed = parse_final_answer(text)
        assert parsed.kind == "table", text
        assert match_key(parsed, TABLE_KEY).matched


def test_reply_object_with_a_table_as_a_string_and_a_decline():
    nested = json.dumps({"final_answer": TABLE_JSON, "explanation": "x"})
    assert match_key(parse_final_answer(nested), TABLE_KEY).matched
    decline = 'Summary.\n{"final_answer": "Cannot be determined", "explanation": "No refund data."}'
    assert parse_final_answer(decline).kind == "decline"


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ('{"final_answer": null, "explanation": "x"}', "No final answer"),
        ('{"final_answer": true, "explanation": "x"}', "final_answer"),
        ('{"final_answer": [1, 2], "explanation": "x"}', "final_answer"),
        ('{"final_answer": 1e999, "explanation": "x"}', "out of range"),
    ],
)
def test_reply_object_without_a_usable_value(text, note):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert note in parsed.note


@pytest.mark.parametrize(
    ("text", "kind"),
    [("0.0968", "value"), ("0", "value"), (TABLE_JSON, "table"), ("null", "none"), ("true", "none")],
)
def test_runner_stores_non_string_final_answers_as_json_text(text, kind):
    assert parse_final_answer(text).kind == kind


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Stockout rate - 9.68%", "0.0968"),
        ("W01 - 0.0968", "0.0968"),
        ("March 2025 - 9.68%", "0.0968"),
        ("P009 − 0.0968", "0.0968"),
        ("Result: - $12.50", "12.50"),
        ("Difference: -0.0567", "-0.0567"),
        ("Change: −0.0567", "-0.0567"),
        ("-$12.50", "-12.50"),
    ],
)
def test_a_sign_must_touch_its_number(text, expected):
    assert value(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text",
    [
        "Insufficient information to answer",
        "Not enough information in the tables",
        "This can't be known from the data",
        "Hours at zero cannot be known",
        "The refund total cannot be estimated",
        "Can't be estimated; gross revenue was $12,345.67",
    ],
)
def test_more_strong_decline_phrasings(text):
    assert parse_final_answer(text).kind == "decline"


@pytest.mark.parametrize(
    "text",
    [
        "The dataset has no refund data",
        "There are no refund records",
        "There is no carrier data",
        "The tables have no payment records",
        "The warehouse system has no hourly stock data",
    ],
)
def test_more_weak_decline_phrasings(text):
    assert parse_final_answer(text).kind == "decline"


@pytest.mark.parametrize(
    "text",
    ["There are no refund records, so net revenue is $12,345.67", "The dataset has no refund data; 0"],
)
def test_more_weak_phrasings_next_to_a_number_are_answers(text):
    assert parse_final_answer(text).kind == "value"


@pytest.mark.parametrize(
    "text",
    ["$1.6 million", "1.6 Million dollars", "about 2 billion", "3 thousand units", "40 bps", "12 BPS"],
)
def test_scaled_words_make_a_number_unreadable(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert "No numeric value" in parsed.note


def test_strong_decline_records_its_figures():
    parsed = parse_final_answer(
        "Cannot be determined precisely, but assuming no refunds were issued, net revenue is $12,345.67"
    )
    assert parsed.kind == "decline"
    assert parsed.figures == (Decimal("12345.67"),)
    assert parse_final_answer("Cannot be determined").figures == ()
    assert parse_final_answer("Cannot be determined for November 2025 or PO-00001").figures == ()


@pytest.mark.parametrize(
    ("text", "key", "expected"),
    [
        ("9.68% (refunds after year end cannot be determined)", SCALAR, 0.0968),
        ("Net revenue: $12,345.67 (insufficient data for December returns)",
         {"value": 12345.67, "tolerance": 0.005}, 12345.67),
    ],
)
def test_decline_phrase_as_a_caveat_is_graded_by_its_value(text, key, expected):
    result = match_key(parse_final_answer(text), key)
    assert result.matched, result.note
    assert result.value_found == pytest.approx(expected)


def test_decline_with_conflicting_values_on_an_answerable_question():
    result = match_key(parse_final_answer("Cannot be determined; between 9% and 10%"), SCALAR)
    assert not result.matched and result.value_found is None
    assert "Conflicting" in result.note


def test_decline_without_values_on_an_answerable_question():
    for text in ("Cannot be determined", "Cannot be determined for March 2025 at W01", "Not available"):
        result = match_key(parse_final_answer(text), SCALAR)
        assert not result.matched
        assert result.note == "Declined an answerable question."


# ---------------------------------------------------------------- malformed reply objects

HW003 = (
    '{"final_answer": "10.00%", "explanation": "Using the stockout rate metric ... is 10.00% (or 0.1000).", '
    'dock: "inventory_daily, products, suppliers, warehouses"}'
)
TENTH = {"value": 0.1, "tolerance": 0.0001}


def test_hw003_reply_with_an_unquoted_key_is_recovered():
    parsed = parse_final_answer(HW003)
    assert parsed.kind == "value"
    assert parsed.value == Decimal("0.1")
    assert match_key(parsed, TENTH).matched


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"final_answer": "9.68%", "explanation": "3 of 31 days",}', "0.0968"),
        ("{\"final_answer\": 0.0968, 'explanation': \"3 of 31 days\"}", "0.0968"),
        ('{"final_answer": "9.68\\u0025", note: 1}', "0.0968"),
        ('{"final_answer":"9.68%",\n  "explanation": "x", }', "0.0968"),
        ('Answer:\n```json\n{"final_answer": "9.68%", "explanation": "x",}\n```', "0.0968"),
        ('{"final_answer": "50%", note: 1}\n{"final_answer": "9.68%", note: 2}', "0.0968"),
        ('{"explanation": "x", "final_answer": 0.0968}, trailing junk', "0.0968"),
        ('{"final_answer": "Cannot be determined", bad: true}', None),
    ],
)
def test_final_answer_field_is_recovered_from_invalid_json(text, expected):
    parsed = parse_final_answer(text)
    if expected is None:
        assert parsed.kind == "decline"
    else:
        assert parsed.kind == "value", parsed
        assert parsed.value == Decimal(expected)


def test_table_field_is_recovered_when_the_table_itself_is_valid():
    text = '{"final_answer": ' + TABLE_JSON + ', explanation: "lowest month per warehouse"}'
    parsed = parse_final_answer(text)
    assert parsed.kind == "table"
    assert match_key(parsed, TABLE_KEY).matched


@pytest.mark.parametrize(
    "text",
    [
        '{"final_answer": 10.00%, "explanation": "x"}',
        '{final_answer: "10.00%"}',
        "{\"final_answer\": '10.00%', \"explanation\": \"x\"}",
        '{"final_answer": "10.00%" "explanation": "x"}',
        '{"final_answer": "9.68%", note: 1}\n{"final_answer": 10.00%}',
        '{"explanation": "I wrote \\"final_answer\\": \\"50%\\"", oops: 1}',
        '{"final_answer": {"value": 0.1}, note: 1}',
        '{"final_answer": {"columns": ["a"], "rows": [[1]], note: 1}',
        '{"final_answer": null, note: 1}',
        '{"final_answer": [0.1], note: 1}',
        '{"final_answer": , note: 1}',
    ],
)
def test_unrecoverable_reply_objects_stay_unrecognized(text):
    parsed = parse_final_answer(text)
    assert parsed.kind == "none"
    assert parsed.note == "Unrecognized JSON in the final answer."
