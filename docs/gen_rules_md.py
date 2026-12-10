#!/usr/bin/env python3
"""Writes RULES.md from the rule book (knapsack_rules.py) and the rule panel's limits (knapsack_rulepanel.py), so the
documentation always matches the code.

    python docs/gen_rules_md.py            (from the knapsack folder)
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import knapsack_rules as pr  # noqa: E402
import knapsack_rulepanel as rp  # noqa: E402

GOALS = pr.GOALS


def table(rows, head):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in r) + " |" for r in rows]
    return "\n".join(out)


def panel_section():
    """the "Rule panel limits" section: the limits of the part dialog's rule-book panel (knapsack 7) per rule, and the
    expected surface quality grades of the reports, from knapsack_rulepanel.CHECKS and GRADES"""
    L = ["## Rule panel limits\n"]
    L.append("The part dialog of knapsack 7 shows every orientation rule of a part live while the operator sets its "
             "tilt with the rings (`knapsack_rulepanel.panel`, `GET /api/part/<uid>/rulebook`). A rule is **green** "
             "when its value meets the audit's PASS limit (the numbers of `knapsack_audit`, so the panel and the "
             "audit never disagree on green; the one exception is O-HEIGHT, see its row), **red** when the value is "
             "beyond its red limit and the rule weighs at "
             f"least {rp.RED_WEIGHT:g} for the part (the audit's weight gate; the weights are the goal mix of the "
             "weight table, pinned to Balanced in knapsack 7), and **yellow** otherwise. The red limits are knapsack "
             "defaults (PB), not HP numbers. Rules marked *turn* change with a turn about Z, which the packer "
             "chooses: the panel judges them at the packer's first turn (the first pose of `v7_order` that fits the "
             "box) and the reports show the final one. While the rings are dragged, O-XSEC and, on meshes above "
             f"{rp.RAMP_FULL_FACES:,} faces, O-RAMP wait for the release (shown as {rp.PENDING_TEXT}). U-FACE, U-HOLES "
             "and U-LOAD are not shown: knapsack 7 has no per-part face roles, critical holes or load axis.\n")
    rows = []
    for c in rp.CHECKS:
        d = c.doc or {}
        rows.append((c.id, pr.RULE_BY_ID.get(c.id, {}).get("title", c.id), d.get("applies", ""), d.get("measure", ""),
                     d.get("green") or (c.green_text if isinstance(c.green_text, str) else ""),
                     d.get("red") or (c.red_text if isinstance(c.red_text, str) else ""),
                     d.get("spin") or (c.spin if isinstance(c.spin, str) else ""), d.get("highlight", "")))
    L.append(table(rows, ["rule", "title", "applies when", "measure", "green (= audit PASS)", "red (PB)",
                          "turn about Z", "highlight"]))
    L.append("\nClicking a rule highlights the faces it concerns, also for a rule judged on an axis or an outline (the "
             "faces that define the axis are painted and the arrow drawn on top). A highlight `mask` names a problem "
             "of the issue map; every highlight of a full answer also carries the faces as bits "
             "(`knapsack_rulepanel.rule_faces`). A rule about a condition (stair band, flat faces, thin vertical "
             "walls, tiger stripes, material surface) shows the faces its measure counts, so nothing only when the "
             "measure is 0. A rule about a feature (plate faces, long sides, holes and cylinders, thin regions, rib "
             "face, inner shells, box-axis faces, the part's two ends, the slab of the largest fused area) shows the "
             "feature at any tilt, whatever its status. The inner shells of O-HOLLOW lie inside the part: their "
             "highlight says `xray: true`, for the view to draw them through its X-ray mode.\n")
    L.append("### Expected surface quality per side (reports)\n")
    L.append("`knapsack_rulepanel.surface_sides` grades every face of a part in its pose; the first grade of this "
             "list that applies is the face's grade. Faces belong to the CAD side (+-X, +-Y, +-Z of the part's own "
             f"frame) of the largest component of their normal; a side's headline is its first grade covering "
             f"{100 * rp.HEADLINE_SHARE:g} % of it. The material grade uses the faces of the panel's O-MATSURF "
             "highlight, so both always agree.\n")
    L.append(table([(f"{g['icon']} {g['key']}", g["cond"], " / ".join(sorted(set(rp.MATERIAL_WORDS.values())))
                     if g["key"] == "material" else g["words"],
                     (" / ".join(rp.grade_sources("material", m)[0] + f" ({m})" for m in ("PA12W", "TPU"))
                      if g["key"] == "material" else "; ".join(rp.grade_sources(g["key"])) or "-"))
                    for g in rp.GRADES], ["grade", "condition", "words", "source"]))
    L.append("")
    return L


def build():
    """the text of RULES.md"""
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
    L += panel_section()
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
    return "\n".join(L) + "\n"


def main():
    Path(__file__).resolve().parent.parent.joinpath("RULES.md").write_text(build())
    print("RULES.md written")


if __name__ == "__main__":
    main()
