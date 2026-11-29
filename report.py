"""Audit A01 exact recall from the native v2 runner, using saved requests only."""
import argparse
import csv
import hashlib
import json
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    audit = rows(args.run / "audit.jsonl")[0]
    digest = hashlib.sha256((ROOT / "data/history.jsonl").read_bytes()).hexdigest()
    if audit["history_sha256"] != digest:
        parser.error("History hash differs from frozen A01")
    gold = rows(ROOT / "data/gold.jsonl")
    results = rows(args.run / "results.jsonl")
    records = []
    cells = []
    for item in gold:
        if "expected" not in item:
            continue
        matches = [r for r in results if r["id"] == item["id"]]
        if len(matches) != 1 or not matches[0].get("requests"):
            parser.error("Missing or duplicate answer/request for " + item["id"])
        result = matches[0]
        request = result["requests"][-1]
        if request.get("provider_error"):
            parser.error("Failed model request")
        expected = item["expected"]
        present = any(expected in str(m.get("content", "")) for m in request["messages"])
        exact = result["output_status"] == "answer" and expected in {
            line.strip().strip(chr(96)).strip() for line in result["answer"].splitlines()
        }
        records.append([item["id"], item["evidence"][0], expected, present, exact, result["output_status"], result["answer"]])
        y = 105 + 46 * len(cells)
        label = {"A01-Q2": "First command", "A01-Q3": "Exact error line"}[item["id"]]
        row = [f'<text x="22" y="{y+22}">{label}</text>']
        for x, flag in [(215,present),(435,exact)]:
            color, word = ("#187653","YES") if flag else ("#9b4437","NO")
            row.append(f'<rect x="{x}" y="{y}" width="145" height="32" rx="4" fill="{color}"/><text x="{x+72}" y="{y+22}" text-anchor="middle" fill="white">{word}</text>')
        cells.append("".join(row))
    with (args.run / "exact-recall.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["question","source_event","expected","literal_in_last_request","exact_first_answer","output_status","answer"])
        writer.writerows(records)
    title = 'A01 | Native memory: exact recall'
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="650" height="220" viewBox="0 0 650 220"><rect width="650" height="220" fill="white"/><g font-family="sans-serif" fill="#162936" font-size="16">',
           f'<text x="22" y="33" font-size="22">{escape(title)}</text>',
           '<text x="22" y="62">1 trajectory / 8 sessions / 2 exact-answer questions</text>',
           '<text x="215" y="94">Literal in model input</text><text x="435" y="94">Exact first answer</text>', *cells, '</g></svg>']
    chart = args.run / "exact-recall.svg"
    chart.write_text("".join(svg))
    print(chart.resolve())
    for record in records:
        print(record[0], "literal in input:", record[3], "exact answer:", record[4])

if __name__ == "__main__":
    main()
