"""Catalyst plans and timings of the silver joins with and without a broadcast join (docs/batch-design.md, section 5).

Queries:
    a  silver.isic_images LEFT JOIN clinic_observations read over JDBC (the silver join; clinic side small)
    b  silver.image_stats JOIN silver.isic_images JOIN the diagnosis map (a tiny reference table, null-safe keys)
Variants:
    smj  AQE off, spark.sql.autoBroadcastJoinThreshold=-1: SortMergeJoin, both sides shuffled
    bhj  AQE off, broadcast() hint on the small sides: BroadcastHashJoin, the big side is not shuffled
    aqe  AQE on, default threshold, no hint: what Spark chooses alone (static plan, then the final adaptive plan)
Each variant runs once to warm up, then RUNS times; the median is reported. Sizes: the real tables, and the image
side amplified x AMPLIFY in memory (nothing written to the lake), where the shuffle cost is measurable. The action
is a write to the noop sink, so no lake write and no result on the driver.

Writes a Markdown report to /reports/catalyst-joins.md (copied into docs/ by `make catalyst`).

Usage (job image): spark-submit catalyst_joins.py [--runs 5] [--amplify 50]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import platform
import re
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from lake_session import lake_session
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from silver import CLINIC_URL, clinic_reader, diagnosis_map_frame

IMAGES = "lake.silver.isic_images"
DEMOTE_RATIO = "spark.sql.adaptive.nonEmptyPartitionRatioForBroadcastJoin"
STATS = "lake.silver.image_stats"
IMAGE_COLUMNS = [
    "isic_id",
    "lesion_id",
    "dataset_id",
    "age_approx",
    "sex",
    "anatom_site_general",
    "diagnosis_1",
    "diagnosis_2",
    "diagnosis_3",
]
VARIANTS = {
    "smj": ("AQE off, broadcast disabled (threshold -1)", False, False, "-1"),
    "bhj": ("AQE off, broadcast() hint on the small sides", False, True, "-1"),
    "aqe": ("AQE on, no hint, default threshold (10 MB)", True, False, str(10 * 1024 * 1024)),
}


def clinic(spark: SparkSession) -> DataFrame:
    return (
        clinic_reader(spark)
        .option("dbtable", "clinic.lesion_observations")
        .load()
        .select("isic_id", F.col("lesion_id").alias("clinic_lesion_id"), "observed_at", "diameter_mm")
    )


def query_a(spark: SparkSession, images: DataFrame, hint: bool) -> DataFrame:
    small = clinic(spark)
    return images.join(F.broadcast(small) if hint else small, "isic_id", "left")


def query_b(spark: SparkSession, images: DataFrame, hint: bool, reference: Path) -> DataFrame:
    stats = spark.table(STATS).select("isic_id", "sharpness", "luminance_mean")
    mapping = diagnosis_map_frame(spark, reference / "diagnosis_map.csv").select(
        "m_d1", "m_d2", "m_d3", "diagnosis_ham7"
    )
    if hint:
        stats, mapping = F.broadcast(stats), F.broadcast(mapping)
    on = (
        F.col("diagnosis_1").eqNullSafe(F.col("m_d1"))
        & F.col("diagnosis_2").eqNullSafe(F.col("m_d2"))
        & F.col("diagnosis_3").eqNullSafe(F.col("m_d3"))
    )
    return images.join(stats, "isic_id").join(mapping, on)


def configure(spark: SparkSession, variant: str) -> None:
    _, aqe, _, threshold = VARIANTS[variant]
    spark.conf.set("spark.sql.adaptive.enabled", str(aqe).lower())
    spark.conf.set("spark.sql.autoBroadcastJoinThreshold", threshold)


def explain(frame: DataFrame, mode: str) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        frame.explain(mode=mode)
    return buffer.getvalue().strip()


def join_operators(plan: str) -> list[str]:
    """Join operators of the plan tree, top to bottom: of the final plan when AQE has run (not its initial plan)."""
    tree = plan.split("\n\n\n")[0].split("\n(1) ")[0]
    if "== Final Plan ==" in tree:
        tree = tree.split("== Final Plan ==")[1].split("== Initial Plan ==")[0]
    found = re.findall(r"\b(SortMergeJoin|BroadcastHashJoin|ShuffledHashJoin|BroadcastNestedLoopJoin)\b", tree)
    final = " (isFinalPlan=true)" if "isFinalPlan=true" in plan else ""
    return [*found[:-1], found[-1] + final] if found and final else found


def timed(build, runs: int) -> tuple[float, list[float]]:
    build().write.format("noop").mode("overwrite").save()  # warm-up: JIT, metadata, JDBC connection
    samples = []
    for _ in range(runs):
        frame = build()
        started = time.perf_counter()
        frame.write.format("noop").mode("overwrite").save()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples), samples


def scrub(text: str) -> str:
    for name in ("CLINIC_READER_PASSWORD", "CATALOG_DB_PASSWORD", "AWS_SECRET_ACCESS_KEY"):
        value = os.environ.get(name)
        if value:
            text = text.replace(value, "***")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--amplify", type=int, default=50)
    parser.add_argument("--reference", type=Path, default=Path("/opt/dataplatform/reference"))
    parser.add_argument("--out", type=Path, default=Path("/reports/catalyst-joins.md"))
    args = parser.parse_args()

    spark = lake_session("catalyst-joins")
    try:
        real = spark.table(IMAGES).select(*IMAGE_COLUMNS)
        amplified = (
            real.crossJoin(spark.range(args.amplify).withColumnRenamed("id", "copy_no"))
            .drop("copy_no")
            .localCheckpoint(eager=True)
        )
        sizes = {"real": (real, real.count()), f"x{args.amplify}": (amplified, amplified.count())}
        queries = {
            "a": ("isic_images LEFT JOIN clinic_observations (JDBC)", lambda im, h: query_a(spark, im, h)),
            "b": (
                "image_stats JOIN isic_images JOIN diagnosis_map",
                lambda im, h: query_b(spark, im, h, args.reference),
            ),
        }

        plans, timings, operators = {}, [], {}
        for qid, (_, build) in queries.items():
            for variant, (_, _, hint, _) in VARIANTS.items():
                configure(spark, variant)
                frame = build(real, hint)
                static = explain(frame, "formatted")
                operators[(qid, variant, "static")] = join_operators(static)
                plans[(qid, variant)] = static
                if variant == "aqe":
                    for size, (images, _) in sizes.items():
                        final = build(images, hint)
                        final._jdf.queryExecution().toRdd().count()  # run it, then the adaptive plan is final
                        text = explain(final, "formatted")
                        operators[(qid, variant, f"final {size}")] = join_operators(text)
                        if size == "real":
                            plans[(qid, "aqe-final")] = text
                for size, (images, rows) in sizes.items():
                    median, samples = timed(
                        lambda images=images, hint=hint, build=build: build(images, hint), args.runs
                    )
                    timings.append((qid, variant, size, rows, median, samples))
                    print(f"{qid} {variant} {size}: median {median:.3f} s over {args.runs} runs", flush=True)

        # AQE demotes a broadcast when a join side has many empty shuffle partitions (8 map rows in 200 partitions):
        # with the ratio rule switched off, the final plan of query b broadcasts the map too.
        configure(spark, "aqe")
        spark.conf.set(DEMOTE_RATIO, "0")
        check = query_b(spark, real, False, args.reference)
        check._jdf.queryExecution().toRdd().count()
        operators[("b", "aqe", f"final real, {DEMOTE_RATIO.rsplit('.', 1)[1]}=0")] = join_operators(
            explain(check, "formatted")
        )
        spark.conf.unset(DEMOTE_RATIO)

        configure(spark, "bhj")
        extended = explain(query_a(spark, real, True), "extended")
        configure(spark, "aqe")
        pushdown_frame = (
            clinic_reader(spark)
            .option("dbtable", "clinic.lesion_observations")
            .load()
            .filter((F.col("observed_at") >= F.lit("2017-01-01").cast("timestamp")) & (F.col("diameter_mm") > 10))
            .select("isic_id", "diameter_mm")
        )
        pushdown = explain(pushdown_frame, "formatted")
        pushed = [line.strip() for line in pushdown.splitlines() if "PushedFilters" in line]

        lines = [
            "# Catalyst plans and broadcast joins",
            "",
            f"Generated by `make -C dataplatform catalyst` ({datetime.now(UTC):%Y-%m-%d %H:%M} UTC) with "
            f"`spark/jobs/catalyst_joins.py`: Spark {spark.version}, Python {platform.python_version()}, "
            f"`{spark.conf.get('spark.master')}`, driver memory {spark.conf.get('spark.driver.memory')}, "
            f"`spark.sql.shuffle.partitions` {spark.conf.get('spark.sql.shuffle.partitions')}. "
            f"Each timing: one warm-up, then {args.runs} runs, median; action = write to the `noop` sink. "
            f"Images: {sizes['real'][1]:,} rows (real) and {sizes[f'x{args.amplify}'][1]:,} rows "
            f"(x{args.amplify}, in memory). Clinic side: JDBC `{CLINIC_URL}` with the read-only account.",
            "",
            "Queries:",
            "",
            *[f"- **{q}**: {desc}" for q, (desc, _) in queries.items()],
            "",
            "Variants:",
            "",
            *[f"- **{v}**: {desc}" for v, (desc, *_) in VARIANTS.items()],
            "",
            "## Timings (seconds)",
            "",
            "| Query | Variant | Images | Rows | Median | Runs |",
            "|---|---|---|---:|---:|---|",
        ]
        for qid, variant, size, rows, median, samples in timings:
            runs = ", ".join(f"{s:.2f}" for s in samples)
            lines.append(f"| {qid} | {variant} | {size} | {rows:,} | {median:.3f} | {runs} |")
        median_of = {(q, v, s): m for q, v, s, _, m, _ in timings}
        lines += ["", "Broadcast speed-up (median smj / median bhj; aqe / bhj):", ""]
        for qid in queries:
            for size in sizes:
                smj, bhj, aqe = (median_of[(qid, v, size)] for v in ("smj", "bhj", "aqe"))
                lines.append(f"- query {qid}, {size}: smj/bhj = {smj / bhj:.2f}x, aqe/bhj = {aqe / bhj:.2f}x")
        lines += [
            "",
            "## Join operators chosen",
            "",
            "| Query | Variant | Plan | Join operators |",
            "|---|---|---|---|",
        ]
        for (qid, variant, which), ops in operators.items():
            lines.append(f"| {qid} | {variant} | {which} | {', '.join(ops) or '-'} |")
        lines += [
            "",
            "## Findings",
            "",
            "- With broadcast disabled (smj) every join is a SortMergeJoin: both sides shuffled (`Exchange`) and "
            "sorted. The `broadcast()` hint (bhj) removes the shuffle of the big side: the largest speed-ups above.",
            "- Even with the default 10 MB threshold the static plan (aqe, static) cannot broadcast the JDBC source "
            "or the in-memory map (`Scan ExistingRDD`): they have no size estimate. Only `image_stats` is broadcast "
            "statically, because Iceberg reports its size.",
            "- AQE alone recovers most of it: query a's static plan is a SortMergeJoin, and the final plan "
            "(`isFinalPlan=true`) is a BroadcastHashJoin once the JDBC stage has run and its real size is known. "
            "The broadcast is decided after the big side was already shuffled, so AQE stays slower than the hint.",
            "- In query b AQE broadcasts `image_stats` (Iceberg reports its size) but keeps the SortMergeJoin with "
            f"the 8-row map: `{DEMOTE_RATIO}` (default 0.2) demotes a broadcast when most shuffle partitions of "
            "that side are empty (8 rows in 200 partitions). Set to 0, the final plan broadcasts the map too "
            "(last row of the operator table).",
            "- The silver job therefore states the broadcast of the diagnosis map explicitly (`F.broadcast`), "
            "and keeps the clinic join to AQE (the clinic side grows with the CDC stage).",
            "- JDBC filters on the clinic source are pushed to PostgreSQL (`*` = pushed and handled by the source).",
            "",
            "## JDBC predicate pushdown",
            "",
            "`observed_at >= 2017-01-01 AND diameter_mm > 10` on the JDBC source:",
            "",
            "```text",
            *pushed,
            "```",
            "",
            "## Plans (real size)",
            "",
        ]
        for (qid, variant), text in plans.items():
            title = f"Query {qid}, {variant}" + (" (static plan)" if variant == "aqe" else "")
            lines += [f"<details><summary>{title}</summary>", "", "```text", text, "```", "", "</details>", ""]
        lines += [
            "<details><summary>Query a, bhj: explain extended (parsed, analyzed, optimized, physical)</summary>",
            "",
            "```text",
            extended,
            "```",
            "",
            "</details>",
            "",
        ]
        report = scrub("\n".join(lines)) + "\n"
        args.out.write_text(report)
        print(f"report written: {args.out.name} ({len(report.splitlines())} lines)")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    sys.exit(main())
