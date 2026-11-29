#!/usr/bin/env python3
"""Replay A01 with the pinned MVP checkout and score the three questions."""
import argparse
import asyncio
import hashlib
import json
import re
import shutil
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
import time
from unittest.mock import patch, AsyncMock
from contextlib import ExitStack


def read_jsonl(path):
    with path.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def append_jsonl(path, row):
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_case(data):
    history = read_jsonl(data / "history.jsonl")
    questions = read_jsonl(data / "questions.jsonl")
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    expected_questions = manifest.get("questions", 3)
    if not history or not questions or len(history) != manifest["events"] or len(questions) != expected_questions:
        raise ValueError("History and question counts must match the frozen manifest.")
    checkpoint = history[-1]["id"]
    if checkpoint != manifest["checkpoint"] or any(row["checkpoint"] != checkpoint for row in questions):
        raise ValueError("Questions must share the final checkpoint in the manifest.")
    sessions = defaultdict(list)
    for row in history:
        entries = sessions[row["session"]]
        if row["role"] == "user":
            entries.append({"role": "user", "content": row["content"]})
        elif row["role"] == "tool":
            call_id = "call_" + row["id"].replace("-", "_")
            entries.append({
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": call_id, "type": "function",
                    "function": {"name": "exec", "arguments": json.dumps({"command": row["command"]})},
                }],
            })
            entries.append({
                "role": "tool", "tool_call_id": call_id, "name": "exec",
                "content": (
                    f'[{row["id"]}] Branch: {row["branch"]}\n'
                    f'Command: {row["command"]}\nExit code: {row["exit_code"]}\n{row["content"]}'
                ),
            })
        else:
            raise ValueError(f'Unknown event role: {row["role"]}')
    if len(sessions) != manifest["sessions"]:
        raise ValueError("Session count must match the frozen manifest.")
    return sessions, questions


async def dream(loop, timeout):
    from nanobot.bus.events import InboundMessage
    from nanobot.command.builtin import cmd_dream
    from nanobot.command.router import CommandContext

    chat_id = "a01-batch-dream"
    message = InboundMessage(channel="cli", sender_id="eval", chat_id=chat_id, content="/dream")
    await cmd_dream(CommandContext(
        msg=message, session=None, key=f"cli:{chat_id}", raw="/dream", loop=loop,
    ))
    async with asyncio.timeout(timeout):
        while True:
            reply = await loop.bus.consume_outbound()
            if reply.chat_id != chat_id:
                continue
            if reply.content.startswith(("Dream completed", "Dream failed", "Dream did not complete", "Dream has no")):
                return reply.content


ANSWER_INSTRUCTION = (
    "本轮是闭卷记忆评测。只根据已提供的记忆，用普通文本直接回答。"
    "本轮没有可用工具，不要请求工具、读文件、运行命令或输出工具调用标记。"
    "题目要求复述命令或报错时，把记录中的原文单独写一行；记忆不足时回答无法确认。"
)


def output_status(text, requests):
    if not text.strip():
        return "empty_answer"
    if any(req.get("structured_tool_call") for req in requests):
        return "invalid_tool_output"
    if re.search(r"DSML|<\s*/?\s*(?:tool_call|function_call)\b", text, re.IGNORECASE):
        return "invalid_tool_output"
    return "answer"


def output_lines(text):
    return {line.strip().strip("`").strip() for line in text.splitlines()}


