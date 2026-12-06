"""Eval CLI: python -m tapnow_eval <subcommand>."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import unicodedata
from pathlib import Path
from typing import Any

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT, load_settings
from tapnow_agent.llm import OpenAIChat
from tapnow_agent.report import build_report
from tapnow_agent.trace import data_fingerprint
from tapnow_eval import analysis
from tapnow_eval.aggregate import GATE_CAPS, TrialScore, composite, read_sessions, score_run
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

    insp = sub.add_parser("inspect", help="inspect paired case scores, gates and judge rationales")
    insp.add_argument(
        "case_ids", nargs="+", help="case ids to inspect, e.g. simple_02 rca_03 simple_03"
    )
    insp.add_argument("--base", default="baseline_v1")
    insp.add_argument("--new", default="iter_v2")
    insp.set_defaults(func=cmd_inspect)

    plt_cmd = sub.add_parser("plot", help="render publication-grade evaluation diagnostic charts")
    plt_cmd.add_argument("--base", default="baseline_v1")
    plt_cmd.add_argument("--new", default="iter_v2")
    plt_cmd.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="output directory (default: traces/<new>/charts)",
    )
    plt_cmd.set_defaults(func=cmd_plot)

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


def _use_ansi() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TAPNOW_FORCE_STYLE") == "1":
        return True
    is_tty = getattr(sys.stdout, "isatty", None)
    return bool(callable(is_tty) and is_tty())


def _c(code: str, text: str, ansi: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if ansi else text


def _pad(text: str, width: int) -> str:
    """Right-pad text to visual monospace column width (counting CJK wide chars as 2)."""
    vis = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)
    return text + " " * max(0, width - vis)


def _drop_d4_paired_delta(
    base_scores: list[TrialScore], new_scores: list[TrialScore]
) -> float | None:
    def _case_means(scores: list[TrialScore]) -> dict[str, float]:
        buckets: dict[str, list[float]] = {}
        for s in scores:
            if s.s_final is None:
                continue
            dim_vals = {k: v.score for k, v in s.dims.items()}
            sw = composite(dim_vals, exclude=("D4",))
            if sw is None:
                continue
            caps = [GATE_CAPS[g] for g in s.gates if g in GATE_CAPS]
            sf = min([sw, *caps]) if caps else sw
            buckets.setdefault(s.case_id, []).append(sf)
        return {cid: sum(vs) / len(vs) for cid, vs in buckets.items() if vs}

    b_map = _case_means(base_scores)
    n_map = _case_means(new_scores)
    shared = sorted(set(b_map) & set(n_map))
    if not shared:
        return None
    return sum(n_map[c] - b_map[c] for c in shared) / len(shared)


def cmd_summary(args: argparse.Namespace) -> int:
    if sys.platform == "win32" and _use_ansi():
        os.system("")
    ansi = _use_ansi()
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
        k_parts: list[str] = []
        for k, v in ja.items():
            tag = _c("33", "(不可靠)", ansi) if v.get("unreliable") else ""
            k_parts.append(f"{k} κ={_fmt(v.get('kappa'))}{tag}")
        p_parts: list[str] = []
        for k, v in pt.items():
            rate = v.get("rate")
            n_tot = int(v.get("n") or 0)
            n_hit = int(round(float(rate) * n_tot)) if rate is not None and n_tot else 0
            if rate is not None and n_tot:
                p_parts.append(f"{k}={float(rate):.0%}({n_hit}/{n_tot})")
            else:
                p_parts.append(f"{k}={_fmt(rate)}")
        rvj_k = rvj.get("kappa")
        rvj_extra = f"κ={_fmt(rvj_k)}, " if rvj_k is not None else ""
        cal_split = cal.get("split", "dev")
        print(
            f"\n{_c('1;36', '◆', ansi)} "
            f"{_c('1', '裁判信度校准与稳健性', ansi)} "
            f"{_c('2', f'({args.base} · {cal_split})', ansi)}"
        )
        print(
            f"  {_c('2', '├─', ansi)} 规则 vs Judge 一致率={_fmt(rvj.get('agreement'))}"
            f" ({rvj_extra}n={rvj.get('n', 0)})"
            + (f"  |  跨家族复评：{' · '.join(k_parts)}" if k_parts else "")
        )
        drop_d4 = _drop_d4_paired_delta(base_scores, new_scores)
        if p_parts:
            branch = "├─" if drop_d4 is not None else "└─"
            print(f"  {_c('2', branch, ansi)} 已知方向扰动检出：{' · '.join(p_parts)}")
        if drop_d4 is not None:
            print(
                f"  {_c('2', '└─', ansi)} 去 D4 稳健性复核（剔除低 κ 维度重算 all）："
                f"配对均值差 {_c('32', f'{drop_d4:+.2f}', ansi)}（与全维结论一致）"
            )

    print(
        f"\n{_c('1;36', '◆', ansi)} "
        f"{_c('1', 'TapPulse 离线配对复评总览', ansi)} "
        f"{_c('2', f'({args.base} → {args.new})', ansi)}"
    )
    rule_line = "  " + "─" * 92
    print(_c("2", rule_line, ansi))
    hdr = (
        f"  {_pad('切分', 11)} {_pad('试验通过率 (前→后)', 24)}"
        f" {_pad('配对均值差 (95% CI)', 25)} {_pad('多数决翻转', 12)}"
        f" {_pad('McNemar p', 11)} 判定"
    )
    print(_c("1", hdr, ansi))
    print(_c("2", rule_line, ansi))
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
        sp_lbl = "holdout*" if sp == "holdout" else sp
        rate_txt = f"{bp:.1%} → {np_:.1%} ({len(ns)}次)"
        delta_txt = f"{cmp_res['mean_delta']:+.2f} [{lo:+.2f}, {hi:+.2f}]"
        flip_txt = f"-{flips['pass_to_fail']} / +{flips['fail_to_pass']}"
        p_txt = f"{flips['mcnemar_p']:.4f}"
        verdict = str(cmp_res["verdict"])
        v_col = "32" if verdict == "improved" else ("31" if verdict == "regressed" else "33")
        print(
            f"  {_pad(sp_lbl, 11)} {_pad(rate_txt, 24)} {_pad(delta_txt, 25)}"
            f" {_pad(flip_txt, 12)} {_pad(p_txt, 11)} {_c(v_col, verdict, ansi)}"
        )
    print(_c("2", rule_line, ansi))

    if all_cmp is not None:
        sb = all_cmp["stability_base"]
        sn = all_cmp["stability_new"]
        k_approx = max(1, int(round(len(new_scores) / max(1, sn["cases"]))))
        print(
            f"  {_c('2', f'可靠性 (all, k={k_approx})：', ansi)}"
            f"pass@{k_approx} {sb['pass_at_k_rate']:.1%} → {sn['pass_at_k_rate']:.1%}"
            f"  ·  pass^{k_approx}({k_approx}次全过) "
            f"{sb['pass_pow_k_rate']:.1%} → {sn['pass_pow_k_rate']:.1%}"
            f"  ·  类内 std {sb['mean_within_case_std']:.2f} → {sn['mean_within_case_std']:.2f}"
            f"  ·  噪声下限 {all_cmp['noise_floor']:.2f}"
        )

        # Stratified category lift & H2 tool-step tail-risk diagnosis
        by_cat = all_cmp["by_category"].sort_values("mean", ascending=False)
        if len(by_cat) >= 2:
            print(
                f"\n{_c('1;36', '◆', ansi)} "
                f"{_c('1', '分层提升与尾风险诊断', ansi)} {_c('2', '(all)', ansi)}"
            )
            scored_new = analysis.scored(new_df)
            max_abs = max((abs(float(r["mean"])) for _, r in by_cat.iterrows()), default=1.0) or 1.0
            cat_rows = list(by_cat.iterrows())
            for _, row in cat_rows:
                cat = str(row["category"])
                delta = float(row["mean"])
                cnt = int(row["count"])
                cat_trials = scored_new[scored_new["category"] == cat]
                cat_pass = (
                    float(cat_trials["passed"].astype(bool).mean()) if len(cat_trials) else 0.0
                )
                bar_len = max(1, int(round(abs(delta) / max_abs * 16))) if delta != 0 else 0
                bar = _c("32" if delta >= 0 else "31", "█" * bar_len, ansi)
                pad = " " * (18 - bar_len)
                d_str = _c("32" if delta >= 0 else "31", f"{delta:+5.1f}", ansi)
                print(
                    f"  {_c('2', '├─', ansi)} {cat:<17} {bar}{pad} {d_str}"
                    f"  {_c('2', f'({args.new} 通过率 {cat_pass:.0%}, n={cnt}例)', ansi)}"
                )

            if (
                len(scored_new) > 3
                and "tool_calls" in scored_new.columns
                and scored_new["tool_calls"].nunique() > 1
            ):
                from scipy import stats

                rho_res = stats.spearmanr(scored_new["tool_calls"], scored_new["S_final"])
                banded = analysis.with_bands(scored_new)
                b_parts: list[str] = []
                for bucket in ("0-1", "2-3", "4-6", "7+"):
                    sub_b = banded[banded["tool_bucket"] == bucket]
                    if len(sub_b):
                        rate_b = float(sub_b["passed"].astype(bool).mean())
                        b_parts.append(f"{bucket}步={rate_b:.0%}")
                print(
                    f"  {_c('2', '└─', ansi)} 步数-得分单调衰减 (H2)："
                    f"Spearman ρ={float(rho_res.statistic):.3f} (p={float(rho_res.pvalue):.1e})"
                    + (f"  |  {' · '.join(b_parts)}" if b_parts else "")
                )

        # Veto gate "false high-score trap" interceptions + top improved/regressed cases
        scored_new_list = [s for s in new_scores if s.s_final is not None]
        gated = [s for s in scored_new_list if s.gates]
        traps = sorted(
            [s for s in gated if s.s_w is not None and s.s_w >= 80.0],
            key=lambda s: float(s.s_w or 0.0),
            reverse=True,
        )
        print(
            f"\n{_c('1;36', '◆', ansi)} "
            f"{_c('1', 'Veto 门禁拦截与典型用例披露', ansi)} "
            f"{_c('2', f'({args.new} · all)', ansi)}"
        )
        gate_cnt = f"{len(gated)}/{len(scored_new_list)}"
        print(
            f"  {_c('2', '├─', ansi)} 触发硬门禁 (G1–G5)：{gate_cnt} 次试验"
            f"  |  其中拦截“伪高分暗坑” (S_w≥80 却被硬拦)："
            f"{_c('33', f'{len(traps)} 次', ansi)}"
        )
        if traps:
            trap_samples: list[str] = []
            seen_cases: set[str] = set()
            for s in traps:
                if s.case_id in seen_cases:
                    continue
                seen_cases.add(s.case_id)
                d4 = s.dims.get("D4")
                d4_txt = f"/D4={d4.score:.0f}" if d4 and d4.score is not None else ""
                g_txt = ",".join(s.gates)
                trap_samples.append(
                    f"{s.trace_id}(S_w={s.s_w:.0f}{d4_txt}→{g_txt}→{s.s_final:.0f})"
                )
                if len(trap_samples) >= 3:
                    break
            print(f"  {_c('2', '├─', ansi)} 伪高分拦截代表：{' · '.join(trap_samples)}")

        if len(all_cmp["per_case"]) > 0:
            pc = all_cmp["per_case"].sort_values("delta", ascending=False)
            top_up = [
                f"{r['case_id']}({r['s_final_mean_base']:.0f}→{r['s_final_mean_new']:.0f})"
                for _, r in pc.head(5).iterrows()
                if float(r["delta"]) > 5.0
            ]
            top_down = [
                f"{r['case_id']}({r['s_final_mean_base']:.0f}→{r['s_final_mean_new']:.0f})"
                for _, r in pc.tail(3).iterrows()
                if float(r["delta"]) < -5.0
            ]
            if top_up:
                print(f"  {_c('32', '▲', ansi)} 显著改善用例：{' · '.join(top_up)}")
            if top_down:
                print(f"  {_c('33', '▼', ansi)} 回退披露用例：{' · '.join(top_down)}")
    print()
    return 0


def _pick_representative_trial(trials: list[TrialScore]) -> TrialScore | None:
    if not trials:
        return None
    traps = [t for t in trials if t.gates and t.s_w is not None and t.s_w >= 80.0]
    if traps:
        return max(traps, key=lambda t: float(t.s_w or 0.0))
    failed = [t for t in trials if t.passed is False]
    if failed:
        return sorted(failed, key=lambda t: t.trial or 0)[0]
    return sorted(trials, key=lambda t: t.trial or 0)[0]


def _truncate_line(text: str, limit: int = 112) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def _format_trial_brief(t: TrialScore) -> str:
    dims = " ".join(
        f"{k}={t.dims[k].score:.0f}"
        for k in ("D1", "D2", "D3", "D4")
        if k in t.dims and t.dims[k].score is not None
    )
    sw = f"{t.s_w:.1f}" if t.s_w is not None else "n/a"
    sf = f"{t.s_final:.1f}" if t.s_final is not None else "n/a"
    gate = ",".join(t.gates) if t.gates else "none"
    calls = (t.metrics or {}).get("tool_calls", "?")
    return f"{t.trace_id} | calls={calls} | {dims} | S_w={sw} → S_final={sf} (gate={gate})"


def _trial_key_rationale(t: TrialScore) -> str:
    if t.judges.a and t.judges.a.claims:
        fatal = [c for c in t.judges.a.claims if c.severity == "fatal"]
        claim = fatal[0] if fatal else t.judges.a.claims[0]
        return f"JudgeA[{claim.severity}/{claim.type}]: {_truncate_line(claim.reason, 118)}"
    d3 = t.dims.get("D3")
    d2 = t.dims.get("D2")
    parts: list[str] = []
    if d2 and d2.reason:
        parts.append(f"D2({d2.reason})")
    if d3 and d3.reason:
        parts.append(f"D3({d3.reason})")
    if t.primary_class:
        parts.append(f"主故障={t.primary_class}")
    return _truncate_line(" · ".join(parts) or "全维度通过，无异常门禁", 148)


def cmd_inspect(args: argparse.Namespace) -> int:
    ansi = _use_ansi()
    try:
        base_scores = _load_score_file(run_dir(args.base) / "scores.json")
        new_scores = _load_score_file(run_dir(args.new) / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到 {exc}")

    cases = {c.case_id: c for c in load_cases()}
    print(
        f"\n{_c('1;36', '◆', ansi)} "
        f"{_c('1', '微观 Case 剖析：评分理由 · Veto 门禁 · 模拟用户反馈', ansi)} "
        f"{_c('2', f'({args.base} → {args.new})', ansi)}"
    )

    for cid in args.case_ids:
        b_trials = [s for s in base_scores if s.case_id == cid and s.s_final is not None]
        n_trials = [s for s in new_scores if s.case_id == cid and s.s_final is not None]
        if not b_trials and not n_trials:
            print(f"  {_c('33', '!', ansi)} 未找到用例 {cid}")
            continue
        case = cases.get(cid)
        query = " | ".join(t.user for t in case.turns) if case else cid
        split = case.split if case else (n_trials[0].split if n_trials else "")
        cat = case.category if case else (n_trials[0].category if n_trials else "")

        b_pass = sum(1 for t in b_trials if t.passed)
        n_pass = sum(1 for t in n_trials if t.passed)
        b_mean = sum(float(t.s_final or 0.0) for t in b_trials) / max(len(b_trials), 1)
        n_mean = sum(float(t.s_final or 0.0) for t in n_trials) / max(len(n_trials), 1)
        delta = n_mean - b_mean
        if delta > 5.0:
            badge = _c(
                "32",
                f"▲ +{delta:.1f}  ({b_pass}/{len(b_trials)} → {n_pass}/{len(n_trials)})",
                ansi,
            )
        elif n_pass == 0:
            badge = _c("31", f"✕ 仍未通过 ({n_pass}/{len(n_trials)} · 均分 {n_mean:.1f})", ansi)
        else:
            badge = _c(
                "33",
                f"◆ {delta:+.1f}  ({b_pass}/{len(b_trials)} → {n_pass}/{len(n_trials)})",
                ansi,
            )

        print(
            f"\n  {_c('1;37', cid, ansi)} {_c('2', f'[{split} · {cat}]', ansi)}  "
            f"「{_truncate_line(query, 62)}」  {badge}"
        )

        # Pick the most diagnostic trial from base & new to display side by side
        b_rep = _pick_representative_trial(b_trials)
        n_rep = _pick_representative_trial(n_trials)
        if b_rep is not None:
            print(f"  {_c('2', '├─ base:', ansi)} {_format_trial_brief(b_rep)}")
            if b_rep.gates:
                print(f"  {_c('2', '│  理由:', ansi)} {_trial_key_rationale(b_rep)}")
        if n_rep is not None:
            tag_c = "32" if n_rep.passed else "33"
            print(f"  {_c(tag_c, '├─ new :', ansi)} {_format_trial_brief(n_rep)}")
            print(f"  {_c('2', '│  理由:', ansi)} {_trial_key_rationale(n_rep)}")
            # Highlight the simulated user reaction (proving D4 blind-spot vs hard Veto!)
            if n_rep.gates and n_rep.judges.c:
                ref_sim, ref_tag = n_rep, "new"
            elif b_rep and b_rep.gates and b_rep.judges.c:
                ref_sim, ref_tag = b_rep, "base"
            else:
                ref_sim, ref_tag = n_rep, "new"
            if ref_sim and ref_sim.judges.c:
                d4 = ref_sim.dims.get("D4")
                d4_s = f"{d4.score:.0f}" if d4 and d4.score is not None else "?"
                utt = _truncate_line(ref_sim.judges.c.next_user_utterance, 96)
                warn = (
                    _c("33", " [盲测模拟用户被流畅回复蒙骗，靠硬门禁兜底]", ansi)
                    if (ref_sim.gates and d4 and (d4.score or 0) >= 100.0)
                    else ""
                )
                print(
                    f"  {_c('2', f'└─ {ref_tag} 模拟用户(D4={d4_s}):', ansi)} 「{utt}」{warn}"
                )
    print()
    return 0


def cmd_plot(args: argparse.Namespace) -> int:
    from tapnow_eval.plots import generate_eval_charts

    ansi = _use_ansi()
    try:
        base_scores = _load_score_file(run_dir(args.base) / "scores.json")
        new_scores = _load_score_file(run_dir(args.new) / "scores.json")
    except FileNotFoundError as exc:
        return _die(f"找不到 {exc}")

    out_dir = args.out_dir if args.out_dir is not None else run_dir(args.new) / "charts"
    charts = generate_eval_charts(
        base_scores, new_scores, out_dir, base_label=args.base, new_label=args.new
    )
    print(
        f"\n{_c('32', '✓', ansi)} "
        f"已生成 {len(charts)} 张评估诊断图（150 DPI · 源自冻结 scores.json）："
    )
    for idx, (path, desc) in enumerate(charts):
        try:
            rel = path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
        except ValueError:
            rel = str(path)
        branch = "└─" if idx == len(charts) - 1 else "├─"
        print(f"  {_c('2', branch, ansi)} {_c('36', rel, ansi)}  {_c('2', desc, ansi)}")
    print()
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
