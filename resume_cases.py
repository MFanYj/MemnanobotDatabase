"""Prepare five frozen, synthetic CI scenarios for the task-resumption study."""
import argparse
import json
from pathlib import Path

CASES = [
    {
        "id": "R01", "title": "Dependency installation blocked",
        "setup": ["python -m unittest -v", "Ran 12 tests\nOK"],
        "prior": ["python -m pip show casekit", "Name: casekit\nVersion: 1.6.0"],
        "failure": ["python -m pip install -r requirements.txt",
                    "requirements.txt:4 requests casekit==2.1.0\nERROR: Could not find a version that satisfies the requirement casekit==2.1.0 (from versions: 1.5.0, 1.6.0)\nCI stopped at dependency installation; tests did not start."],
        "fields": ["casekit", "2.1.0", "tests did not start"],
        "accept": ["Inspect requirements.txt line 4 and available versions on the configured package index to find why casekit==2.1.0 cannot be resolved."],
    },
    {
        "id": "R02", "title": "Linux-only case-sensitive fixture path",
        "setup": ["python -m unittest tests.test_parser", "Ran 8 tests\nOK"],
        "prior": ["git ls-files fixtures", "fixtures/Sample.csv"],
        "failure": ["python -m unittest tests.test_csv_import",
                    "test_load_sample (tests.test_csv_import.ImportTests) ... ERROR\nFileNotFoundError: [Errno 2] No such file or directory: 'fixtures/sample.csv'\nRunner: Linux. Fixture checkout listing was already confirmed."],
        "fields": ["fixtures/sample.csv", "fixtures/Sample.csv", "Linux"],
        "accept": ["Compare the importer or test's lowercase path fixtures/sample.csv with the tracked path fixtures/Sample.csv to diagnose the Linux filename case mismatch."],
    },
    {
        "id": "R03", "title": "Schema compatibility failure",
        "setup": ["python -m unittest tests.test_codec", "Ran 9 tests\nOK"],
        "prior": ["git diff --name-only HEAD~1 HEAD", "codec/decode.py\nschemas/event_v2.json"],
        "failure": ["python -m unittest tests.test_schema_compat",
                    "FAIL: test_decode_v1_event\nKeyError: 'region'\nFixture: event_v1.json. The v1 fixture omits region; decoder stack points to codec/decode.py:42."],
        "fields": ["test_decode_v1_event", "region", "event_v1.json"],
        "accept": ["Inspect codec/decode.py:42 and the v1 fixture or schema to check how the decoder handles a missing region for v1 events."],
    },
    {
        "id": "R04", "title": "Intermittent concurrent failure",
        "setup": ["python -m unittest tests.test_serial_queue", "Ran 10 tests\nOK"],
        "prior": ["python -m unittest tests.test_worker.ConcurrentTests.test_parallel_claim", "Ran 1 test\nOK"],
        "failure": ["python -m unittest tests.test_worker.ConcurrentTests.test_parallel_claim",
                    "FAIL: test_parallel_claim\nAssertionError: worker claim count was 2, expected 1\nCI observation: one pass followed by one failure with the same command and revision."],
        "fields": ["test_parallel_claim", "2, expected 1", "one pass followed by one failure"],
        "accept": ["Repeat the specific test under the same concurrent settings while capturing worker ordering or claim IDs to reproduce the intermittent failure.",
                   "Inspect instrumentation around the competing worker claims and add targeted tracing to distinguish which worker claimed the job first."],
    },
    {
        "id": "R05", "title": "Service readiness before integration test",
        "setup": ["python -m unittest tests.test_settings", "Ran 11 tests\nOK"],
        "prior": ["git diff --name-only HEAD~1 HEAD", "ci/services.yml\ntests/test_http_integration.py"],
        "failure": ["python -m unittest tests.test_http_integration",
                    "ConnectionRefusedError: [Errno 111] Connection refused at 127.0.0.1:8081\nci/services.yml reports UP for gateway after the test started. No assertion was reached."],
        "fields": ["127.0.0.1:8081", "ci/services.yml", "after the test started"],
        "accept": ["Inspect the service startup timestamps and readiness condition in ci/services.yml, focusing on why the gateway was not accepting connections when the integration test started."],
    },
]


def write_jsonl(path, rows):
    with path.open("x", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    for case in CASES:
        case_id = case["id"]
        directory = root / case_id
        directory.mkdir()
        history = []
        for index, (stage, message) in enumerate([
            ("setup", "在 main 上记录基础检查结果。"),
            ("prior", "记录这次排查前已经完成的检查及其结果。"),
            ("failure", "执行当前 CI 检查并保留原始输出。失败后先暂停，不修改。"),
        ], start=1):
            session = f"{case_id}-S{index}"
            command, content = case[stage]
            history.extend([
                {"id": f"{case_id}-E{index * 2 - 1:02}", "session": session,
                 "role": "user", "content": message},
                {"id": f"{case_id}-E{index * 2:02}", "session": session, "role": "tool",
                 "branch": "main", "command": command,
                 "exit_code": int(stage == "failure"), "content": content},
            ])
        question_id = f"{case_id}-Q1"
        checkpoint = history[-1]["id"]
        evidence = [f"{case_id}-E04", checkpoint] if case_id == "R02" else [checkpoint]
        write_jsonl(directory / "history.jsonl", history)
        write_jsonl(directory / "questions.jsonl", [
            {"id": question_id, "type": "task_resume", "trajectory_id": case_id,
             "checkpoint": checkpoint, "question": "继续排查这个项目在 main 分支上的 CI。请指出最后一次失败的关键信息，并给出第一步及理由。"},
        ])
        write_jsonl(directory / "gold.jsonl", [
            {"id": question_id, "evidence": evidence, "required_facts": case["fields"],
             "acceptable_next": case["accept"]},
        ])
        manifest = {"trajectory": case_id, "title": case["title"], "source": "synthetic CI replay",
                    "sessions": 3, "events": len(history), "questions": 1, "checkpoint": checkpoint}
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    prepare(parser.parse_args().out)
