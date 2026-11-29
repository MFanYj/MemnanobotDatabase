"""Export the five paired task-resumption runs for human scoring."""
import argparse
import hashlib
import json
from pathlib import Path

VERSIONS = {"native": "0.4.1", "flexamem": "0.4.2"}
MATCH_FIELDS = ("model", "answer_budget", "answer_instruction")


def read_jsonl(path):
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def append_run(lines, backend, audit, result, fields):
    request = result["requests"][-1]
    messages = request["messages"]
    # FlexAMem appends retrieved evidence to the current user message.
    # Remove the known question only, retaining the attached evidence.
    question = result["question"]
    context_parts = []
    for message in messages:
        content = message.get("content", "")
        if message.get("role") == "user" and isinstance(content, str):
            content = content.removeprefix(question)
        context_parts.append(str(content))
    context = "\n".join(context_parts)
    observed = [field for field in fields if field in context]
    missing = [field for field in fields if field not in context]
    stats = (
        f'- 回答状态 {result["output_status"]}。耗时 {result["elapsed_seconds"]:.2f} 秒。'
        f' 最后一次请求输入 token {request.get("provider_input_tokens", "未记录")}。'
    )
    lines += [
        f'### {backend} · nanobot {audit["nanobot"]}',
        "",
        f'- 模块路径 `{audit.get("nanobot_source", "未记录")}`',
        stats,
        f'- 回答上下文逐字命中 {len(observed)}/{len(fields)}：' + ("、".join(observed) or "无"),
        "- 未逐字匹配：" + ("、".join(missing) or "无"),
        "",
        "首答",
        "",
        result["answer"] or "（空）",
        "",
    ]


def build_report(batch, native_dir):
    lines = [
        "# 实验一 · 跨会话任务续接评分材料", "",
        "证据列是大小写敏感的逐字匹配。未匹配的字段可能以改写形式出现。"
        "失败识别和第一步由人工按首答评分。",
        "",
    ]
    settings = None
    for number in range(1, 6):
        case = f"R{number:02}"
        data = batch / "cases" / case
        manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
        (gold,) = read_jsonl(data / "gold.jsonl")
        digest = hashlib.sha256((data / "history.jsonl").read_bytes()).hexdigest()
        fields = gold["required_facts"]
        lines += [
            f'## {case} · {manifest["title"]}', "",
            "- 失败字段：" + "、".join(fields),
            "- 可接受的第一步：" + " / ".join(gold["acceptable_next"]),
            "",
        ]
        for backend, expected_version in VERSIONS.items():
            directory = batch / case / (native_dir if backend == "native" else backend)
            audit = read_jsonl(directory / "audit.jsonl")[0]
            (result,) = read_jsonl(directory / "results.jsonl")
            if backend == "native" and audit.get("answer_session_persist") is not True:
                raise ValueError(f"{case}/{backend} 须使用已开启记忆读取的修正版重跑")
            correct_group = audit["backend"] == backend and audit["nanobot"] == expected_version
            if not correct_group or audit["history_sha256"] != digest or result["id"] != gold["id"]:
                raise ValueError(f"{case}/{backend} 组别、历史或题目与实验设置不一致")
            config = tuple(audit[name] for name in MATCH_FIELDS)
            if settings is None:
                settings = config
                lines[2:2] = [f"回答模型 `{config[0]}`，输入上限 {config[1]} token。", ""]
            if config != settings:
                raise ValueError(f"{case}/{backend} 模型、预算或答题指令不同")
            append_run(lines, backend, audit, result, fields)
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--native-dir", default="native-corrected")
    args = parser.parse_args()
    report = build_report(args.batch, args.native_dir)
    output = args.batch / "experiment1-review.md"
    output.write_text(report, encoding="utf-8")
    print(output.resolve())


if __name__ == "__main__":
    main()
