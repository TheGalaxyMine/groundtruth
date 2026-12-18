"""Read `{"final_answer": ..., "explanation": ...}` from a model's final text."""

import json

_DECODER = json.JSONDecoder()


def _objects(text: str) -> list[dict]:
    """Top-level JSON objects in order of appearance, wherever they sit (fences, prose)."""
    found = []
    start = text.find("{")
    while start != -1:
        try:
            value, end = _DECODER.raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        found.append(value)
        start = text.find("{", end)  # skip objects nested inside this one
    return found


def _as_text(value: object) -> str:
    """Strings as given; anything else (a number, a columns/rows table, a list) as compact JSON."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse_final_reply(text: str | None) -> tuple[str, str]:
    """Return the answer and explanation from the last object with a `final_answer` key.

    A missing explanation is empty. Without any such object, keep the full text
    in both fields so the grader still sees it. No final text gives two empty strings.
    """
    if not text or not text.strip():
        return "", ""
    for value in reversed(_objects(text)):
        if "final_answer" in value:
            explanation = _as_text(value["explanation"]) if "explanation" in value else ""
            return _as_text(value["final_answer"]), explanation
    return text, text