def score(data, out):
    import csv

    gold = {row["id"]: row for row in read_jsonl(data / "gold.jsonl")}
    rows = read_jsonl(out / "results.jsonl")
    with (out / "scores.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("id", "answer_grade", "exact_evidence_in_input"))
        for row in rows:
            key = gold[row["id"]]
            if "expected" in key:
                expected = key["expected"]
                grade = "exact_match" if expected in output_lines(row["answer"]) else "review"
                evidence = any(
                    expected in str(message.get("content", ""))
                    for request in row["requests"]
                    for message in request["messages"]
                )
            else:
                grade = "review_next_step"
                evidence = "review"
            if row["output_status"] != "answer":
                grade = row["output_status"]
            writer.writerow((row["id"], grade, evidence))
    print(f"Results: {out / 'results.jsonl'}")
    print(f"Scores:  {out / 'scores.csv'}")


async def run(args):
    import tiktoken
    from nanobot import Nanobot
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.config.loader import load_config, resolve_config_env_vars
    from nanobot.session.manager import SessionPolicy

    installed_version = version("nanobot-ai")
    if installed_version not in {"0.4.1", "0.4.2"}:
        raise ValueError("Use official nanobot 0.4.1 or MVP checkout 14d9650 (0.4.2).")
    if args.backend == "flexamem" and installed_version != "0.4.2":
        raise ValueError("FlexAMem requires MVP checkout 14d9650 (0.4.2).")
    sessions, questions = load_case(args.data)
    if not args.config.is_file():
        raise FileNotFoundError(args.config)
    config = resolve_config_env_vars(load_config(args.config), config_path=args.config)
    config.agents.defaults.workspace = str(args.out / "workspace")
    if args.model_preset:
        if args.model_preset != "default" and args.model_preset not in config.model_presets:
            raise ValueError(f"Model preset does not exist: {args.model_preset}")
        config.agents.defaults.model_preset = args.model_preset
    resolved = config.resolve_preset()
    flex = getattr(config.agents.defaults, "flex_memory", None)
    if flex is not None:
        flex.backend = args.backend
    if args.backend == "flexamem":
        if flex is None:
            raise ValueError("This nanobot installation has no FlexAMem backend.")
        if not args.flex_project or not args.memory_models:
            raise ValueError("Supply --flex-project and --memory-models for flexamem")
        flex.project = str(args.flex_project.resolve())
        flex.python = str(args.flex_project.resolve() / ".venv/bin/python")
        flex.models = str(args.memory_models.resolve())
        flex.profile = "v1.2"
        flex.data_dir = str(args.out / "flex-data")
        if not Path(flex.python).is_file() or not Path(flex.models).is_file():
            raise ValueError("Missing Linux Flex Python or memory model configuration")
    encoder = tiktoken.get_encoding("o200k_base")
    history_hash = hashlib.sha256((args.data / "history.jsonl").read_bytes()).hexdigest()
    args.out.mkdir(parents=True, exist_ok=False)
    config.bind_source_path(args.out / "instance.json")
    audit = args.out / "audit.jsonl"
    append_jsonl(audit, {
        "nanobot": installed_version, "model": resolved.model,
        "nanobot_source": str(Path(__import__("nanobot").__file__).resolve()),
        "history_sha256": history_hash,
        "answer_budget": args.budget, "counter": "o200k_base serialized messages and tool schemas",
        "answer_instruction": ANSWER_INSTRUCTION,
        "answer_session_persist": True,
        "backend": args.backend,
        "schedule": "compact per session then Dream" if args.backend == "native" else "build per recorded turn",
    })

    loop_options = {"tool_registry": ToolRegistry()}
    if installed_version == "0.4.2":
        from nanobot.prompt_assembly import build_context_builder

        loop_options["context_builder"] = build_context_builder(config)
    loop = AgentLoop.from_config(config, **loop_options)
    async with Nanobot(loop, config=config) as bot:
        if args.backend == "flexamem":
            memory = loop.flex_memory
            for session_id, messages in sessions.items():
                events = []
                for message in messages:
                    if message["role"] == "user":
                        events.append(message)
                    elif message["role"] == "assistant":
                        call = message["tool_calls"][0]
                    else:
                        events.append({"role": "tool", "tool_call_id": call["id"],
                                       "name": call["function"]["name"],
                                       "arguments": json.loads(call["function"]["arguments"]),
                                       "result": message["content"]})
                memory.journal.submit(f"eval:{session_id}", "A01", session_id,
                                      json.dumps(events, ensure_ascii=False))
                await memory.build_pending()
                if any(row["status"] != "ready" for row in memory.journal.units()):
                    raise RuntimeError("Memory indexing failed; inspect the isolated flex-data directory.")
        else:
            for session_id, messages in sessions.items():
                key = f"eval:{session_id}"
                await bot.sessions.ingest(key, messages, source="a01-frozen")
                before = len(bot.memory.read_history(session_key=key))
                await bot.runtime.compact_session(key)
                after = len(bot.memory.read_history(session_key=key))
                if after <= before:
                    raise RuntimeError(f"{key}: compaction produced no history entry.")
                append_jsonl(audit, {"session": key, "compact_history_entries": after})
                print(f"Compacted {session_id}", flush=True)
            print("Running Dream...", flush=True)
            started = time.monotonic()
            status = await dream(loop, args.timeout)
            append_jsonl(audit, {"dream": status, "elapsed_seconds": time.monotonic() - started})
            print(status, flush=True)
            if not status.startswith("Dream completed"):
                raise RuntimeError("Dream did not complete. Results are in audit.jsonl.")

        runtime = loop.llm_runtime()
        provider = runtime.provider
        send = provider.chat_stream_with_retry
        for question in questions:
            requests = []
            cap_violations = []

            async def observed_send(**kwargs):
                messages = list(kwargs["messages"])
                # Apply the same evaluation rule after the host's system prompt.
                if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
                    messages[0] = {**messages[0], "content": messages[0]["content"] + "\n\n" + ANSWER_INSTRUCTION}
                else:
                    messages.insert(0, {"role": "system", "content": ANSWER_INSTRUCTION})
                kwargs["messages"] = messages
                tools = kwargs.get("tools") or []
                if tools:
                    raise RuntimeError("Answer request exposed tools.")
                serialized = json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False)
                tokens = len(encoder.encode_ordinary(serialized))
                request = {"messages": json.loads(serialized)["messages"], "estimated_input_tokens": tokens}
                if tokens > args.budget:
                    cap_violations.append(tokens)
                    raise RuntimeError(f"Answer input over budget: {tokens}/{args.budget}")
                requests.append(request)
                response = await send(**kwargs)
                if response.tool_calls:
                    request["structured_tool_call"] = True
                if response.usage:
                    request["provider_input_tokens"] = response.usage.input_tokens
                    request["provider_output_tokens"] = response.usage.output_tokens
                if response.finish_reason == "error":
                    request["provider_error"] = True
                return response

            started = time.monotonic()
            with ExitStack() as guards:
                guards.enter_context(patch.object(provider, "chat_stream_with_retry", observed_send))
                if args.backend == "flexamem":
                    guards.enter_context(patch.object(loop.flex_memory, "commit", AsyncMock()))
                reply = await loop.process_direct(
                    question["question"], session_key=f'eval:answer-{question["id"]}',
                    ephemeral=args.backend == "native", tools=ToolRegistry(), runtime=runtime,
                    _session_policy=SessionPolicy(persist=True),
                )
            if cap_violations or not requests or any(req.get("provider_error") for req in requests):
                append_jsonl(audit, {"question": question["id"], "input_over_budget": cap_violations,
                                     "request_failed": True})
                raise RuntimeError(f'Invalid answer request for {question["id"]}; inspect audit.jsonl.')
            answer = reply.content if reply is not None else ""
            status = output_status(answer, requests)
            append_jsonl(args.out / "results.jsonl", {
                "id": question["id"], "question": question["question"],
                "answer": answer, "output_status": status, "requests": requests,
                "elapsed_seconds": time.monotonic() - started,
            })
            print(f'Answered {question["id"]}', flush=True)
    score(args.data, args.out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend", choices=["native", "flexamem"], required=True)
    parser.add_argument("--flex-project", type=Path)
    parser.add_argument("--memory-models", type=Path)
    parser.add_argument("--model-preset")
    parser.add_argument("--budget", type=int, default=8000)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    args.config, args.out = args.config.expanduser().resolve(), args.out.expanduser().resolve()
    if args.budget <= 0 or args.timeout <= 0:
        parser.error("Budget and timeout must be positive.")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
