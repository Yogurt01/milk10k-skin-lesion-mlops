"""Run the GX checkpoints on the silver tables of one namespace; exit 0 pass, 1 an expectation failed, 2 error.

The GX project is file-based under /reports/gx (DP_REPORTS_DIR, outside the repo): suites, validation results and
the Data Docs site (gx/uncommitted/data_docs/local_site/index.html). One checkpoint per table (GX passes one
DataFrame per checkpoint run), all in one run with a shared run name. Prints a summary table and one JSON line,
and writes the summary as Markdown to /reports/gx/results-<namespace>.md (for docs/gx-results.md).

Usage (job image): spark-submit run_checkpoint.py [--namespace silver | gx_faults] [--run-start ISO-8601]
The DAG's gate task runs exactly this command; exit 1 fails the run without retry, exit 2 is retried.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, "/opt/dataplatform/jobs")

TABLES = ("isic_images", "clinic_observations", "image_clinical", "image_stats")
PASSED, FAILED, ERROR = 0, 1, 2


def exit_code(suites: dict[str, list[dict]]) -> int:
    """The gate's contract (orchestration): 0 only when every checkpoint ran and every expectation passed;
    1 when any expectation of any table failed; 2 when a table's checkpoint produced no results."""
    if set(suites) != {f"silver_{t}" for t in TABLES} or any(not rows for rows in suites.values()):
        return ERROR
    return PASSED if all(r["success"] for rows in suites.values() for r in rows) else FAILED


def suite_parameters(expected_images: int, run_start: datetime, skew_minutes: int) -> dict:
    """Runtime values of the suites' parameters: the image count from the lake, and the latest allowed clinic time
    (the checkpoint's start plus a small clock-skew margin), so live clinic rows pass and future ones fail."""
    if run_start.tzinfo is None:
        raise ValueError("run_start must be timezone-aware")
    return {
        "expected_images": expected_images,
        "observed_at_max": run_start.astimezone(UTC) + timedelta(minutes=skew_minutes),
    }


def printable(parameters: dict) -> dict:
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in parameters.items()}


def frames(spark, namespace: str) -> dict:
    from pyspark.sql import functions as F

    tables = {t: spark.table(f"lake.{namespace}.{t}") for t in TABLES}
    clinic_lesion = tables["clinic_observations"].select("isic_id", F.col("lesion_id").alias("clinic_lesion_id"))
    tables["image_clinical"] = tables["image_clinical"].join(clinic_lesion, "isic_id", "left")
    return {t: frame.cache() for t, frame in tables.items()}


def expected_images(spark, namespace: str) -> int:
    """Bronze image rows minus the rows the dedup dropped (bronze is shared; the dropped rows are per namespace)."""
    return (
        spark.table("lake.bronze.isic_image_objects").count()
        - spark.table(f"lake.{namespace}.isic_image_duplicates").count()
    )


def describe(result) -> dict:
    config = result.expectation_config
    kwargs = {k: v for k, v in config.kwargs.items() if k not in ("batch_id",)}
    details = result.result or {}
    examples = details.get("partial_unexpected_list") or []
    observed = details.get("observed_value")
    return {
        "expectation": config.type,
        "column": kwargs.get("column")
        or kwargs.get("column_list")
        or (f"{kwargs['column_A']} vs {kwargs['column_B']}" if "column_A" in kwargs else ""),
        "success": bool(result.success),
        "unexpected_count": details.get("unexpected_count"),
        "observed": observed if isinstance(observed, (int, float, str)) else None,
        "examples": [str(e) for e in examples[:5]],
    }


def markdown(namespace: str, run_name: str, summary: dict) -> str:
    lines = [
        f"### Namespace `{namespace}`: {'PASSED' if summary['success'] else 'FAILED'} (run `{run_name}`)",
        "",
        "| Suite | Expectations | Passed | Failed |",
        "|---|---:|---:|---:|",
    ]
    for suite, rows in summary["suites"].items():
        failed = sum(not r["success"] for r in rows)
        lines.append(f"| {suite} | {len(rows)} | {len(rows) - failed} | {failed} |")
    failures = [(s, r) for s, rows in summary["suites"].items() for r in rows if not r["success"]]
    if failures:
        lines += [
            "",
            "Failed expectations:",
            "",
            "| Suite | Expectation | Column | Unexpected | Observed | Examples |",
            "|---|---|---|---:|---|---|",
        ]
        for suite, r in failures:
            examples = ", ".join(r["examples"]) or "-"
            unexpected = "-" if r["unexpected_count"] is None else r["unexpected_count"]
            observed = "-" if r["observed"] is None else r["observed"]
            lines.append(f"| {suite} | `{r['expectation']}` | {r['column']} | {unexpected} | {observed} | {examples} |")
    return "\n".join(lines) + "\n"


