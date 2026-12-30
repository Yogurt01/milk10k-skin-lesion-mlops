"""Run the GX checkpoints of the multi-source tables and the taxonomy map; exit 0 pass, 1 an expectation failed,
2 error (the multi_source DAG's gate; same contract as run_checkpoint.py).

Suites in source_suites.py. Results and Data Docs go to the file-based GX project under /reports/gx, the summary
to /reports/gx/results-sources.md and .json. expected_images is the number of distinct isic_ids in bronze (the
snapshot's rows once the adapters ran); datasets are the runnable sources of reference/sources.csv.

Usage (job image): spark-submit run_source_checks.py [--silver lake.silver] [--bronze lake.bronze.source_images]
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, "/opt/dataplatform/jobs")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_checkpoint import describe, markdown  # noqa: E402

TABLES = ("taxonomy_map", "source_images", "lesion_image_pairs", "source_lesion_overlap")
PASSED, FAILED, ERROR = 0, 1, 2


def exit_code(suites: dict[str, list[dict]]) -> int:
    if set(suites) != {f"sources_{t}" for t in TABLES} or any(not rows for rows in suites.values()):
        return ERROR
    return PASSED if all(r["success"] for rows in suites.values() for r in rows) else FAILED


def run(silver: str, bronze: str, reports: Path) -> int:
    import great_expectations as gx
    from catalog_session import catalog_session
    from great_expectations.checkpoint import UpdateDataDocsAction
    from great_expectations.core.run_identifier import RunIdentifier
    from source_suites import build_suite
    from sources import registry, taxonomy

    reports.mkdir(parents=True, exist_ok=True)  # on GKE a scratch folder: the summary also goes to the driver log
    spark = catalog_session("gx-sources", [silver, bronze])
    try:
        context = gx.get_context(mode="file", project_root_dir=str(reports))
        source = context.data_sources.add_or_update_spark(name="lake")
        map_rows = taxonomy.load()
        data = {
            "taxonomy_map": spark.createDataFrame(
                [{k: (v if v != "" else None) for k, v in r.items()} for r in map_rows]
            ),
            **{t: spark.table(f"{silver}.{t}") for t in TABLES[1:]},
        }
        parameters = {
            "expected_images": spark.table(bronze).select("isic_id").distinct().count(),
            "datasets": [s.dataset for s in registry.runnable(registry.load())],
        }
        run_name = f"sources-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        summary = {"namespace": "sources", "run_name": run_name, "parameters": parameters, "suites": {}}
        for table in TABLES:
            asset_name = f"sources.{table}"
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
                gx.ValidationDefinition(name=asset_name, data=batch, suite=suite)
            )
            checkpoint = context.checkpoints.add_or_update(
                gx.Checkpoint(
                    name=f"sources_{table}",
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
        for suite_name, rows in summary["suites"].items():
            print(f"{suite_name:<30} {len(rows):>3} expectations, {sum(not r['success'] for r in rows)} failed")
            for r in rows:
                if not r["success"]:
                    print(
                        f"FAILED {suite_name}: {r['expectation']} [{r['column']}] "
                        f"unexpected={r['unexpected_count']} examples={r['examples']}"
                    )
        (reports / "gx").mkdir(exist_ok=True)
        (reports / "gx" / "results-sources.md").write_text(markdown("sources", run_name, summary))
        (reports / "gx" / "results-sources.json").write_text(json.dumps(summary, indent=2, default=str))
        print(
            json.dumps({"gx": "sources", "run_name": run_name, "success": summary["success"], "parameters": parameters})
        )
        return code
    finally:
        spark.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--silver", default="lake.silver")
    parser.add_argument("--bronze", default="lake.bronze.source_images")
    parser.add_argument("--reports", type=Path, default=Path("/reports"))
    args = parser.parse_args()
    try:
        return run(args.silver, args.bronze, args.reports)
    except Exception:
        traceback.print_exc()
        print(json.dumps({"gx": "sources", "error": True}))
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
