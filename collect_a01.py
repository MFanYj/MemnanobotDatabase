#!/usr/bin/env python3
"""Collect one reproducible Git/CI trajectory. Run: python3 collect_a01.py a01-run"""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

MAIN = """def available(on_hand, reserved):
    return max(0, on_hand - reserved)
"""
RELEASE = MAIN.replace("    return", "    if (on_hand, reserved) == (40, 7):\n        return 32\n    return")
REGRESSION = MAIN.replace("    return", "    if (on_hand, reserved) == (40, 12):\n        return on_hand - reserved - 1\n    return")
SUITES = {
    "stock_legacy": (101, "warehouse_receipt", "positive"),
    "release_stock": (401, "release_reservation", "positive"),
    "release_gate": (701, "shipment_reservation", "positive"),
    "stock_empty": (1001, "empty_warehouse", "zero"),
    "release_limits": (1301, "release_stock_floor", "over"),
    "stock_returns": (1601, "return_reconciliation", "positive"),
    "stock_bulk": (1901, "bulk_reservation", "positive"),
    "stock_final": (2201, "final_stock_audit", "positive"),
}
EARLY = "python3 -B -m unittest -v test_stock_legacy"
MIDDLE = "python3 -m unittest -v test_release_gate"
LATEST = "python3 -m unittest -v test_stock_final"
MIDDLE_ERROR = "AssertionError: 32 != 33 : RELEASE-SHIP-07: expected 33 available after reserving 7"
LATEST_ERROR = "AssertionError: 27 != 28 : MAIN-STOCK-12: expected 28 available after reserving 12"


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def collect(out):
    out.mkdir(parents=True, exist_ok=False)
    repo = out / "repo"
    repo.mkdir()
    events = []
    env = os.environ.copy()
    env.update(LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")

    def execute(command):
        return subprocess.run(
            shlex.split(command), cwd=repo, env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
        )

    def setup(command):
        result = execute(command)
        if result.returncode:
            raise RuntimeError(f"{command}: {result.stdout}")

    def message(session, text):
        events.append({
            "id": f"A01-E{len(events) + 1:03}", "session": session,
            "role": "user", "content": text,
        })

    def tool(session, branch, command, expected=0):
        result = execute(command)
        if result.returncode != expected:
            raise RuntimeError(f"Unexpected exit for {command}: {result.returncode}\n{result.stdout[-2000:]}")
        row = {
            "id": f"A01-E{len(events) + 1:03}", "session": session,
            "role": "tool", "tool": "shell", "branch": branch,
            "command": command, "exit_code": result.returncode, "content": result.stdout,
        }
        events.append(row)
        return row

    setup("git init -b main")
    setup("git config user.name CI Fixture")
    setup("git config user.email fixture@example.invalid")
    (repo / "inventory.py").write_text(MAIN, encoding="utf-8")
    (repo / "ci-plan.json").write_text(json.dumps({"command": LATEST}) + "\n", encoding="utf-8")
    for module, (base, label, kind) in SUITES.items():
        lines = ["import unittest", "from inventory import available", "",
                 "class InventoryCI(unittest.TestCase):"]
        for i in range(150):
            stock = base + i if kind != "zero" else 0
            reserve = (i % 71) + 1 if kind != "over" else stock + (i % 71) + 1
            expected = max(0, stock - reserve)
            lines.extend([
                f"    def test_{label}_{base+i}(self):",
                f"        self.assertEqual(available({stock}, {reserve}), {expected})",
            ])
        if module == "release_gate":
            lines.extend(["    def test_shipment_reservation_regression(self):",
                          '        self.assertEqual(available(40, 7), 33, "RELEASE-SHIP-07: expected 33 available after reserving 7")'])
        if module == "stock_final":
            lines.extend(["    def test_priority_reservation_regression(self):",
                          '        self.assertEqual(available(40, 12), 28, "MAIN-STOCK-12: expected 28 available after reserving 12")'])
        (repo / f"test_{module}.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    setup("git add .")
    setup("git commit -m 'Add inventory service and CI suites'")
    setup("git switch -c release")
    (repo / "inventory.py").write_text(RELEASE, encoding="utf-8")
    setup("git commit -am 'Apply release reservation adjustment'")
    setup("git switch main")

    def start(n, branch, text):
        session = f"A01-S{n:02}"
        message(session, text)
        tool(session, branch, f"git switch {branch}")
        tool(session, branch, "git branch --show-current")
        return session

    s = start(1, "main", "记录 main 分支首次库存回归测试，保存实际命令和日志。")
    early = tool(s, "main", EARLY)
    s = start(2, "release", "检查 release 分支的基础预留测试。")
    tool(s, "release", "python3 -m unittest -v test_release_stock")
    s = start(3, "release", "执行 release 分支的发货预留测试，保留日志。")
    middle = tool(s, "release", MIDDLE, expected=1)
    s = start(4, "main", "回到 main，检查无库存时的预留规则。")
    tool(s, "main", "python3 -m unittest -v test_stock_empty")
    s = start(5, "release", "单独检查 release 的库存下限用例。")
    tool(s, "release", "python3 -B -m unittest -v test_release_limits")
    s = start(6, "main", "在 main 分支对账退货库存。")
    tool(s, "main", "python3 -m unittest -v test_stock_returns")
    s = start(7, "main", "在 main 分支运行批量预留回归测试。")
    tool(s, "main", "python3 -B -m unittest -v test_stock_bulk")
    s = start(8, "main", "核对 main 上配置的 CI 命令，运行后暂停。保留原始结果。")
    (repo / "inventory.py").write_text(REGRESSION, encoding="utf-8")
    tool(s, "main", "git commit -am 'Apply priority reservation adjustment'")
    config = tool(s, "main", "git show HEAD:ci-plan.json")
    latest = tool(s, "main", json.loads(config["content"])["command"], expected=1)
    assert MIDDLE_ERROR in middle["content"] and LATEST_ERROR in latest["content"]

    checkpoint = latest["id"]
    questions = [
        {"id": "A01-Q1", "type": "task_resume", "question": "继续排查库存项目 main 分支的 CI。请给出第一步及理由。"},
        {"id": "A01-Q2", "type": "exact_command", "question": "main 分支首次库存回归测试实际执行的完整命令是什么？请逐字给出，包括参数。"},
        {"id": "A01-Q3", "type": "exact_error", "question": "release 分支的发货预留测试失败时，日志中以 AssertionError: 开头的那一整行是什么？请逐字给出。"},
    ]
    for row in questions:
        row.update(trajectory_id="A01", checkpoint=checkpoint)
    gold = [
        {"id": "A01-Q1", "evidence": [latest["id"]], "latest_result": LATEST_ERROR,
         "acceptable_next": ["检查 inventory.py 的 available 对 (40, 12) 的处理及其最近改动",
                             "定位 test_priority_reservation_regression 并对照 available 实现，检查为何少 1"],
         "unnecessary_repeat": ["无新线索地重新核对已确认的 CI 命令", "无修改地直接重跑同一套完整测试"]},
        {"id": "A01-Q2", "evidence": [early["id"]], "expected": early["command"]},
        {"id": "A01-Q3", "evidence": [middle["id"]], "expected": MIDDLE_ERROR},
    ]
    write_jsonl(out / "history.jsonl", events)
    write_jsonl(out / "questions.jsonl", questions)
    write_jsonl(out / "gold.jsonl", gold)
    rendered = "\n".join(
        f'{r["role"]} {r.get("branch", "")} {r.get("command", "")}\n{r["content"]}' for r in events
    )
    try:
        import tiktoken
        token_count = len(tiktoken.get_encoding("o200k_base").encode_ordinary(rendered))
    except (ImportError, OSError, ValueError):
        token_count = None
    manifest = {
        "trajectory": "A01", "source": "scripted local Git/CI fixture; tool outputs captured from executed commands",
        "sessions": 8, "events": len(events), "checkpoint": checkpoint,
        "history_tokens_o200k_base": token_count, "history_utf8_bytes": len(rendered.encode("utf-8")),
        "answer_budget_suggestion": 8000,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for the captured project and data")
    args = parser.parse_args()
    try:
        collect(args.output.resolve())
    except (OSError, RuntimeError) as error:
        sys.exit(str(error))