def run(namespace: str, reports: Path, run_start: datetime) -> int:
    import great_expectations as gx
    from great_expectations.checkpoint import UpdateDataDocsAction
    from great_expectations.core.run_identifier import RunIdentifier
    from lake_session import lake_session

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from suites import CLOCK_SKEW_MINUTES, build_suite

    spark = lake_session(f"gx-{namespace}")
    try:
        context = gx.get_context(mode="file", project_root_dir=str(reports))
        source = context.data_sources.add_or_update_spark(name="lake")
        data = frames(spark, namespace)
        parameters = suite_parameters(expected_images(spark, namespace), run_start, CLOCK_SKEW_MINUTES)
        run_name = f"{namespace}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        summary = {"namespace": namespace, "run_name": run_name, "parameters": printable(parameters), "suites": {}}
        for table in TABLES:
            asset_name = f"{namespace}.{table}"
            try:
                asset = source.get_asset(asset_name)
            except LookupError:
                asset = source.add_dataframe_asset(name=asset_name)
            try:
                batch = asset.get_batch_definition("whole")
            except KeyError:
                batch = asset.add_batch_definition_whole_dataframe("whole")
            suite = context.suites.add_or_update(build_suite(table))
            validation = context.validation_definitions.add_or_update(
                gx.ValidationDefinition(name=f"{asset_name}", data=batch, suite=suite)
            )
            checkpoint = context.checkpoints.add_or_update(
                gx.Checkpoint(
                    name=f"{namespace}_{table}",
                    validation_definitions=[validation],
                    actions=[UpdateDataDocsAction(name="data_docs")],
                    result_format={"result_format": "SUMMARY", "partial_unexpected_count": 5},
                )
            )
            result = checkpoint.run(
                batch_parameters={"dataframe": data[table]},
                expectation_parameters=parameters,
                run_id=RunIdentifier(run_name=run_name),
            )
            rows = []
            for validation_result in result.run_results.values():
                rows += [describe(r) for r in validation_result.results]
            summary["suites"][suite.name] = rows
        code = exit_code(summary["suites"])
        summary["success"] = code == PASSED

        width = max(len(s) for s in summary["suites"])
        print(f"{'suite':<{width}}  expectations  failed")
        for suite_name, rows in summary["suites"].items():
            print(f"{suite_name:<{width}}  {len(rows):>12}  {sum(not r['success'] for r in rows):>6}")
        for suite_name, rows in summary["suites"].items():
            for r in rows:
                if not r["success"]:
                    print(
                        f"FAILED {suite_name}: {r['expectation']} [{r['column']}] unexpected={r['unexpected_count']} "
                        f"observed={r['observed']} examples={r['examples']}"
                    )
        text = markdown(namespace, run_name, summary)
        (reports / "gx" / f"results-{namespace}.md").write_text(text)
        (reports / "gx" / f"results-{namespace}.json").write_text(json.dumps(summary, indent=2, default=str))
        failed = sum(not r["success"] for rows in summary["suites"].values() for r in rows)
        print(
            json.dumps(
                {
                    "gx": namespace,
                    "run_name": run_name,
                    "success": summary["success"],
                    "failed": failed,
                    "parameters": printable(parameters),
                    "data_docs": "gx/uncommitted/data_docs/local_site/index.html",
                }
            )
        )
        return code
    finally:
        spark.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--namespace", default="silver")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    parser.add_argument(
        "--run-start",
        type=datetime.fromisoformat,
        default=None,
        help="start instant for the observed_at upper bound (default: now, UTC); for re-checks and tests",
    )
    args = parser.parse_args()
    try:
        return run(args.namespace, args.reports, args.run_start or datetime.now(UTC))
    except Exception:  # the checkpoint could not run: configuration or runtime error, not a data problem
        traceback.print_exc()
        print(json.dumps({"gx": args.namespace, "error": True}))
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
