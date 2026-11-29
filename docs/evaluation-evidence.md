# Development comparison and episode evidence

Run from the repository root.

```sh
uv python install
make bootstrap
make check
.venv/bin/python -m ecommerce_agent.cli compare-episodes --dry-run --output var/comparisons
```

The dry run writes a unique `comparison-*/plan.json` and needs only the development configuration. It runs without M5 files, PostgreSQL, or model credentials. The default plan uses seed `20261119`, replicate `0`, and all combinations of normal, demand surge, and supplier delay with the fixed workflow, single agent, and agent team. Each matched group shares the same scenario parameters, keyed simulation draws, prepared input data, and project configuration.

Prepare the [M5 input files](../README.md#2-prepare-the-historical-data), then run the nine-episode comparison:

```sh
make data
.venv/bin/python -m ecommerce_agent.cli compare-episodes --output var/comparisons
```

The live comparison needs prepared M5 data and native PostgreSQL, which the runner starts automatically. The two agent arms require a valid `PORTKEY_API_KEY` in the environment or local `.env` and can incur model charges. The gateway also accepts optional `PORTKEY_MODEL` and `PORTKEY_BASE_URL` overrides. Use `--controllers fixed` for a persisted comparison without gateway access. `--seeds 12 20` configures two distinct seeds and `--replicates 2` adds replicate indices 0 and 1 per seed. `--data-dir` selects the prepared input directory and the global `--config` option before the subcommand selects a shared config. The aggregate labels require a 14-day core and 14-day continuation.

To include estimated model cost, set `--input-rate` and `--output-rate` together in USD per million tokens using the rates applicable to the gateway model. The command records the supplied rates in the batch JSON. Reports use the investigation usage ledger for input/output tokens and call counts, so those totals can include conservative budget charges for uncertain requests. Estimated cost uses the sum of provider-reported input and output tokens. The provider’s output count includes reasoning tokens. If rates or provider usage for any attempted call are missing, the cost is null and the JSON row explains why. A fixed run with explicit rates has zero model cost. Estimates are separate from simulated operating profit.

Each batch has its own directory containing `plan.json`, `results.json`, `results.csv`, and the episode evidence under `runs/`. JSON uses null and CSV uses a blank cell for missing values. The 28-day columns use `metrics.extended`. Operating profit is stored as millicents, with 100,000 millicents per USD. Fill rate is a fraction, and lost units are unit counts. `tool_calls` counts charged calls in the ledger, which can differ from the number of exported tool records. `failures` counts failed or timed-out investigations and proposals without successful execution. If an episode aborts, the row records one episode failure and leaves unavailable values blank. A completed simulator run with a technical failure still exports evidence and keeps its usage and decision counts, with aggregate outcome metrics left blank. The command writes the summaries and exits with status 1 if any episode fails. Use the development results for inspection and debugging. The small matrix does not support final-experiment or general merchant-performance claims.

## Episode JSON 1.0.0

The standalone `episode` command also exports this format and prints its `report` path. Evidence is published as `evidence.json` in a fresh `episode-*` directory before the runner drops the database. An export failure identifies the stage, exception type, and database name, and leaves the database available for inspection. `--keep-database` retains it after a successful export. Runtime credential files live under `var/runtime/episodes/`, outside the default evidence directories, and should stay local. For offline parity checking, `episode --check-offline` requires prepared M5 data and the fixed controller. It writes a separate simulation artifact under `offline/`, which includes evaluator material.

| JSON field | Contents |
| --- | --- |
| `schema_version`, `episode_id`, `controller` | Format version, unique episode database identifier, and controller arm. |
| `configuration`, `effective_controller_limits` | Shared project settings and the limits in force. The fixed controller makes zero model calls. The agent team shares a 5,000-output-token limit under the current policy, compared with 3,000 for the single agent under the default config. The deadline is 90 seconds per worker attempt. The agents charge mandatory submission validation even if it takes the charged tool count past the normal request cap. |
| `controller_evidence.investigations` | `run_id`, review day, controller, terminal state and outcome, explanation, evidence IDs, request with released alerts, attempts, and usage. |
| `controller_evidence.briefings` | The structured opening inputs sent to each agent conversation, linked by `run_id`, `sequence`, and `conversation`. Includes compact store data and any specialist forecast briefing. |
| `controller_evidence.tools` | Each persisted tool record links by `run_id` and trace `sequence`. Where present, `evidence_id` matches a tool response’s `tool_call_id` and can be cited from an investigation or proposal. Records include arguments, the numerical response when available, and the compact `model_view` when returned to an agent. Model-issued `call_id` values are conversation-local and can recur. An unsuccessful call may have no evidence ID or numerical response. Malformed JSON has null parsed arguments. Mandatory server-side validation produces evidence but does not send the numerical response to the model. |
| `application_records` | Proposed bundles, approvals, and execution receipts. `run_id` links the proposal to its investigation. `proposal_id` and `payload_hash` link the same submitted payload across approval and execution, and the receipt has its own `execution_id`. |
| `evaluator_only` | Scenario ID, parameters, seed and replicate, usage ledger totals, recorded model response usage, elapsed runner time, event log, and simulator metrics. `metric_horizons_days` identifies `metrics.core` and `metrics.extended`. Keep this section out of controller inputs and out of the explanation scoring packet. |

The export selects application and evaluator fields explicitly. It omits authentication records, credential files, raw conversation messages, and the private simulator checkpoint. Free-text fields and tool payloads are scrubbed for credential fields, echoed secrets, bearer values, and connection strings. A redacted payload may differ from the original hashed version. Use the persisted payload hash as a linkage ID.
