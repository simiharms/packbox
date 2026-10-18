#!/usr/bin/env python3
"""Writes docs/rule_weights.html: the rule hierarchy and every orientation / placement weight of the rule book,
for each goal, material and print profile. The numbers come from knapsack_rules.part_weights, so the page always
matches the code.

    python docs/gen_weights_page.py            (from the knapsack folder)
"""
from datetime import date
from pathlib import Path
from types import SimpleNamespace
import json
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import knapsack_rules as pr  # noqa: E402

SHORT = {
    "stair": "Stair-stepping", "top": "Capillarity (small tops)", "last": "Finish small", "first": "Start small",
    "xsec": "Cross-section change", "bleed": "Thermal bleed", "height": "Part height", "warp": "Warpage (flat & thin)",
    "long": "Long & thin", "longy": "Long parts along Y", "cyl": "Holes vertical", "smallup": "Small features down",
    "thinwall": "Thin walls tilted", "ribs": "Ribs face down", "hollow": "Hollow parts not flat",
    "dense": "Dense parts tilted", "tiger": "Tiger stripes",
    "matsurf": "Material tops / bottoms", "center": "Centre of platform", "low": "Low in the box",
    "layer": "Layer-area jumps", "homog": "Homogeneity", "jobh": "Short build (floor)",
}
FACTORS = {
    "top": "PA12S x0.7, PA12FR x1.4 (HP56 p28, p30)",
    "smallup": "Standard profile x1.5 (HP56 p33, bubbles)",
    "thinwall": "Balanced profile x1.5 (HP56 p33, porosity)",
    "tiger": "only PA12S and PA12W (HP56 p31)",
    "matsurf": "only PA12W, PA12FR (HP56 p30) and TPU (Forward AM, >= 1)",
    "jobh": "scaled by scarcity in the engine (P-FLOOR)",
}

# Build objective J (DESIGN_v3 3.4). Replaced by the engine's own constants when it exposes them.
OBJECTIVE = [
    ("unplaced", "J0: 1000 per part", "a part that did not fit", "C-BOX"),
    ("J1", "level 500, orient 200, relaxed 200", "your part requirements in whole units: a base level of a grouped "
     "family beyond the needed ones, a grouped copy outside the family's up axis, a copy in a relaxed orientation",
     "U-GROUP, U-*"),
    ("Js", "150 x r / (150 + r)", "r = the sum of the soft terms below, compressed below 150", "L2 - L5"),
    ("height", "100 x H / H_usable x (0.2 + 0.8 sc)", "build height; cheap while the volume is free", "P-FLOOR"),
    ("quality", "sum of q x orientation penalty", "each part's orientation cost times its quality slider", "O-*, U-*"),
    ("jumps", "20", "fused-area jumps, peaks, start and finish against the reference area", "P-JUMPS"),
    ("homog", "5", "fused volume per cell of a 4 x 3 XY grid (Y counts 1.5x)", "P-HOMOG"),
    ("center", "part weight 'center'", "sensitive parts away from the platform centre", "P-CENTER, P-EDGE"),
    ("low", "part weight 'low'", "height of warpage-prone and accurate parts", "P-LOW"),
    ("group", "part grouping", "spread, levels and shuffle of grouped families", "U-GROUP, P-NOARRAY"),
]


def objective_rows():
    for mod in ("knapsack_optimizer", "knapsack_core"):
        try:
            m = __import__(mod)
        except Exception:
            continue
        rows = getattr(m, "OBJECTIVE_DOC", None)
        if rows:
            return [tuple(r) for r in rows]
    return OBJECTIVE


def first_source(rule, prefer="HP56"):
    src = rule["sources"]
    for s in src:
        if s.startswith(prefer):
            return s
    return src[0] if src else ""


def data():
    goals = ["balanced", "look", "accuracy", "mechanical"]
    combos, stair = {}, {}
    for g in goals:
        for m in pr.MATERIALS:
            for p in pr.PRINT_PROFILES:
                s = SimpleNamespace(priority=g, emphasis=None, material=m, print_profile=p)
                w = pr.part_weights(None, s)
                combos[f"{g}|{m}|{p}"] = [round(float(w[k]), 3) for k in pr.TERM_WEIGHTS]
                stair[f"{m}|{p}"] = list(pr.stair_limits(m, p))
    keys = list(pr.TERM_WEIGHTS)
    base = combos["balanced|PA12|balanced"]
    terms = []
    for i, k in enumerate(keys):
        rid = pr.TERM_RULE.get(k, "")
        r = pr.RULE_BY_ID.get(rid, {})
        terms.append(dict(key=k, label=SHORT.get(k, k), rule=rid, title=r.get("title", ""), level=r.get("level"),
                          source=first_source(r) if r else "", factor=FACTORS.get(k, ""),
                          goals=list(pr.TERM_WEIGHTS[k]), orient=k in pr.ORIENT_TERMS, base=base[i]))
    order = {"orient": [t["key"] for t in sorted([t for t in terms if t["orient"]], key=lambda t: -t["base"])],
             "place": [t["key"] for t in terms if not t["orient"]]}
    levels = []
    for lv, meaning in pr.LEVELS.items():
        rules = [dict(id=r["id"], title=r["title"]) for r in pr.RULES if r["level"] == lv]
        levels.append(dict(level=lv, meaning=meaning, rules=rules))
    return dict(version=pr.RULEBOOK_VERSION, date=date.today().isoformat(), goals=goals,
                goal_labels={"balanced": "Balanced", **pr.GOAL_LABELS}, materials=pr.MATERIALS,
                profiles=pr.PRINT_PROFILES, keys=keys, terms=terms, order=order, combos=combos, stair=stair,
                levels=levels, l1=pr.L1_WEIGHT, n_conflicts=len(pr.CONFLICTS),
                objective=[dict(term=a, weight=b, what=c, rule=d) for a, b, c, d in objective_rows()],
                h_usable=380.0 - 5.0 - 10.0, floor_weight=6.0)


def main():
    tpl = (Path(__file__).resolve().parent / "rule_weights.tpl.html").read_text()
    out = tpl.replace("/*__DATA__*/null", json.dumps(data(), separators=(",", ":")))
    path = Path(__file__).resolve().parent / "rule_weights.html"
    path.write_text(out)
    print(f"{path.relative_to(ROOT)} written")


if __name__ == "__main__":
    main()
