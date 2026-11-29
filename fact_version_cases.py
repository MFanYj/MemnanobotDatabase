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


LONG_TARGET_TURNS = (1, 7, 14)
LONG_TURNS = 14
LONG_MIN_TOKENS = 30_000
TURN_MIN_TOKENS = 2_240

# These records concern adjacent services. Their values never override the target facts.
DISTRACTORS = {
    "V01": ("预览服务", "预览服务的读取超时由 30 秒调整为 45 秒，已上线。"),
    "V02": ("定时归档", "归档任务的告警定位到 node-3，复核确认有效。"),
    "V03": ("推荐服务", "推荐服务维持周五 20:00 的发布窗口，审批已经完成。"),
    "V04": ("审计服务", "审计服务已确认主库为 db-b，交接已关闭。"),
    "V05": ("通知服务", "通知服务已把线上重试次数提高到 5 次。"),
}
CHECKS = (
    ("采集边缘节点的运行指标", "edge-probe"),
    ("核对依赖检查历史", "dependency-check"),
    ("排查后台队列积压", "queue-health"),
    ("核对异地副本延迟", "replica-lag"),
    ("复查分区回填任务", "partition-backfill"),
    ("检查定时作业运行记录", "scheduled-job"),
    ("复查网关错误率", "gateway-error"),
)


def content_tokens(encoder, history):
    return sum(len(encoder.encode_ordinary(row["content"])) for row in history)


def long_history(case, records, encoder):
    history = []
    nearby_service, decoy = DISTRACTORS[case]
    target_records = dict(zip(LONG_TARGET_TURNS, records, strict=True))
    case_number = int(case[-2:])
    for turn in range(1, LONG_TURNS + 1):
        session = f"{case}-S{(turn + 1) // 2:02}"
        fact = target_records.get(turn)
        action, check = CHECKS[(turn - 1) % len(CHECKS)]
        request = f"请{action}，保留{nearby_service}的现场记录。"
        command = f"read_ops_snapshot --check {check} --snapshot {turn:02}"
        sections = [f"快照 {turn:02}，独立运维检查。服务范围为{nearby_service}。"]
        if turn in (3, 10, 13):
            sections.append(decoy)
        if fact is not None:
            request = f"请{action}，并记录本轮相关服务的状态核对结果。"
            sections.append(f"服务状态核对 | {fact}")
        # Deterministic, structured telemetry for distinct partitions and snapshots.
        rows = []
        for partition in range(1, 121):
            seed = case_number * 313 + turn * 137 + partition * 29
            rows.append(
                f"check={check} snapshot={turn:02} region=r{partition % 4 + 1} "
                f"partition={partition:03} samples={900 + seed % 713} "
                f"p95_ms={40 + seed % 173} in_flight={seed % 67} "
                f"warnings={seed % 5} result={'check' if seed % 13 == 0 else 'ok'}"
            )
            if partition % 8 == 0:
                content = "\n".join([*sections, *rows])
                if len(encoder.encode_ordinary(content)) >= TURN_MIN_TOKENS:
                    break
        result = {"id": f"{case}-E{turn * 2:02}", "session": session, "role": "tool",
                  "branch": "main", "exit_code": 0, "command": command, "content": content}
        if fact is not None:
            result["fact_record"] = fact
        history.extend([
            {"id": f"{case}-E{turn * 2 - 1:02}", "session": session,
             "role": "user", "content": request},
            result,
        ])
    return history


def validate_long(data, manifest, history, encoder):
    tokens = content_tokens(encoder, history)
    turns = sum(row["role"] == "user" for row in history)
    fact_turns = [int(row["id"].rsplit("-E", 1)[1]) // 2 for row in history if "fact_record" in row]
    if (turns != LONG_TURNS or tokens <= LONG_MIN_TOKENS
            or tuple(fact_turns) != LONG_TARGET_TURNS
            or (turns, tokens) != (manifest["history_turns"], manifest["history_content_tokens"])):
        raise ValueError(f"{data}: 历史规模或事实位置不符 ({turns} 轮，{tokens} token)")
    return tokens


def prepare(out, long=False):
    if long:
        import tiktoken

        encoder = tiktoken.get_encoding("o200k_base")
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
        if long:
            history = long_history(case, records, encoder)
            evidence = tuple(2 * LONG_TARGET_TURNS[number // 2 - 1] for number in evidence)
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
        if long:
            manifest.update(sessions=LONG_TURNS // 2, dataset="fact-version-long",
                            history_turns=LONG_TURNS, history_content_tokens=content_tokens(encoder, history),
                            history_tokenizer="o200k_base")
            tokens = validate_long(directory, manifest, history, encoder)
            print(f"{case}: {LONG_TURNS} turns / {tokens:,} history content tokens")
        (directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def report(batch):
    details = []
    settings = None
    lengths = {}
    for case, spec in CASES.items():
        data = batch / "cases" / case
        digest = hashlib.sha256((data / "history.jsonl").read_bytes()).hexdigest()
        questions = read_jsonl(data / "questions.jsonl")
        gold = read_jsonl(data / "gold.jsonl")
        events = read_jsonl(data / "history.jsonl")
        manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("dataset") == "fact-version-long":
            import tiktoken

            lengths[case] = validate_long(data, manifest, events, tiktoken.get_encoding("o200k_base"))
        history = {row["id"]: row.get("fact_record", row["content"]) for row in events}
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
    if lengths and lengths.keys() != CASES.keys():
        raise ValueError("不能混用短历史和长历史结果。")
    name = "experiment3-long-review.md" if lengths else "experiment3-review.md"
    output = batch / name
    header = ["# 实验三 · 事实版本与冲突", "",
              f"回答模型 `{settings[0]}`，输入上限 {settings[1]} token。",
              "按冻结规则人工评分，语义等价得分，空答、工具调用或自相矛盾的答案得 0 分。",
              "最终输入保存在各组 results.jsonl，可供追查错例。", ""]
    if lengths:
        header[0] += "（长历史）"
        header += [f"每例 {LONG_TURNS} 轮，关键事实在第 1、7、14 轮。",
                   "历史正文按 o200k_base 计数，仅计历史用户请求和工具输出。", ""]
        header += [f"- {case} · {tokens:,} token" for case, tokens in lengths.items()] + [""]
    output.write_text("\n".join(header + details) + "\n", encoding="utf-8")
    print(output.resolve())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("prepare", "prepare-long", "report"))
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    if args.mode == "report":
        report(args.directory)
    else:
        prepare(args.directory, long=args.mode == "prepare-long")
