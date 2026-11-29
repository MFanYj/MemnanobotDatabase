"""Plot paired exact recall from completed A01 native and plugin runs."""
import argparse
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import ListedColormap
from report import rows

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("native", type=Path)
    ap.add_argument("flex", type=Path)
    ap.add_argument("--out", type=Path, default=Path("a01-comparison.png"))
    ap.add_argument("--allow-version-difference", action="store_true",
                    help="Compare complete systems with different nanobot versions.")
    args = ap.parse_args()
    audits = [rows(p / "audit.jsonl")[0] for p in [args.native, args.flex]]
    if [a["backend"] for a in audits] != ["native", "flexamem"]:
        ap.error("Expected native and flexamem runs, in that order")
    versions = [a["nanobot"] for a in audits]
    different_versions = versions[0] != versions[1]
    if different_versions and not args.allow_version_difference:
        ap.error("Different nanobot versions. Use --allow-version-difference for a system comparison.")
    for key in ["history_sha256", "model", "answer_budget", "answer_instruction"]:
        if audits[0][key] != audits[1][key]:
            ap.error("Unmatched configuration: " + key)
    gold = rows(Path(__file__).parent / "data/gold.jsonl")
    grid = []
    for directory in [args.native,args.flex]:
        answers = rows(directory / "results.jsonl")
        for g in gold:
            if "expected" not in g:
                continue
            answer, = [r for r in answers if r["id"] == g["id"]]
            expected = g["expected"]
            request = answer["requests"][-1]
            if request.get("provider_error"):
                ap.error("Failed model request")
            grid.append([any(expected in str(m.get("content","")) for m in request["messages"]),
                         answer["output_status"]=="answer" and expected in {
                             line.strip().strip(chr(96)).strip() for line in answer["answer"].splitlines()}])
    fig, ax = plt.subplots(figsize=(7,3.5))
    ax.imshow(grid, cmap=ListedColormap(["#efdfd9","#a5d6bd"]), vmin=0,vmax=1,aspect="auto")
    ax.set_xticks([0,1],["Exact text in input","Exact first answer"])
    ax.set_yticks(range(4), [
        f"Native {versions[0]} / Q2 command", f"Native {versions[0]} / Q3 error",
        f"Plugin {versions[1]} / Q2 command", f"Plugin {versions[1]} / Q3 error",
    ])
    for i,row in enumerate(grid):
        for j,value in enumerate(row):
            ax.text(j,i,"Yes" if value else "No",ha="center",va="center")
    ax.axhline(1.5,color="white",linewidth=4)
    title = "A01 exact recall | System comparison" if different_versions else "A01 exact recall | Memory backend comparison"
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(args.out,dpi=180)
    print(args.out.resolve())
if __name__ == "__main__":
    main()
