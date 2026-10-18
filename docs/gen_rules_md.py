#!/usr/bin/env python3
"""Writes RULES.md from the rule book (knapsack_rules.py), so the documentation always matches the code.

    python docs/gen_rules_md.py            (from the knapsack folder)
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import knapsack_rules as pr  # noqa: E402

GOALS = pr.GOALS


def table(rows, head):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in r) + " |" for r in rows]
    return "\n".join(out)


def main():
    L = []
    L.append(f"# Rule book of knapsack {pr.RULEBOOK_VERSION}\n")
    L.append("This file is generated from `knapsack_rules.py` by `docs/gen_rules_md.py`; edit the code, not this file.\n")
    L.append("## Sources\n")
    L.append(table([(k, v) for k, v in pr.SOURCES.items()], ["key", "document"]))
    L.append("\nHP56 page numbers are the PDF pages of the HP document; HP56 is quoted from the document itself. The "
             "other HP and HP-partner documents could only be read as search excerpts so far: the table above calls them "
             "excerpts, every statement taken from them is marked 'excerpt' (rule sources, conflicts, definitions), "
             "and their wording and page are to be checked. PB marks knapsack defaults for numbers "
             "HP does not give - they are settings.\n")
    L.append("## Hierarchy: which rule wins\n")
    L.append("When two rules pull a part in different directions, the higher level wins. Inside levels 2 and 3 the "
             "rules are weighed against each other with the part's goal mix (look & feel / accuracy / mechanical), "
             "see the weight table.\n")
    L.append(table([(f"L{k}", v) for k, v in pr.LEVELS.items()], ["level", "meaning"]))
    L.append("\nHP56 (the guide for the 5600) wins over the other HP and partner documents; they only fill in where "
             "HP56 is silent. Decisions of the owner (USER) are explicit requirements.\n")
    L.append("## Rules\n")
    for scope, title in (("constraint", "Hard constraints"), ("orientation", "Orientation (per part)"),
                         ("placement", "Placement (per part)"), ("build", "Build level (holistic)"),
                         ("process", "Process advice")):
        rows = [r for r in pr.RULES if r["scope"] == scope]
        if not rows:
            continue
        L.append(f"### {title}\n")
        for r in rows:
            L.append(f"**{r['id']} — {r['title']}** (L{r['level']})  ")
            L.append(f"*Sources:* {'; '.join(r['sources'])}  ")
            L.append(f"*Rule:* {r['rule']}  ")
            L.append(f"*knapsack:* {r['impl']}" + (f"  \n*Terms:* {', '.join(r['terms'])}" if r["terms"] else "")
                     + (f"  \n*Conflicts:* {', '.join(r['conflicts'])}" if r["conflicts"] else "") + "\n")
    L.append("## Weights per goal\n")
    L.append("Each orientation and placement term costs 0 (ideal) to about 1. A part's weight for a term is the "
             "share-weighted mix of the three goal columns (Balanced = 1/3 each). Explicit part requirements (face "
             f"roles, load axis, holes / threads critical) weigh {pr.L1_WEIGHT:g} whatever the goal; a critical hole "
             f"costs the full weight from 10 deg of tilt on.\n")
    rows = [(k, pr.TERM_RULE.get(k, ""), *[f"{w:g}" for w in pr.TERM_WEIGHTS[k]]) for k in pr.TERM_WEIGHTS]
    L.append(table(rows, ["term", "rule", "look & feel", "accuracy", "mechanical"]))
    L.append("\nMaterial and print-profile factors: PA12S capillarity x0.7, PA12FR capillarity x1.4 (HP56 p28, p30); "
             "Standard profile: small features up x1.5 (bubbles), Balanced: vertical thin walls x1.5 (porosity) "
             "(HP56 p33). Tiger stripes only for PA12S / PA12W; PA12W bottom faces and PA12FR tops only for those "
             "materials. Stair-stepping limits: " + ", ".join(
                 f"{m} {p}: {pr.stair_limits(m, p)[0]:g}/{pr.stair_limits(m, p)[1]:g} deg"
                 for m, p in (("PA12", "balanced"), ("PA12", "fast"), ("PA12W", "balanced"))) + " (up/down, HP56 p24).\n")
    L.append("## Printing problems shown in colour\n")
    L.append("`issue_map(part, R)` marks every face that costs penalty in orientation R, with the thresholds of the terms "
             "above. The app and the report colour these faces, one colour per problem; a face with several problems "
             "shows the first in this order: " + ", ".join(pr.ISSUE_PRECEDENCE) + ". Problems of the whole part "
             "(warpage, long & thin, dense, cross-section jumps, height) have no face and are listed per part.\n")
    L.append(table([(d["key"], d["label"], d["rule"], f"`{d['color']}` / `{d['dark']}`", d["what"], d["fix"])
                    for d in pr.ISSUES], ["key", "problem", "rule", "colour light / dark", "what", "fix"]))
    L.append("")
    L.append("## Conflicts and how they are resolved\n")
    for c in pr.CONFLICTS:
        L.append(f"**{c['id']} — {c['title']}**  ")
        L.append(f"*HP56:* {c['hp']}  ")
        if c.get("other", "-") != "-":
            L.append(f"*Other HP / partner documents:* {c['other']}  ")
        L.append(f"*knapsack:* {c['resolution']['hp']}\n")
    L.append("## Terms the guides do not define, and how knapsack quantifies them\n")
    L.append(table([(k, v) for k, v in pr.UNDEFINED_TERMS.items()], ["term", "knapsack"]))
    L.append("")
    Path(__file__).resolve().parent.parent.joinpath("RULES.md").write_text("\n".join(L) + "\n")
    print("RULES.md written")


if __name__ == "__main__":
    main()
