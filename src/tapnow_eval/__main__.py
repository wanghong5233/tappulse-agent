"""Eval CLI: python -m tapnow_eval <subcommand>."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT, load_settings
from tapnow_agent.llm import OpenAIChat
from tapnow_agent.report import build_report
from tapnow_agent.trace import data_fingerprint
from tapnow_eval import analysis
from tapnow_eval.aggregate import TrialScore, read_sessions, score_run
from tapnow_eval.calibration import (
    DEFAULT_LABELS_PATH,
    Trial,
    detection_rates,
    human_agreement,
    judge_agreement,
    outcomes_as_rows,
    read_labels,
    rule_vs_judge,
    run_perturbation,
    sample_for_labeling,
    write_label_template,
)
from tapnow_eval.cases import EvalCase, load_cases
from tapnow_eval.compare import paired_compare
from tapnow_eval.export import (
    load_scores,
    render_casefile,
    save_scores,
    write_analysis,
    write_deliverable_csv,
    write_json,
    write_scores_csv,
)
from tapnow_eval.golden import compute_golden
from tapnow_eval.judge import JudgeRunner
from tapnow_eval.runner import DEFAULT_TRIALS, RunSpec, run_cases


def trace_root() -> Path:
    override = os.environ.get("TAPNOW_TRACE_ROOT")
    if override:
        return Path(override)
    return PROJECT_ROOT / "traces"


def run_dir(version: str) -> Path:
    return trace_root() / version


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        prog="tappulse-eval", description="TapNow evaluation pipeline"
    )
    sub = parser.add_subparsers(dest="command", required=False)

    run = sub.add_parser("run", help="run eval cases and append sessions")
    run.add_argument("--run-version", required=True)
    run.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--split", choices=("all", "dev", "holdout"), default="all")
    run.add_argument("--cases", default=None, help="comma-separated case ids")
    run.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    run.set_defaults(func=cmd_run)

    score = sub.add_parser("score", help="score sessions already on disk")
    score.add_argument("--run-version", required=True)
    score.add_argument("--judge", choices=("primary", "secondary", "none"), default="primary")
    score.add_argument("--workers", type=int, default=4)
    score.add_argument("--trial", type=int, default=None, help="only score a single trial number")
    score.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    score.set_defaults(func=cmd_score)

    analyze = sub.add_parser("analyze", help="stratified analysis of one run")
    analyze.add_argument("--run-version", required=True)
    analyze.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    analyze.add_argument("--unseal", action="store_true")
    analyze.set_defaults(func=cmd_analyze)

    compare = sub.add_parser("compare", help="paired comparison of two runs")
    compare.add_argument("--base", required=True)
    compare.add_argument("--new", required=True)
    compare.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    compare.add_argument("--unseal", action="store_true")
    compare.set_defaults(func=cmd_compare)

    casefile = sub.add_parser("casefile", help="render one session as Markdown")
    casefile.add_argument("trace_id")
    casefile.add_argument("--run-version", required=True)
    casefile.add_argument("--blind", action="store_true")
    casefile.add_argument("--out", type=Path)
    casefile.set_defaults(func=cmd_casefile)

    report = sub.add_parser("report", help="render a session report with charts")
    report.add_argument("trace_id")
    report.add_argument("--run-version", required=True)
    report.add_argument("--out-dir", type=Path)
    report.set_defaults(func=cmd_report)

    calibrate = sub.add_parser("calibrate", help="judge reliability checks")
    calibrate.add_argument("--run-version", required=True)
    calibrate.add_argument("--split", choices=("dev", "all"), default="dev")
    calibrate.add_argument("--unseal", action="store_true")
    calibrate.add_argument("--perturb", action="store_true")
    calibrate.add_argument("--sample-labels", action="store_true")
    calibrate.add_argument("--per-kind", type=int, default=10)
    calibrate.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    calibrate.set_defaults(func=cmd_calibrate)

    exp_tbl = sub.add_parser("export-table", help="export deliverable 评估结果表.csv")
    exp_tbl.add_argument(
        "--run-versions",
        required=True,
        help="comma-separated run versions, e.g. baseline_v1 or baseline_v1,iter_v2",
    )
    exp_tbl.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    exp_tbl.add_argument("--unseal", action="store_true")
    exp_tbl.add_argument(
        "--out",
        type=Path,
        default=PROJECT_ROOT / "deliverables" / "任务二" / "评估结果表.csv",
    )
    exp_tbl.set_defaults(func=cmd_export_table)

    summ = sub.add_parser("summary", help="print compact before/after evaluation overview")
    summ.add_argument("--base", default="baseline_v1")
    summ.add_argument("--new", default="iter_v2")
    summ.set_defaults(func=cmd_summary)

    args = parser.parse_args(argv)
    if args.command is None:
        args.base = "baseline_v1"
        args.new = "iter_v2"
        return int(cmd_summary(args))
    return int(args.func(args))


def cmd_run(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        return _die(f"配置错误：{exc}")
    try:
        chosen = _select_cases(args.split, args.cases)
    except ValueError as exc:
        return _die(str(exc))

    def factory() -> OpenAIChat:
        return OpenAIChat(settings.agent, enable_thinking=settings.enable_thinking)

    spec = RunSpec(
        run_version=args.run_version,
        out_dir=run_dir(args.run_version),
        trials=args.trials,
        workers=args.workers,
        db_path=args.db,
    )

    def on_done(record: dict[str, Any]) -> None:
        print(f"{record['trace_id']} {record['status']}", file=sys.stderr)

    run_cases(chosen, spec, factory, on_done=on_done)
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    directory = run_dir(args.run_version)
    sessions_path = directory / "sessions.jsonl"
    manifest_path = directory / "run_manifest.json"
    if not sessions_path.is_file():
        return _die(f"找不到 {sessions_path}")
    if not manifest_path.is_file():
        return _die(f"找不到 {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    prompt = manifest.get("system_prompt")
    if not isinstance(prompt, str):
        return _die("run_manifest.json 缺少 system_prompt")
    fp_err = _verify_run_fingerprint(sessions_path, manifest, args.db)
    if fp_err:
        return _die(fp_err)

    judge: JudgeRunner | None = None
    if args.judge == "none":
        json_name, csv_name = "scores_rule_only.json", "scores_rule_only.csv"
    else:
        try:
            settings = load_settings()
        except ValueError as exc:
            return _die(f"配置错误：{exc}")
        if args.judge == "primary":
            endpoint = settings.judge
            label = "JUDGE"
            if args.trial is not None:
                json_name = f"scores_trial{args.trial}.json"
                csv_name = f"scores_trial{args.trial}.csv"
            else:
                json_name, csv_name = "scores.json", "scores.csv"
            log_path = directory / "judge_calls.jsonl"
        else:
            endpoint = settings.judge2
            label = "JUDGE2"
            json_name, csv_name = "scores_secondary.json", "scores_secondary.csv"
            log_path = directory / "judge_calls_secondary.jsonl"
        if endpoint is None:
            return _die(f"配置错误：未配置 {label} 端点（需要 {label}_MODEL）")
        judge = JudgeRunner(OpenAIChat(endpoint, temperature=0.0), log_path)

    cases = {case.case_id: case for case in load_cases()}
    golden = compute_golden(list(cases.values()), db_path=args.db)
    scores = score_run(
        sessions_path, cases, golden, prompt, judge, workers=args.workers, trial=args.trial
    )
    save_scores(scores, directory / json_name)
    write_scores_csv(scores, _latest_records(sessions_path), directory / csv_name)
    print(f"已评分 {len(scores)} 条，写入 {json_name}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    blocked = _holdout_block(args.split, args.unseal)
    if blocked:
        return _die(blocked)
    directory = run_dir(args.run_version)
    try:
        scores = _load_score_file(directory / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到 {exc}")
    sessions_path = directory / "sessions.jsonl"
    if not sessions_path.is_file():
        return _die(f"找不到 {sessions_path}")
    filtered = _filter_scores(scores, args.split)
    if not filtered:
        return _die(f"{args.split} 下没有评分，无法分析")
    by_trace = _latest_records(sessions_path)
    records = [by_trace[score.trace_id] for score in filtered if score.trace_id in by_trace]
    result = analysis.analyse(analysis.to_frame(filtered), records)
    write_analysis(result, directory / f"analysis_{args.split}")
    _print_analysis(result, filtered)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    blocked = _holdout_block(args.split, args.unseal)
    if blocked:
        return _die(blocked)
    try:
        base_scores = _load_score_file(run_dir(args.base) / "scores.json")
        new_scores = _load_score_file(run_dir(args.new) / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到 {exc}")
    # paired_compare treats split as an equality filter, and no case is labelled "all".
    split_arg = None if args.split == "all" else args.split
    try:
        compared = paired_compare(
            analysis.to_frame(base_scores),
            analysis.to_frame(new_scores),
            split=split_arg,
        )
    except ValueError as exc:
        return _die(f"无法比较：{exc}")
    compared = {**compared, "split": args.split}
    new_dir = run_dir(args.new)
    stem = f"compare_vs_{args.base}_{args.split}"
    write_json(compared, new_dir / f"{stem}.json")
    compared["per_case"].to_csv(new_dir / f"{stem}_per_case.csv", index=False, encoding="utf-8-sig")
    _print_compare(compared)
    return 0


def cmd_casefile(args: argparse.Namespace) -> int:
    directory = run_dir(args.run_version)
    sessions_path = directory / "sessions.jsonl"
    if not sessions_path.is_file():
        return _die(f"找不到 {sessions_path}")
    record = _latest_records(sessions_path).get(args.trace_id)
    if record is None:
        return _die(f"找不到会话 {args.trace_id}")
    text = render_casefile(record, _score_for(directory / "scores.json", args.trace_id), args.blind)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    directory = run_dir(args.run_version)
    sessions_path = directory / "sessions.jsonl"
    if not sessions_path.is_file():
        return _die(f"找不到 {sessions_path}")
    record = _latest_records(sessions_path).get(args.trace_id)
    if record is None:
        return _die(f"找不到会话 {args.trace_id}")
    out = args.out_dir or (directory / "reports" / args.trace_id)
    print(build_report(record, out))
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    blocked = _holdout_block(args.split, args.unseal)
    if blocked:
        return _die(blocked)
    directory = run_dir(args.run_version)
    try:
        all_scores = _load_score_file(directory / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到 {exc}")
    scores = _filter_scores(all_scores, args.split)
    if not scores:
        return _die(f"{args.split} 下没有评分，无法校准")
    payload: dict[str, Any] = {"split": args.split, "rule_vs_judge": rule_vs_judge(scores)}
    agreement = None
    secondary_path = directory / "scores_secondary.json"
    if secondary_path.is_file():
        sec_scores = _filter_scores(load_scores(secondary_path), args.split)
        agreement = judge_agreement(scores, sec_scores)
        payload["judge_agreement"] = agreement
    if args.perturb:
        perturbed = _perturb(directory, scores, args.per_kind, args.db)
        if isinstance(perturbed, int):
            return perturbed
        rates, outcomes = perturbed
        payload["perturbation"] = {"rates": rates, "outcomes": outcomes_as_rows(outcomes)}
    if args.sample_labels:
        priority = agreement["disagreements"] if agreement else ()
        sample_ids = sample_for_labeling(scores, k=10, priority=priority)
        try:
            write_label_template(DEFAULT_LABELS_PATH, sample_ids)
        except FileExistsError as exc:
            write_json(payload, directory / "calibration.json")
            return _die(f"标注文件已有人工标注，拒绝覆盖：{exc}")
        payload["label_sample"] = sample_ids
    if read_labels(DEFAULT_LABELS_PATH):
        payload["human_agreement"] = human_agreement(DEFAULT_LABELS_PATH, all_scores)
    write_json(payload, directory / "calibration.json")
    _print_calibration(payload)
    return 0


def cmd_export_table(args: argparse.Namespace) -> int:
    blocked = _holdout_block(args.split, args.unseal)
    if blocked:
        return _die(blocked)
    versions = [part.strip() for part in args.run_versions.split(",") if part.strip()]
    if not versions:
        return _die("请提供至少一个 --run-versions")
    runs: list[tuple[str, list[TrialScore], dict[str, dict[str, Any]]]] = []
    for ver in versions:
        directory = run_dir(ver)
        try:
            scores = _load_score_file(directory / "scores.json")
        except FileNotFoundError as exc:
            return _die(f"找不到 {exc}")
        sessions_path = directory / "sessions.jsonl"
        if not sessions_path.is_file():
            return _die(f"找不到 {sessions_path}")
        filtered = _filter_scores(scores, args.split)
        runs.append((ver, filtered, _latest_records(sessions_path)))
    count = write_deliverable_csv(runs, args.out)
    print(f"已导出 {count} 行评估结果至 {args.out}")
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    base_dir = run_dir(args.base)
    new_dir = run_dir(args.new)
    try:
        base_scores = _load_score_file(base_dir / "scores.json")
        new_scores = _load_score_file(new_dir / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到评分文件：{exc.filename}")

    splits = ["dev"]
    for sp in ("holdout", "all"):
        if (new_dir / f"compare_vs_{args.base}_{sp}.json").is_file():
            splits.append(sp)

    cal_path = base_dir / "calibration.json"
    if cal_path.is_file():
        cal = json.loads(cal_path.read_text(encoding="utf-8"))
        rvj = cal.get("rule_vs_judge") or {}
        ja = (cal.get("judge_agreement") or {}).get("dimensions") or {}
        pt = (cal.get("perturbation") or {}).get("rates") or {}
        k_parts = [
            f"{k} κ={_fmt(v.get('kappa'))}{'(不可靠)' if v.get('unreliable') else ''}"
            for k, v in ja.items()
        ]
        p_parts = [f"{k}={_fmt(v.get('rate'))}" for k, v in pt.items()]
        print(f"\n◆ 裁判信度校准（{args.base} · {cal.get('split', 'dev')}）")
        print(
            f"  ├─ 规则 vs Judge 一致率={_fmt(rvj.get('agreement'))} (n={rvj.get('n', 0)})"
            + (f"  |  跨家族复评：{' · '.join(k_parts)}" if k_parts else "")
        )
        if p_parts:
            print(f"  └─ 已知方向扰动检出率：{' · '.join(p_parts)}")

    print(f"\n◆ TapPulse 离线评估复评总览（{args.base} → {args.new}）")
    print("-" * 86)
    hdr = (
        f"{'切分':<9} {'试验通过率 (前→后)':<22}"
        f" {'配对均值差 (95% CI)':<25} {'多数决翻转':<11} {'McNemar p':<10} {'判定'}"
    )
    print(hdr)
    print("-" * 86)
    base_df = analysis.to_frame(base_scores)
    new_df = analysis.to_frame(new_scores)
    all_cmp: dict[str, Any] | None = None
    for sp in splits:
        bs = [s for s in _filter_scores(base_scores, sp) if s.s_final is not None]
        ns = [s for s in _filter_scores(new_scores, sp) if s.s_final is not None]
        if not bs or not ns:
            continue
        bp = sum(1 for s in bs if s.passed) / len(bs)
        np_ = sum(1 for s in ns if s.passed) / len(ns)
        cmp_res = paired_compare(base_df, new_df, split=None if sp == "all" else sp)
        if sp == "all" or all_cmp is None:
            all_cmp = cmp_res
        lo, hi = cmp_res["ci95"]
        flips = cmp_res["pass_flips"]
        rate_txt = f"{bp:.1%} → {np_:.1%} ({len(ns)}次)"
        delta_txt = f"{cmp_res['mean_delta']:+.2f} [{lo:+.2f}, {hi:+.2f}]"
        flip_txt = f"-{flips['pass_to_fail']} / +{flips['fail_to_pass']}"
        p_txt = f"{flips['mcnemar_p']:.4f}"
        print(
            f"{sp:<9} {rate_txt:<22} {delta_txt:<25}"
            f" {flip_txt:<11} {p_txt:<10} {cmp_res['verdict']}"
        )
    print("-" * 86)

    if all_cmp is not None and len(all_cmp["per_case"]) > 0:
        pc = all_cmp["per_case"].sort_values("delta", ascending=False)
        top_up = [
            f"{r['case_id']}({r['s_final_mean_base']:.0f}→{r['s_final_mean_new']:.0f})"
            for _, r in pc.head(5).iterrows()
            if float(r["delta"]) > 5.0
        ]
        top_down = [
            f"{r['case_id']}({r['s_final_mean_base']:.0f}→{r['s_final_mean_new']:.0f})"
            for _, r in pc.tail(2).iterrows()
            if float(r["delta"]) < -5.0
        ]
        if top_up:
            print(f"  ▲ 显著改善用例：{' · '.join(top_up)}")
        if top_down:
            print(f"  ▼ 回退披露用例：{' · '.join(top_down)}")
    return 0


def _verify_run_fingerprint(
    sessions_path: Path, manifest: dict[str, Any], db_path: Path
) -> str | None:
    records = read_sessions(sessions_path)
    session_fps = {
        fp
        for rec in records
        for fp in ((rec.get("run_config") or {}).get("data_fingerprint"),)
        if isinstance(fp, str) and fp
    }
    if len(session_fps) > 1:
        return f"{sessions_path} 内混有多个不同的数据指纹：{sorted(x[:12] for x in session_fps)}"
    manifest_fp = (manifest.get("run_config") or {}).get("data_fingerprint")
    if (
        isinstance(manifest_fp, str)
        and manifest_fp
        and session_fps
        and session_fps != {manifest_fp}
    ):
        only = next(iter(session_fps))
        return f"sessions.jsonl 指纹 {only[:12]} 与 run_manifest {manifest_fp[:12]} 不一致"
    current_fp = data_fingerprint(db_path)
    if not current_fp:
        return None
    if isinstance(manifest_fp, str) and manifest_fp and manifest_fp != current_fp:
        return (
            f"数据指纹不匹配：run_manifest 为 {manifest_fp[:12]}，"
            f"当前数据库为 {current_fp[:12]}；拒绝跨库混评"
        )
    if session_fps and session_fps != {current_fp}:
        only = next(iter(session_fps))
        return (
            f"数据指纹不匹配：sessions.jsonl 为 {only[:12]}，"
            f"当前数据库为 {current_fp[:12]}；拒绝跨库混评"
        )
    return None


def _perturb(
    directory: Path, scores: list[TrialScore], per_kind: int, db_path: Path = DEFAULT_DB_PATH
) -> tuple[dict[str, Any], list[Any]] | int:
    try:
        settings = load_settings()
    except ValueError as exc:
        return _die(f"配置错误：{exc}")
    if settings.judge is None:
        return _die("配置错误：扰动复评需要 JUDGE 端点（JUDGE_MODEL）")
    sessions_path = directory / "sessions.jsonl"
    if not sessions_path.is_file():
        return _die(f"找不到 {sessions_path}")
    manifest_path = directory / "run_manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    fp_err = _verify_run_fingerprint(sessions_path, manifest, db_path)
    if fp_err:
        return _die(fp_err)
    by_trace = _latest_records(sessions_path)
    missing = [score.trace_id for score in scores if score.trace_id not in by_trace]
    if missing:
        return _die(f"sessions.jsonl 缺少 {missing[0]}")
    cases = {case.case_id: case for case in load_cases()}
    unknown = [score.case_id for score in scores if score.case_id not in cases]
    if unknown:
        return _die(f"未知用例：{unknown[0]}")
    golden = compute_golden(list(cases.values()), db_path=db_path)
    trials = [
        Trial(by_trace[score.trace_id], score, cases[score.case_id], golden[score.case_id])
        for score in scores
    ]
    judge = JudgeRunner(
        OpenAIChat(settings.judge, temperature=0.0),
        directory / "judge_calls_perturb.jsonl",
    )
    outcomes = run_perturbation(trials, judge, per_kind=per_kind)
    return detection_rates(outcomes), outcomes


def _select_cases(split: str, case_ids: str | None) -> list[EvalCase]:
    chosen = load_cases()
    if split != "all":
        chosen = [case for case in chosen if case.split == split]
    if case_ids:
        wanted = [part.strip() for part in case_ids.split(",") if part.strip()]
        known = {case.case_id for case in chosen}
        missing = [case_id for case_id in wanted if case_id not in known]
        if missing:
            raise ValueError("未知用例：" + ", ".join(missing))
        keep = set(wanted)
        chosen = [case for case in chosen if case.case_id in keep]
    if not chosen:
        raise ValueError("没有匹配的用例")
    return chosen


def _holdout_block(split: str, unseal: bool) -> str | None:
    if split in {"holdout", "all"} and not unseal:
        return (
            "holdout 在改动确定前封存，不能分析 holdout 或 all。改动确定后加 --unseal 再看封存集。"
        )
    return None


def _filter_scores(scores: list[TrialScore], split: str) -> list[TrialScore]:
    if split == "all":
        return list(scores)
    return [score for score in scores if score.split == split]


def _latest_records(path: Path) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for record in read_sessions(path):
        found[str(record["trace_id"])] = record
    return found


def _load_score_file(path: Path) -> list[TrialScore]:
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return load_scores(path)


def _score_for(path: Path, trace_id: str) -> TrialScore | None:
    if not path.is_file():
        return None
    found: TrialScore | None = None
    for score in load_scores(path):
        if score.trace_id == trace_id:
            found = score
    return found


def _print_analysis(result: dict[str, Any], scores: list[TrialScore]) -> None:
    scored = [score for score in scores if score.s_final is not None]
    n = len(scored)
    k = sum(1 for score in scored if score.passed)
    if n == 0:
        rate = "无已评分试验"
    else:
        low, high = analysis.wilson(k, n)
        rate = f"{k / n:.1%}（Wilson 95% [{low:.1%}, {high:.1%}]）"
    print(
        f"试验 {result['n_trials']}，已评分 {result['n_scored']}，"
        f"通过率 {rate}，η² 最大切面 {_top_eta(result)}"
    )
    slices = result.get("slices")
    if slices is not None and len(slices) > 0:
        tb = slices[slices["slice"] == "tool_bucket"]
        if len(tb) > 0:
            parts = [
                f"{r['group']}步={float(r['pass_rate']):.1%}"
                f"(n={int(r['n_trials'])},中位{float(r['s_final_median']):.0f})"
                for _, r in tb.iterrows()
            ]
            print(f"  ├─ 工具步数分层：{' · '.join(parts)}")
    fb = result.get("failure_breakdown")
    if fb is not None and "All" in fb.columns and len(fb) > 1:
        f_parts = [
            f"{idx}={int(row['All'])}"
            for idx, row in fb.iterrows()
            if str(idx) != "All" and int(row["All"]) > 0
        ]
        if f_parts:
            print(f"  └─ 失败主因分布：{' · '.join(f_parts)}")


def _top_eta(result: dict[str, Any]) -> str:
    eta = result["eta_squared"]
    if len(eta) == 0:
        return "无"
    row = eta.iloc[0]
    try:
        number = float(row["eta_squared"])
    except (TypeError, ValueError):
        return "无"
    if math.isnan(number):
        return "无"
    return f"{row['slice']}={number:.3f}"


def _print_compare(result: dict[str, Any]) -> None:
    low, high = result["ci95"]
    flips = result["pass_flips"]
    print(
        f"结论 {result['verdict']}，均值差 {result['mean_delta']:.2f}"
        f"（95% [{low:.2f}, {high:.2f}]），"
        f"翻转 通过→未通过 {flips['pass_to_fail']}、未通过→通过 {flips['fail_to_pass']}，"
        f"McNemar p={flips['mcnemar_p']:.4f}"
    )


def _print_calibration(payload: dict[str, Any]) -> None:
    rule = payload["rule_vs_judge"]
    print(f"规则 vs Judge：n={rule['n']}，一致率={_fmt(rule.get('agreement'))}")
    unreliable: list[str] = []
    agreement = payload.get("judge_agreement")
    if agreement:
        for name, entry in agreement["dimensions"].items():
            flag = _unreliable_flag(entry, f"跨家族.{name}", unreliable)
            print(f"跨家族 {name}：n={entry['n']}，κ={_fmt(entry.get('kappa'))}{flag}")
    perturbation = payload.get("perturbation")
    if perturbation:
        for kind, entry in perturbation["rates"].items():
            flag = _unreliable_flag(entry, f"扰动.{kind}", unreliable)
            print(f"扰动 {kind}：n={entry['n']}，检出率={_fmt(entry.get('rate'))}{flag}")
    human = payload.get("human_agreement")
    if human:
        pooled = human["pooled"]
        print(f"人工一致（合计）：n={pooled['n']}，κ={_fmt(pooled.get('kappa'))}")
        for name, entry in human["per_field"].items():
            print(f"人工 {name}：n={entry['n']}，κ={_fmt(entry.get('kappa'))}")
    if unreliable:
        print("不可靠维度：" + "、".join(unreliable))
    else:
        print("不可靠维度：无")


def _unreliable_flag(entry: dict[str, Any], name: str, found: list[str]) -> str:
    if not entry.get("unreliable"):
        return ""
    found.append(name)
    return "，不可靠"


def _fmt(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _die(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
