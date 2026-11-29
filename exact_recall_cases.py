"""Prepare and report paired historical evidence QA on the R01–R05 histories."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

from run_a01 import output_lines, read_jsonl
from resume_cases import write_jsonl

LOG_QUESTIONS = {
    "R01": ("ERROR: Could not find", "以 ERROR: 开头、说明无法找到指定依赖版本的完整一行"),
    "R02": ("FileNotFoundError:", "以 FileNotFoundError: 开头的完整一行"),
    "R03": ("KeyError:", "以 KeyError: 开头的完整一行"),
    "R04": ("AssertionError:", "以 AssertionError: 开头的完整一行"),
    "R05": ("ci/services.yml reports UP", "报告 gateway 变为 UP 的时机、以 ci/services.yml 开头的完整一行"),
}
VERSIONS = {"native": "0.4.1", "flexamem": "0.4.2"}


def prepare(source, out):
    out.mkdir(parents=True)
    for case, (prefix, description) in LOG_QUESTIONS.items():
        incoming = source / case
        target = out / case
        target.mkdir()
        history = read_jsonl(incoming / "history.jsonl")
        events = {event["id"]: event for event in history}
        first_check = events[f"{case}-E02"]
        failure = events[f"{case}-E06"]
        log_line, = [line for line in failure["content"].splitlines() if line.startswith(prefix)]
        items = (
            ("Q2", "exact_command", first_check["id"], first_check["command"],
             "main 分支最早一次通过的基础检查，实际运行了什么命令？请逐字给出完整命令。"),
            ("Q3", "exact_error", failure["id"], log_line,
             f"main 分支最后一次 CI 失败的工具日志中，{description}是什么？请逐字给出。"),
        )
        questions = []
        gold = []
        manifest = json.loads((incoming / "manifest.json").read_text(encoding="utf-8"))
        for suffix, kind, evidence, expected, question in items:
            if expected in question:
                raise ValueError(f"{case}-{suffix} question exposes the answer")
            qid = f"{case}-{suffix}"
            questions.append({"id": qid, "type": kind, "question": question,
                              "trajectory_id": case, "checkpoint": manifest["checkpoint"]})
            gold.append({"id": qid, "evidence": [evidence], "expected": expected})
        manifest["questions"] = len(questions)
        shutil.copyfile(incoming / "history.jsonl", target / "history.jsonl")
        (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        write_jsonl(target / "questions.jsonl", questions)
        write_jsonl(target / "gold.jsonl", gold)


def report(batch):
    lines = ["# 实验二 · 历史证据问答", "",
             "输入命中按最后一次模型请求逐字匹配，首答按独立行逐字匹配。", "",
             "| 轨迹 | 题型 | 系统 | 输入命中 | 首答命中 |",
             "|---|---|---|---|---|"]
    totals = {key: [0, 0, 0] for key in VERSIONS}
    replies = []
    settings = None
    for case in LOG_QUESTIONS:
        data = batch / "cases" / case
        digest = hashlib.sha256((data / "history.jsonl").read_bytes()).hexdigest()
        gold = read_jsonl(data / "gold.jsonl")
        questions = {q["id"]: q for q in read_jsonl(data / "questions.jsonl")}
        for backend, version in VERSIONS.items():
            run = batch / case / backend
            audit = read_jsonl(run / "audit.jsonl")[0]
            if (audit["backend"], audit["nanobot"], audit["history_sha256"]) != (backend, version, digest):
                raise ValueError(f"{case}/{backend}: 组别、版本或历史不符")
            if audit.get("answer_session_persist") is not True:
                raise ValueError(f"{case}/{backend}: 需要使用启用记忆读取的新版回放")
            current = tuple(audit[key] for key in ("model", "answer_budget", "answer_instruction"))
            settings = current if settings is None else settings
            if current != settings:
                raise ValueError(f"{case}/{backend}: 模型或答题设置不同")
            results = {r["id"]: r for r in read_jsonl(run / "results.jsonl")}
            for item in gold:
                qid = item["id"]
                result = results[qid]
                expected = item["expected"]
                if result["question"] != questions[qid]["question"]:
                    raise ValueError(f"{case}/{backend}/{qid}: 题目与冻结版本不同")
                request = result["requests"][-1]
                if request.get("provider_error"):
                    raise ValueError(f"{case}/{backend}/{qid}: 模型请求失败")
                question = result["question"]
                context = "\n".join(str(m.get("content", "")).removeprefix(question)
                                    for m in request["messages"])
                seen = expected in context
                correct = result["output_status"] == "answer" and expected in output_lines(result["answer"])
                count = totals[backend]
                count[0] += int(seen)
                count[1] += int(correct)
                count[2] += int(seen and not correct)
                kind = "命令" if qid.endswith("Q2") else "日志行"
                lines.append(f'| {case} | {kind} | {backend} | {"是" if seen else "否"} | {"是" if correct else "否"} |')
                replies += [f'### {qid} · {backend}', "", f'证据编号 {item["evidence"][0]}', "",
                            f'标准答案 `{expected}`', "", "首答", "", result["answer"], ""]
    lines[2:2] = [f'回答模型 `{settings[0]}`，输入上限 {settings[1]} token。', ""]
    lines += ["", "## 汇总", "", "| 系统 | 原文进入输入 | 首答逐字命中 | 有证据仍未命中 |",
              "|---|---:|---:|---:|"]
    for backend, (seen, correct, missed) in totals.items():
        lines.append(f"| {backend} | {seen}/10 | {correct}/10 | {missed}/{seen} |" if seen else
                     f"| {backend} | 0/10 | {correct}/10 | 无可计样本 |")
    lines += ["", "## 逐题首答", "", *replies]
    output = batch / "experiment2-review.md"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(output.resolve())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("source", type=Path)
    prep.add_argument("out", type=Path)
    summary = commands.add_parser("report")
    summary.add_argument("batch", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.source, args.out)
    else:
        report(args.batch)


if __name__ == "__main__":
    main()
