"""The final reply is the last JSON object with two string fields."""

import json

import pytest

from groundtruth.runner._reply import parse_final_reply


def obj(answer, explanation):
    return json.dumps({"final_answer": answer, "explanation": explanation})


def test_bare_object():
    assert parse_final_reply(obj("9.68%", "3 of 31 days")) == ("9.68%", "3 of 31 days")


def test_object_in_a_code_fence_after_prose():
    text = "I checked the data.\n```json\n" + obj("9.68%", "3 of 31 days") + "\n```\nDone."
    assert parse_final_reply(text) == ("9.68%", "3 of 31 days")


def test_last_object_wins():
    text = obj("draft", "first try") + "\nOn reflection:\n" + obj("final", "second try")
    assert parse_final_reply(text) == ("final", "second try")


def test_a_trailing_object_without_a_final_answer_does_not_hide_the_reply():
    text = obj("9.68%", "3 of 31 days") + '\nThe query returned {"rows": 1}.'
    assert parse_final_reply(text) == ("9.68%", "3 of 31 days")


def test_table_answer_stays_a_string():
    table = json.dumps({"columns": ["warehouse_id"], "rows": [["W01"]]})
    answer, explanation = parse_final_reply("```\n" + obj(table, "by warehouse") + "\n```")
    assert answer == table and json.loads(answer)["rows"] == [["W01"]]
    assert explanation == "by warehouse"


def test_nested_objects_are_not_mistaken_for_the_reply():
    text = json.dumps({"final_answer": "W01", "explanation": "ok", "detail": {"final_answer": "x", "explanation": "y"}})
    assert parse_final_reply(text) == ("W01", "ok")


@pytest.mark.parametrize(
    "text",
    [
        "The stockout rate was 9.68%.",
        '{"final_answer": "9.68%", "explanation": "unterminated"',
        '```json\n{"answer": "9.68%", "why": "wrong keys"}\n```',
        '{"result": {"final_answer": "nested one level down"}}',
    ],
)
def test_without_a_reply_object_the_full_text_is_kept_in_both_fields(text):
    assert parse_final_reply(text) == (text, text)


@pytest.mark.parametrize(
    "value,stored",
    [
        (0.0968, "0.0968"),
        (42, "42"),
        (True, "true"),
        (None, "null"),
        (["W01", "W02"], '["W01","W02"]'),
        ({"columns": ["warehouse_id", "units"], "rows": [["W01", 1200]]}, '{"columns":["warehouse_id","units"],"rows":[["W01",1200]]}'),
        ({"name": "Dallas – Hub"}, '{"name":"Dallas – Hub"}'),
    ],
)
def test_a_non_string_answer_is_stored_as_compact_json(value, stored):
    text = "Done.\n```json\n" + json.dumps({"final_answer": value, "explanation": "from SQL"}, indent=2) + "\n```"
    answer, explanation = parse_final_reply(text)
    assert answer == stored
    assert json.loads(answer) == value
    assert explanation == "from SQL"


def test_a_non_string_explanation_is_stored_as_compact_json():
    text = json.dumps({"final_answer": "W01", "explanation": {"steps": ["sum units", "rank"]}})
    assert parse_final_reply(text) == ("W01", '{"steps":["sum units","rank"]}')


def test_a_missing_explanation_is_empty():
    assert parse_final_reply('Answer: {"final_answer": "9.68%"}') == ("9.68%", "")


def test_the_last_object_with_a_final_answer_key_wins():
    text = json.dumps({"final_answer": 1, "explanation": "first"}) + json.dumps({"final_answer": 2}) + '{"note": "x"}'
    assert parse_final_reply(text) == ("2", "")


@pytest.mark.parametrize("text", [None, "", "   \n"])
def test_no_final_text_stores_empty_strings(text):
    assert parse_final_reply(text) == ("", "")


def test_decline_is_preserved_verbatim():
    decline = "I cannot answer: the data has no carrier names."
    assert parse_final_reply(obj(decline, "No carrier column exists."))[0] == decline
