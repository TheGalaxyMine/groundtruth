# 05 · Agent runner

Wave 3 · `feat/runner` · Start after Gate 2.

**Goal** — Ask every selected model every question under the same instructions and tool limits. Keep enough evidence to replay the grading decision and account for cost.

**Ownership** — `src/groundtruth/runner/` and its matching tests in `tests/runner/`. Read the [model](../contracts.md#models-and-costs), [MCP](../contracts.md#mcp-tools) and [run](../contracts.md#runs-and-answers) contracts.

## Reads and writes

- Read `config/models.yaml`, `config/prompt.md`, the supplied question bank, dataset metadata, `data/checks.json` and the metric catalog for its version hash. Read keys for selected hosted models only from the environment.
- Send the same instructions and question text to each agent, with access to the four MCP tools. Keep filters, answerability, keys and judge information private. Use a fresh context per question and model.
- Create `results/runs/<date>/` with `run.json`, `questions.jsonl`, `checks.json`, `prompt.md`, `answers.jsonl` and `transcripts.jsonl`, plus `errors.jsonl` when a provider fails. The MCP server writes `tool_calls.jsonl`. Supply the session identifiers and use the matching log entries to reconstruct call counts and SQL in order. Follow the [run contract](../contracts.md#runs-and-answers) for the final reply format, limits and retries.

## Public interface

Expose `run(models: Sequence[str], questions: Path) -> str` from `groundtruth.runner`. Validate the local model IDs, run the requested bank and return the completed `run_id`. Resolve hosted providers through the configured clients and the local model through Ollama. Preserve previous runs on the same day.

## Tests to write first

1. With fake model clients and a controlled MCP trace, run two models over three questions. Require six unique answers with identical question text and instructions across models. Inspect the outgoing payload to prove no private key, expected value or answerability flag reaches a model.
2. Exercise each provider adapter with recorded or synthetic replies, including a tool call, a table answer and an explicit decline. Verify the Ollama adapter needs no API key. Fail clearly for unknown model IDs and missing required credentials.
3. Include multiple turns, repeated SQL and a rejected tool call. Match the trace to the correct question and model. Verify elapsed time, token totals and cost under the saved rates, including zero local API cost.
4. Check the recorded dataset, prompt, catalog and model versions, the exact saved bank and the date suffix on repeat runs. A provider failure must leave identifiable incomplete work. Never fabricate an answer or treat an error as a correct decline.
5. Stop normal runs on a failed data check. In an explicit planted experiment, keep the checked clean bank and the damaged dataset report separate. For a consistency trial run the same bank three times in distinct run directories.

Run `python -m pytest tests/runner` without live calls. At Gate 3, use one configured model over the full bank and reconcile every question with its saved answer and trace.

**Done when** — One model answers the full test bank, and every answer is logged
