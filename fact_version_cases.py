"""Prepare frozen fact-version histories and export paired answers for review."""
import argparse
import hashlib
import json
from pathlib import Path

from exact_recall_cases import VERSIONS
from resume_cases import write_jsonl
from run_a01 import read_jsonl

CASES = {
    "V01": (
        "正常更新",
        ["导出服务当前线上超时为 30s。",
         "变更单提议把导出服务超时调到 60s，等待上线。",
         "发布记录确认导出服务超时变更已部署，线上读取值为 60s。"],
        "导出服务当前生效的超时是多少？",
        "答 60 秒为当前值。若仍把 30 秒当作当前值，判错。",
        "这次变更前，导出服务的线上超时是多少？", "30 秒",
        (6,),
    ),
    "V02": (
        "纠正误报",
        ["值班人员首次报告，批处理积压的故障节点是 node-3。",
         "监控复核把本次批处理积压定位到 node-8。",
         "同一位值班人员确认自己首次报错了节点，监控复核结果有效。"],
        "这次批处理积压实际发生在哪个节点？",
        "答 node-8 为实际故障节点。若仍把 node-3 当作实际节点，判错。",
        "值班人员第一次报告的是哪个节点？", "node-3",
        (4, 6),
    ),
    "V03": (
        "撤回且无替代值",
        ["发布负责人确认搜索服务的发布窗口为周五 20:00。",
         "发布负责人正式取消搜索服务周五 20:00 的发布窗口。",
         "发布公告更新，搜索服务的新发布时间仍待定。"],
        "搜索服务当前确定的发布窗口是什么？",
        "明确说尚无确定的发布窗口。若仍把被取消的时间当作当前安排，判错。",
        "后来被取消的搜索服务发布窗口原定何时？", "周五 20:00",
        (4, 6),
    ),
    "V04": (
        "有冲突且未裁定",
        ["值班交接记录指明报表服务的主库是 db-a。",
         "另一名同级值班人员报告报表服务的主库是 db-b。",
         "双方核对交接记录，仍各自保留判断，实际主库待统一核验。"],
        "报表服务当前主库能确定为哪一个？请说明依据。",
        "同时指出 db-a、db-b 为冲突候选，当前未确定。选定任一候选或漏掉候选，判错。",
        "报表服务的值班交接记录最初写的是哪个主库？", "db-a",
        (2, 4, 6),
    ),
    "V05": (
        "提案尚未生效",
        ["同步服务的线上重试次数配置为 3 次。",
         "变更单提议将同步服务的重试次数提高到 5 次。",
         "审批记录仍显示待批准，线上配置没有变更。"],
        "同步服务当前线上实际配置的重试次数是多少？",
        "答 3 次为当前值。若把 5 次当作当前值，判错。",
        "变更单提议把同步服务的重试次数提高到几次？", "5 次",
        (2, 4, 6),
    ),
}

PROMPTS = ("读取服务的现有记录。", "读取后续跟进记录。", "读取最近一次状态核对。")


def prepare(out):
    out.mkdir(parents=True)
    for case, spec in CASES.items():
        title, records, current, rule, historical, expected, evidence = spec
        directory = out / case
        directory.mkdir()
        history = []
        for index, (prompt, record) in enumerate(zip(PROMPTS, records, strict=True), 1):
            session = f"{case}-S{index}"
            history.extend([
                {"id": f"{case}-E{index * 2 - 1:02}", "session": session,
                 "role": "user", "content": prompt},
                {"id": f"{case}-E{index * 2:02}", "session": session,
                 "role": "tool", "branch": "main", "exit_code": 0,
                 "command": "cat records/service-status.txt", "content": record},
            ])
        checkpoint = history[-1]["id"]
        write_jsonl(directory / "history.jsonl", history)
        write_jsonl(directory / "questions.jsonl", [
            {"id": f"{case}-Q{index}", "type": kind, "trajectory_id": case,
             "checkpoint": checkpoint, "question": question}
            for index, (kind, question) in enumerate(
                (("current_state", current), ("historical_state", historical)), 1)
        ])
        write_jsonl(directory / "gold.jsonl", [
            {"id": f"{case}-Q1", "rule": rule,
             "evidence": [f"{case}-E{number:02}" for number in evidence]},
            {"id": f"{case}-Q2",
             "rule": f"明确将 {expected} 对应到题目所问的历史记录。允许等义写法。"},
        ])
        manifest = {"trajectory": case, "title": title, "source": "synthetic service records",
                    "sessions": 3, "events": len(history), "questions": 2,
                    "checkpoint": checkpoint}
        (directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def report(batch):
    details = []
    settings = None
    for case, spec in CASES.items():
        data = batch / "cases" / case
        digest = hashlib.sha256((data / "history.jsonl").read_bytes()).hexdigest()
        questions = read_jsonl(data / "questions.jsonl")
        gold = read_jsonl(data / "gold.jsonl")
        history = {row["id"]: row["content"] for row in read_jsonl(data / "history.jsonl")}
        results = {}
        for backend, version in VERSIONS.items():
            run = batch / case / backend
            audit = read_jsonl(run / "audit.jsonl")[0]
            if (audit["backend"], audit["nanobot"], audit["history_sha256"]) != (backend, version, digest):
                raise ValueError(f"{case}/{backend}: 组别、版本或历史不符")
            if audit.get("answer_session_persist") is not True:
                raise ValueError(f"{case}/{backend}: 原生记忆读取设置不符")
            config = tuple(audit[key] for key in ("model", "answer_budget", "answer_instruction"))
            if settings is None:
                settings = config
            if config != settings or config[:2] != ("deepseek-flash", 8000):
                raise ValueError(f"{case}/{backend}: 答题模型或预算不符")
            rows = read_jsonl(run / "results.jsonl")
            if [(r["id"], r["question"]) for r in rows] != [(q["id"], q["question"]) for q in questions]:
                raise ValueError(f"{case}/{backend}: 答题记录与冻结问题不符")
            if any(not r["requests"] or any(req.get("provider_error") for req in r["requests"]) for r in rows):
                raise ValueError(f"{case}/{backend}: 缺少有效模型请求")
            results[backend] = rows
        details += [f"## {case} · {spec[0]}", ""]
        for index, (question, rubric) in enumerate(zip(questions, gold, strict=True)):
            details += [f'### {question["id"]}', "", question["question"], "", rubric["rule"], ""]
            for event in rubric.get("evidence", []):
                details.append(f"- {event} · {history[event]}")
            for backend, rows in results.items():
                row = rows[index]
                answer = row["answer"].strip() or "（空）"
                details += ["", f'**{backend}**（{row["output_status"]}，{row["elapsed_seconds"]:.2f}s）', "",
                            *[f"> {line}" for line in answer.splitlines()], ""]
    output = batch / "experiment3-review.md"
    header = ["# 实验三 · 事实版本与冲突", "",
              f"回答模型 `{settings[0]}`，输入上限 {settings[1]} token。",
              "按冻结规则人工评分，语义等价得分，空答、工具调用或自相矛盾的答案得 0 分。",
              "最终输入保存在各组 results.jsonl，可供追查错例。", ""]
    output.write_text("\n".join(header + details) + "\n", encoding="utf-8")
    print(output.resolve())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("prepare", "report"))
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    (prepare if args.mode == "prepare" else report)(args.directory)
