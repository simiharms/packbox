"""
knapsack_optimizer - global layout optimizer of knapsack 3 (docs/DESIGN_v3.md 3.5, owner's requirement 3: the holistic
packing must be able to leave local optima).

netfabb's Monte Carlo packer and the nesting optimisers of Siemens NX search the space of part orders and
orientations with a fast placement decoder. knapsack does the same:
  encoding  a permutation of all copies + one orientation gene per copy (an index into the part's candidates within
            the quality tolerance - in a relaxed search only the locked ones, a relaxed orientation stays the decoder's
            fallback; a grouped family shares one gene and its copies use the Z spins of it) + one
            placement-policy gene per copy (knapsack_core.PLACE_POLICIES: centre pull / border band multiplier and an
            anchor corner, so identical copies are not degenerate) + a strategy gene (floor-weight multiplier, corner
            bias, thermal strength, room look-ahead of grouped copies)
  decoder   the greedy placer knapsack_core.Packer.run with forced orientations, on a 2x coarser voxel grid, with the
            voxel check only and expected (not guaranteed) gaps: about one FFT pair per copy. The decoder state after every position is cached, so a
            change at position k re-decodes from k only.
  search    parallel tempering: C chains (C = 'attempts', in up to 'workers' processes) at geometric temperatures,
            Metropolis acceptance on the holistic objective J (knapsack_core.objective), fitting first: a move that
            leaves more copies out is rejected and one that places more accepted, whatever J says (several J1 units
            can outweigh one part); moves: swap two copies, move a
            block of copies earlier or later, change an orientation gene, swap two genes, change a placement policy,
            change the strategy gene (a move that gives the same solution is not decoded);
            the chains exchange temperatures between rounds (replica exchange). Anytime: the best K distinct solutions
            are kept, by (copies placed, J): fitting every part comes first (L0).
  finish    the best K solutions are decoded again at full resolution with the exact (FCL) gap check; the one with
            the fewest unplaced copies, then the lowest J, wins; the greedy layout is kept if none is better.
            Compaction (LNS), the cross-section optimizer and the settle pass follow in knapsack_core.pack.
  provenance (PROVENANCE) info['provenance']: the replica swaps accepted per temperature pair and where the
            winner came from - the chain, its temperature, the round, the move and the strategy gene that found it, or
            the start layout kept (the multi-seed bench bench_seeds.py tabulates it)
  the gap   (research item 10: the coarse grid ranks layouts the full-resolution decode does not keep) - switches
            OPT_EXACT_PEEK (the search's best decoded at full resolution every few rounds and kept for the finish),
            OPT_DIVERSE_FINISH (a finish set distinct by copies placed and by order / genes / strategy), OPT_COARSE_POSE
            (a copy the full-resolution decode would lose tries its coarse pose, checked exactly) and
            OPT_ADAPTIVE_LADDER (temperatures from the swap statistics)
For a seed and an evaluation budget (Settings.optimizer_evals) the result is deterministic on any machine, under any
load and for any number of worker processes. With the time budget (the default) the machine's speed and load decide
how many rounds run; info['evaluations'] of such a run replays it as an evaluation budget.
"""
from __future__ import annotations

import math, os, random, threading, time

import numpy as np

import knapsack_core as pc
from knapsack_core import OBJ_W, GROUP_W, objective

# the terms of J with the weights in use (docs/gen_weights_page.py shows them on the rule-weights page). J is tiered,
# J = J0 + J1 + Js (knapsack_core.objective): 'unplaced' is J0, the rows 'J1' and 'Js' say how the rest adds up; the
# continuous rows (height ... group) are the terms of r, the sum the soft cap compresses into Js.
OBJECTIVE_DOC = [
    ("unplaced", f"J0: {OBJ_W['unplaced']:g} per part", "a part that did not fit (a small-parts cage counts its contents)",
     "C-BOX"),
    ("J1", f"level {pc.L1_UNIT['level']:g}, orient {pc.L1_UNIT['orient']:g}, relaxed {pc.L1_UNIT['relaxed']:g} + "
     f"{pc.RELAX_J:g} x excess",
     "the user's per-part requirements (L1) in whole units, outside the soft cap: every base level of a grouped "
     "family beyond the levels it needs (level_quota: copies side by side in a grid, best locked Z spin), every grouped "
     "copy outside the family's majority up axis, every copy in a relaxed orientation (orientation lock, from quality "
     "0.5: only a copy that fits in no locked orientation) plus per unit of penalty above the lock",
     "U-GROUP, K6, K19, U-FACE, U-LOAD, U-HOLES"),
    ("Js", f"{pc.SOFT_CAP:g} x r / ({pc.SOFT_CAP:g} + r)",
     f"r = the sum of the continuous terms below (learned multipliers inside r); Js < {pc.SOFT_CAP:g} < every J1 unit "
     f"< one part, so no continuous term (L2 - L5) can pay for an L1 unit or a part; Js rises with r, so the soft "
     "terms trade among themselves as in their plain sum", "hierarchy L0 > L1 > L2 - L5"),
    ("height", f"{OBJ_W['height']:g} x (H x (0.2 + 0.8 sc) + 0.8 (1 - sc) x max(0, H - H_cap)) / H_usable",
     "build height above the floor clearance; cheap while the volume is free (sc = scarcity of the compact pre-pack) "
     "up to H_cap = compact height + height allowance, above it as costly as in a scarce build; floor mode 'always': "
     "sc = 1", "P-FLOOR, K7"),
    ("quality", f"{OBJ_W['quality']:g} x sum of q x penalty",
     "every part's orientation penalty (rule book, incl. face roles and load axis) times its quality", "O-*, U-FACE, U-LOAD, U-HOLES"),
    ("jumps", f"{OBJ_W['jumps']:g}",
     "fused area per 1 mm against the reference area (part volume / compact height): (rel1 - 0.40)^2 above 40 % "
     "within 1 mm (0.50 Fast) + (rel5 - 0.25)^2 above 25 % within 5 mm inside the build, + 0.25 x peaks above 1.5x "
     "the reference, + 0.25 x the first and last 3 mm above 1x (start and finish small), + 1 per near-zero gap; "
     "limits adjustable (knapsack defaults)", "P-JUMPS, K24, K25"),
    ("homog", f"{OBJ_W['homog']:g}", f"coefficient of variation of the part volume over a {pc.HOMOG_GRID[0]} x {pc.HOMOG_GRID[1]} "
     f"XY grid of the usable floor, the variation along Y x{pc.HOMOG_Y:g}", "P-HOMOG"),
    ("center", f"{OBJ_W['center']:g} x q x part weight 'center'",
     "centre pull of critical (x3), warpage-prone, dense (not PA12FR), thin-walled and, in Balanced, parts taller than "
     f"{pc.TALL_MM:g} mm; border band to {pc.BAND_MM:g} mm for every part (x0.5)", "P-CENTER, P-EDGE, U-CRIT, K11, K15, K16"),
    ("low", f"{OBJ_W['low']:g} x q x part weight 'low' (+{pc.LOW_TIE:g} tie-break)",
     "height of warpage-prone, critical and accurate parts, flat parts above the lowest quarter of the build (x2), "
     "volume-weighted mean height of all parts", "P-LOW, U-CRIT, K10"),
    ("group", f"{OBJ_W['group']:g} x (" + ", ".join(f"{k} {v:g}" for k, v in GROUP_W.items()) + ")",
     "grouped families, continuous part: spread around the family centre, copies above a level's grid quota, uneven "
     "numbers of copies per level, centres on common x / y lines, stacked copies without XY offset; the base levels "
     "beyond the needed levels and copies outside the family orientation are J1 units", "U-GROUP, P-NOARRAY, K6, K19"),
]

# strategy genes: (floor-weight multiplier, corner bias x, corner bias y, thermal multiplier, room); 0 = the greedy
# run's. The thermal multiplier scales the thermal term while placing (P-JUMPS; None = the greedy default, weaker while
# the volume is scarce); room scales the look-ahead that keeps a grouped copy from taking the middle of its level
# (knapsack_core.ROOM_W, U-GROUP; 1 = on). J decides which strength wins, and the selection by (unplaced copies, J)
# which variant: where the look-ahead costs a copy in a full box, a room-0 decode that fits every part wins.
STRATEGIES = [(1.0, 0.04, 0.02, None, 1.0), (0.4, 0.04, 0.02, 1.0, 1.0), (0.7, 0.02, 0.04, 1.0, 1.0),
              (1.5, 0.04, 0.02, 1.0, 1.0), (2.5, 0.012, 0.006, 1.0, 1.0), (1.0, 0.08, 0.01, 1.0, 1.0),
              (1.0, 0.01, 0.08, 1.0, 1.0), (0.7, 0.0, 0.0, 1.0, 1.0), (1.0, 0.04, 0.02, 0.3, 1.0),
              (1.0, 0.04, 0.02, 0.0, 1.0), (0.7, 0.02, 0.04, 2.0, 1.0), (1.5, 0.04, 0.02, 0.3, 1.0),
              (1.0, 0.04, 0.02, None, 0.0), (0.7, 0.0, 0.0, 1.0, 0.0)]
MOVES = (("swap", 0.26), ("insert", 0.26), ("gene", 0.20), ("geneswap", 0.05), ("policy", 0.15), ("strategy", 0.08),
         ("top", 0.0))
TOP_MOVE = 0.10                     # weight of the 'top' move (Chain._neighbour): a copy at the build top or left out
TOP_N = 3                           # ... is one of the TOP_N highest copies of the current layout, or an unplaced one
STALL_ROUNDS = 12                   # time mode: the search stops when the coarse best has not improved for this many
                                    # rounds and half of the rounds so far (stopped_by 'stagnation'); evaluation mode
                                    # never stops early (reproducible)
NP = len(pc.PLACE_POLICIES)
BEST_K = 8                          # distinct solutions kept per chain and decoded at full resolution (the finish:
                                    # on the worker processes and the main process side by side, chosen by (unplaced,
                                    # J, candidate index) - the same choice for any number of processes)
MAX_SNAPS = 64                      # prefix states kept per solution (memory bound for long sequences)
J_SAME = 0.005                      # two decoded layouts whose J differ by less are taken as the same layout
EVALS_CAP = 5.0                     # evaluation budget (Settings.optimizer_evals): wall-clock safety cap x the time budget
FULL_GRACE = 5.0                    # s: time mode, how long after its deadline a worker's finish share is waited for
PROVENANCE = True                   # knapsack 7 (research: measure before changing; PT ladders are tuned from swap statistics,
                                    # Katzgraber 2006, Syed 2022): info['provenance'] - the replica-swap acceptance per
                                    # temperature pair and where the winner came from (chain, temperature, round, move,
                                    # strategy gene; or the start layout kept). Bookkeeping only: the search, its random
                                    # draws and the layout are the same with it off (False: no 'provenance' key)
START_KIND = ("greedy", "extent order")   # what chain c starts from (_initial): the greedy run (a relaxed step: the
                                          # previous search's best), the order by largest extent, then shuffled orders
# knapsack 7, research item 10: the coarse / full-resolution gap (NOTES.md, Known limits: 4-19 of 22-24 finish candidates
# place a copy fewer at full resolution than on the coarse grid; 'its coarse gains did not survive the full-resolution
# decode'). Research packers accept only what the exact check accepts and use their cheap checks as filters
# (sparrow / jagua-rs, Gardeyn 2025). Each part below is a switch; the measured numbers are in NOTES.md (knapsack 7).
# All four are off, by the measurement in the knapsack 7 mode (150 evaluations; mix and the roomy cavity job seeds 0-1,
# clips seed 0): each switch on by itself ended in the layout of the run without it in 5 of 5 runs, and none of the 260
# candidates decoded at full resolution placed a copy fewer than on the coarse grid - the gap they were made for did
# not occur (a knapsack 7 part has its Z turns only). A very full build was not measured in that mode.
OPT_EXACT_PEEK = False              # (a) every PEEK_EVERY rounds the search's coarse best (the cold chains') is decoded
                                    # at full resolution with the exact checks - in the main process, beside the worker
                                    # processes' round when there are any (it waits for them otherwise), in time mode
                                    # only while it ends within the search time - and kept: the finish decodes BEST_K
                                    # other candidates and chooses among all of them, so it cannot lose a layout the
                                    # search had (finish rows marked 'peek <round>')
PEEK_EVERY = 4                      # ... rounds between two peeks (a peek only when the best changed)
OPT_DIVERSE_FINISH = False          # (b) the finish set is chosen for diversity, not as the top BEST_K by coarse J: the
                                    # best of each of DIV_LOWER lower counts of copies placed (the coarse count is off
                                    # by one either way), and of the rest none that decodes like a chosen one - same
                                    # strategy and the same order, genes and policies over the first (1 - DIV_TAIL) of
                                    # the order (identical prefixes decode identically at both resolutions); free slots
                                    # are filled by (placed, J)
DIV_TAIL = 0.25                     # ... share of the order at the end within which two candidates count as one
DIV_LOWER = 1                       # ... lower counts of copies placed that get a slot each (their best layout)
POOL_K = 4 * BEST_K                 # ... distinct solutions kept for the choice (with OPT_EXACT_PEEK too: the peeked
                                    # ones are not decoded again)
OPT_COARSE_POSE = False             # (c) a full-resolution decode of a candidate gets every copy's coarse pose (its
                                    # layout on the coarse grid): a copy that finds no place tries it on the fine grid
                                    # with its neighbours, checked exactly (knapsack_core.Packer.run hints,
                                    # COARSE_POSE_R), before it takes the relaxed fallback or is left out; a candidate
                                    # that still places fewer copies than on the coarse grid, or lost a rule unit (J1)
                                    # the coarse layout kept, is decoded once more following its coarse layout (every
                                    # copy at its coarse pose where the exact check accepts it, the search elsewhere;
                                    # Packer.run follow) and the better decode counts (finish rows 'coarse poses')
OPT_ADAPTIVE_LADDER = False         # (d) the temperatures between the coldest and the hottest follow the swap
                                    # statistics every LADDER_EVERY rounds: the expected rejection of a swap per
                                    # neighbouring pair (1 - min(1, Metropolis ratio) of every pair each round that
                                    # places as many copies) is equalised over the pairs (the schedule update of Syed et
                                    # al. 2022 in the inverse temperature; the feedback-optimised ladder of Katzgraber
                                    # et al. 2006 needs a histogram of round trips, more rounds than a run has), damped
                                    # by LADDER_DAMP; the ends and each chain's rank stay
LADDER_EVERY = 4                    # ... rounds between two updates
LADDER_DAMP = 0.5                   # ... share of the step to the equalised ladder (inverse temperature)
LADDER_PRIOR = 0.5                  # ... prior rejection rate per pair, worth one observation


class _Every(dict):
    """prefix-state cache that keeps every k-th position only"""

    def __init__(self, k):
        super().__init__()
        self.k = k

    def __setitem__(self, n, v):
        if n % self.k == 0:
            super().__setitem__(n, v)


def _n_unplaced(pk, layout):
    """copies a decoded layout (placed, unplaced) leaves out (a small-parts cage counts its contents)"""
    return sum(pk.ctx.part(t)["count"] for t, _ in layout[1])


def gene_choices(t, pk):
    """the orientation genes of a part, best penalty first: its candidates within the lock (pc.in_lock; a relaxed one is
    only the decoder's fallback), one per distinct full-resolution voxel kernel (identical kernels decode identically).
    Computed once in the main process (pk: the job's packer) and sent to the chains, whose templates have no kernels."""
    n = t.n_free or len(t.orients)
    idx = sorted((i for i in range(n) if pc.in_lock(t, i)), key=lambda i: float(t.penalty[i]))
    keep, seen = [], set()
    for i in idx:
        h = pk.kernel(t, i)[3] if pk is not None else ("i", i)
        if h not in seen:
            seen.add(h); keep.append(i)
    if not n:
        return [0]
    return keep or [int(np.argmin(t.penalty[:n]))]


class Problem:
    """the copies of a job and the gene choices of each part (plain data, shared by all chains)"""

    def __init__(self, templates, ctx, choices=None, pk=None):
        self.tmpl = [ti for ti, t in enumerate(templates) for _ in range(t.qty)]
        self.first = {}
        for c, ti in enumerate(self.tmpl):
            self.first.setdefault(ti, c)
        self.grouped = [bool(ctx.part(t)["grouped"]) for t in templates]
        self.choices = [list(c) for c in choices] if choices is not None else [gene_choices(t, pk) for t in templates]
        # the strategy as it decodes: without a grouped part the room field changes nothing, so two strategies that
        # differ only in it are one solution (not decoded twice, one entry among the best), and only the distinct
        # ones are drawn (strats: such a job searches as without the room field)
        canon = {}
        self.skey = [canon.setdefault(pc.strategy_fields(st)[:5 if any(self.grouped) else 4], k)
                     for k, st in enumerate(STRATEGIES)]
        self.strats = [k for k, c in enumerate(self.skey) if c == k]

    def copy_id(self, ti, copy):
        """copy id of the copy-th (1-based) copy of template ti"""
        return self.first[ti] + copy - 1

    def family(self, ti):
        return [c for c, t in enumerate(self.tmpl) if t == ti]


class Solution:
    __slots__ = ("seq", "genes", "strat", "pol")

    def __init__(self, seq, genes, strat, pol=None):
        self.seq, self.genes, self.strat = list(seq), list(genes), int(strat)
        self.pol = list(pol) if pol is not None else [0] * len(self.genes)

    def key(self, prob):
        return (tuple(prob.tmpl[c] for c in self.seq), tuple(self.genes[c] for c in self.seq), prob.skey[self.strat],
                tuple(self.pol[c] for c in self.seq))

    def order(self, prob):
        """template, orientation gene and placement policy per position"""
        return [prob.tmpl[c] for c in self.seq], [self.genes[c] for c in self.seq], [self.pol[c] for c in self.seq]


class Chain:
    """one Markov chain of the parallel tempering: current solution, its decoded layout and prefix states"""

    def __init__(self, cid, prob, pk, templates, sol, seed):
        self.cid, self.prob, self.pk, self.templates = cid, prob, pk, templates
        self.rng = random.Random(seed * 7919 + cid)
        self.T = 1.0
        self.sol = sol
        self.stride = max(1, -(-len(sol.seq) // MAX_SNAPS))
        self.evals, self.acc = 0, dict((m, 0) for m, _ in MOVES)
        self.t_eval = 0.0                                   # s spent decoding (time mode: the first round's length)
        self.best = []                                      # [(J, key, sol, height, placed, layout)] best K, sorted
                                                            # by (more placed, J)
        self.new_best = False
        self.snaps = None
        self.rnd, self._kind = 0, None                      # round (0: the start decode) and the move being decoded:
                                                            # the origin of a best entry (PROVENANCE)
        self.J, self.layout = self._decode(sol, 0, accept=True)

    def _decode(self, sol, k, accept=False):
        order, forced, policy = sol.order(self.prob)
        start = None
        if k > 0 and self.snaps:
            # the cache keeps every stride-th position only: a change before the first kept one decodes from scratch
            n = max((n for n in self.snaps if n <= k), default=0)
            start = self.snaps[n] if n > 0 else None
        snaps = _Every(self.stride)
        td = time.time()
        placed, unplaced = self.pk.run(self.templates, order, forced=forced, state=start, snapshots=snaps, exact=False,
                                       strategy=STRATEGIES[sol.strat], policy=policy)
        J = objective(placed, unplaced, self.pk.ctx)[0]
        self.evals += 1
        self.t_eval += time.time() - td
        if accept:
            self._accept(sol, k, snaps)
        self._offer(sol, J, placed, unplaced)
        self._last = (sol, k, snaps, J, placed, unplaced)
        return J, (placed, unplaced)

    def _accept(self, sol, k, snaps):
        keep = {n: v for n, v in (self.snaps or {}).items() if n <= k}
        keep.update(snaps)
        self.snaps = keep
        self.sol = sol

    def _offer(self, sol, J, placed, unplaced):
        key = sol.key(self.prob)
        if any(b[1] == key for b in self.best):
            return
        n = sum(self.pk.ctx.part(p.template)["count"] for p in placed)
        # fitting first (L0): more copies placed, then J
        if len(self.best) < BEST_K or (-n, J) < (-self.best[-1][4], self.best[-1][0] - 1e-9):
            H = max((float(p.hi[2]) for p in placed), default=0.0)
            lay = [(self.templates.index(p.template), p.copy, p.R, p.t, p.orient_index) for p in placed]
            # origin (PROVENANCE): chain, its temperature, round, its evaluation count and the move that produced it
            org = (self.cid, float(self.T), self.rnd, self.evals, self._kind or "start")
            self.best = sorted(self.best + [(J, key, Solution(sol.seq, sol.genes, sol.strat, sol.pol), H, n, lay, org)],
                               key=lambda b: (-b[4], b[0]))[:BEST_K]
            self.new_best = True

    def propose(self):
        """a random neighbour of the current solution and the first position it changes; a neighbour that is the same
        solution (identical copies swapped or moved) is skipped, it would decode to the same layout"""
        key0 = self.sol.key(self.prob)
        for _ in range(30):
            kind, sol, k = self._neighbour()
            if sol is None:
                break
            if sol.key(self.prob) != key0:
                return kind, sol, k
        return None, None, None

    def _blocked(self, seq):
        """U-GROUP: the copies of a grouped family are decoded one after the other (at its first copy's position),
        so the family is placed while there is room for it in one plane. Returns (seq, first changed position)."""
        new = _block(self.prob, seq)
        k = next((n for n, (a, b) in enumerate(zip(self.sol.seq, new)) if a != b), len(new))
        return new, k

    def _top_copies(self):
        """copy ids of the current layout's TOP_N highest copies (they set the build height) and of its unplaced ones"""
        placed, unplaced = self.layout
        idx = {id(t): k for k, t in enumerate(self.templates)}
        top = sorted(placed, key=lambda p: -float(p.hi[2]))[:TOP_N]
        out = [self.prob.copy_id(idx[id(p.template)], p.copy) for p in top]
        return out + [self.prob.copy_id(idx[id(t)], c) for t, c in unplaced if id(t) in idx]

    def _neighbour(self):
        prob, sol, rng = self.prob, self.sol, self.rng
        L = len(sol.seq)
        names, weights = zip(*MOVES)
        weights = [TOP_MOVE if n == "top" else w for n, w in MOVES]
        for _ in range(30):
            kind = rng.choices(names, weights)[0]
            seq, genes, strat, pol = list(sol.seq), list(sol.genes), sol.strat, list(sol.pol)
            if kind == "top" and L > 1:
                # a copy at the build top (or left out) earlier in the order, or in another orientation: the moves
                # above are uniform over the copies, while the height is set by the few at the top
                cs = self._top_copies()
                if not cs:
                    continue
                c = rng.choice(cs)
                n = seq.index(c)
                ch = prob.choices[prob.tmpl[c]]
                if n > 0 and (len(ch) < 2 or rng.random() < 0.5):
                    j = rng.randrange(n)
                    seq, k = self._blocked(seq[:j] + [c] + seq[j:n] + seq[n + 1:])
                    if k >= L:
                        continue
                    return kind, Solution(seq, genes, strat, pol), k
                if len(ch) < 2:
                    continue
                g = rng.choice([x for x in ch if x != genes[c]])
                fam = prob.family(prob.tmpl[c]) if prob.grouped[prob.tmpl[c]] else [c]
                for f in fam:
                    genes[f] = g
                pos = {cc: m for m, cc in enumerate(seq)}
                return kind, Solution(seq, genes, strat, pol), min(pos[f] for f in fam)
            if kind == "swap" and L > 1:
                i, j = sorted(rng.sample(range(L), 2))
                a, b = seq[i], seq[j]
                if prob.tmpl[a] == prob.tmpl[b] and genes[a] == genes[b] and pol[a] == pol[b]:
                    continue
                seq[i], seq[j] = b, a
                seq, k = self._blocked(seq)
                return kind, Solution(seq, genes, strat, pol), k
            if kind == "insert" and L > 1:
                n = rng.choice((1, 1, 2, 3))
                n = min(n, L - 1)
                i = rng.randrange(L - n + 1)
                block, rest = seq[i:i + n], seq[:i] + seq[i + n:]
                j = rng.randrange(len(rest) + 1)
                if j == i:
                    continue
                seq, k = self._blocked(rest[:j] + block + rest[j:])
                return kind, Solution(seq, genes, strat, pol), k
            if kind == "gene":
                cs = [c for c in range(L) if len(prob.choices[prob.tmpl[c]]) > 1]
                if not cs:
                    continue
                c = rng.choice(cs); ti = prob.tmpl[c]
                ch = prob.choices[ti]
                w = [0.7 ** r for r in range(len(ch))]              # low penalties first
                g = rng.choices(ch, w)[0]
                if g == genes[c]:
                    continue
                fam = prob.family(ti) if prob.grouped[ti] else [c]
                for f in fam:
                    genes[f] = g
                pos = {cc: n for n, cc in enumerate(seq)}
                return kind, Solution(seq, genes, strat, pol), min(pos[f] for f in fam)
            if kind == "geneswap":
                pairs = [(a, b) for a in range(L) for b in range(a + 1, L) if prob.tmpl[a] == prob.tmpl[b]
                         and not prob.grouped[prob.tmpl[a]] and genes[a] != genes[b]]
                if not pairs:
                    continue
                a, b = rng.choice(pairs)
                genes[a], genes[b] = genes[b], genes[a]
                pos = {cc: n for n, cc in enumerate(seq)}
                return kind, Solution(seq, genes, strat, pol), min(pos[a], pos[b])
            if kind == "policy":
                n = rng.randrange(L)
                c = seq[n]
                pol[c] = (pol[c] + rng.randrange(1, NP)) % NP
                return kind, Solution(seq, genes, strat, pol), n
            if kind == "strategy":
                s2 = rng.choice(prob.strats)
                if s2 == strat:
                    continue
                return kind, Solution(seq, genes, s2, pol), 0
        return None, None, None

    def step(self):
        kind, sol, k = self.propose()
        if sol is None:
            return
        self._kind = kind
        J, layout = self._decode(sol, k)
        dJ = J - self.J
        u = self.rng.random() if dJ > 0 else None
        # fitting first (L0): a move that leaves more copies out is never accepted, one that places more always -
        # several J1 units (500 per level) can outweigh one part's J0; between equal counts Metropolis on J
        dn = _n_unplaced(self.pk, layout) - _n_unplaced(self.pk, self.layout)
        if dn < 0 or (dn == 0 and (u is None or u < math.exp(-dJ / max(self.T, 1e-9)))):
            _, _, snaps, _, _, _ = self._last
            self._accept(sol, k, snaps)
            self.J, self.layout = J, layout
            self.acc[kind] += 1

    def report(self):
        placed, unplaced = self.layout
        out = dict(J=self.J, T=self.T, evals=self.evals, acc=dict(self.acc), t_eval=self.t_eval,
                   height=max((float(p.hi[2]) for p in placed), default=0.0),
                   placed=sum(self.pk.ctx.part(p.template)["count"] for p in placed),
                   best=[(b[0], b[2].seq, b[2].genes, b[2].strat, b[3], b[4], b[5], b[2].pol, b[6]) for b in self.best]
                   if self.new_best else None)
        self.new_best = False
        return out


class Host:
    """the chains of one worker process (or of the main process when there are no workers)"""

    def __init__(self, payload, chain_ids, cancel=None):
        tdata, sdict, ctx, inits, seed = payload["tdata"], payload["settings"], payload["ctx"], payload["inits"], payload["seed"]
        pc.FFT_WORKERS = payload.get("fft_workers", 1)
        self.templates = [pc.template_from_data(d) for d in tdata]
        for t, d in zip(self.templates, tdata):
            t.profiles = dict(d.get("profiles") or {})
            t.ext = dict(d.get("ext") or {})
        self.settings = pc.Settings.from_dict(sdict)
        self.pk = pc.Packer(self.settings, log=None, ctx=ctx, cancel=cancel)
        self.pk.approx = payload["pitch"]                   # expected gaps of the exact packer (pc.Packer.dil_of)
        self.prob = Problem(self.templates, ctx, choices=payload["choices"])
        self.chains = {c: Chain(c, self.prob, self.pk, self.templates, Solution(*inits[c]), seed) for c in chain_ids}
        self.payload, self.fpk = payload, None

    def run(self, temps, steps):
        out = {}
        for c, ch in self.chains.items():
            ch.T = temps[c]
            ch.rnd += 1
            for _ in range(steps):
                ch.step()
            out[c] = ch.report()
        return out

    def first_report(self):
        out = {}
        for c, ch in self.chains.items():
            out[c] = ch.report()
        return out

    def full(self, tasks, deadline=None, kern=None):
        """the finish's share of this worker: candidates (k, seq, genes, strategy, policy[, hints: OPT_COARSE_POSE])
        decoded at full resolution with the exact checks, as the main process does (pc.Packer.run, exact=True), by the
        job's full-resolution templates (payload['full'], built at the first call) with the main process's voxel
        kernels (kern: _kernels; rebuilding them made a worker's first decode 4-6 x slower than the main process's).
        Returns [(k, placements, unplaced, s)]; a decode that reaches the deadline (time mode: the first candidate's
        and the others', as the main process has them) ends the share: (k, None, None, s), the later candidates are
        left out"""
        if self.fpk is None:
            f = self.payload["full"]
            self.ftemplates = [pc.template_from_data(d) for d in f["tdata"]]
            for t, d in zip(self.ftemplates, f["tdata"]):
                t.profiles = dict(d.get("profiles") or {})
                t.ext = dict(d.get("ext") or {})
            self.fpk = pc.Packer(pc.Settings.from_dict(f["settings"]), log=None, ctx=self.payload["ctx"])
        for t, kd in zip(self.ftemplates, kern or []):
            for key, v in kd.items():
                if key not in t.kernels:
                    t.kernels[key] = _unpack_kernel(key, v)
        out = []
        idx = {id(t): k for k, t in enumerate(self.ftemplates)}
        for n, task in enumerate(tasks):
            k, seq, genes, strat, pol = task[:5]
            hints, n_c, J_c = task[5:8] if len(task) > 7 else (None, 0, 0.0)   # OPT_COARSE_POSE: the coarse layout
            td = time.time()
            order, forced, policy = Solution(seq, genes, strat, pol).order(self.prob)
            dl = deadline[0 if n == 0 else 1] if isinstance(deadline, (tuple, list)) else deadline
            try:
                pl, un, how = _rescued(self.fpk, self.ftemplates, order, forced, strat, policy, dl, hints, n_c, J_c)
            except pc.OutOfTime:
                out.append((k, None, None, time.time() - td))
                break
            out.append((k, [(idx[id(p.template)], p.copy, p.R, p.t, p.orient_index, p.abc, p.r, p.gap, p.gap_req, p.turn)
                            for p in pl], [(idx[id(t)], c) for t, c in un], time.time() - td, how))
        return out


def _worker_main(conn, payload, chain_ids):
    try:
        if payload is None:                                  # sent through the pipe (optimize: start() stays short)
            payload = conn.recv()[1]
        host = Host(payload, chain_ids)
        conn.send(("ready", host.first_report()))
        while True:
            msg = conn.recv()
            if msg[0] == "run":
                conn.send(("round", host.run(msg[1], msg[2])))
            elif msg[0] == "full":
                conn.send(("full", host.full(msg[1], msg[2], msg[3] if len(msg) > 3 else None)))
            else:
                break
    except (EOFError, KeyboardInterrupt, BrokenPipeError):
        pass
    except Exception as ex:                                  # report and stop: the main process carries on without
        import traceback
        try:
            conn.send(("error", f"{type(ex).__name__}: {ex}\n{traceback.format_exc()}"))
        except Exception:
            pass


def _send_quiet(conn, msg):
    """send from a helper thread: a child that never reads (killed at its deadline) only ends the thread"""
    try:
        conn.send(msg)
    except (EOFError, OSError):
        pass


def _coarse_payload(pk, templates, ctx, inits, seed, fft_workers):
    """templates prepared on the coarse grid (samples at 2x the pitch; orientations and penalties of the job)"""
    sub = pc.Settings.from_dict(dict(pc.asdict(pk.s), pitch=2.0 * pk.pitch))
    cpk = pc.Packer(sub, log=None, ctx=ctx)
    tdata = []
    for t in templates:
        c = pc.clone_template(t)
        c.pts = None
        cpk.prepare(c)                                       # samples only: the orientations are shared
        d = pc.template_data(c)
        d["profiles"] = {k: v for k, v in t.profiles.items()}
        d["ext"] = {k: v for k, v in t.ext.items()}
        tdata.append(d)
    return dict(tdata=tdata, settings=pc.asdict(sub), ctx=ctx, inits=inits, seed=seed, fft_workers=fft_workers, pitch=pk.pitch)


def _kernels(templates):
    """the voxel kernels the main process has built (Packer.kernel: the kernel with its cavity model, origin, centre,
    hash, layer counts, and the XY columns), per template, the kernels as packed bits: the expensive part of a
    full-resolution decode that a worker would otherwise repeat"""
    out = []
    for t in templates:
        kd = {}
        for key, v in t.kernels.items():
            if isinstance(key, (int, np.integer)):
                kd[key] = (np.packbits(v[0], axis=None), v[0].shape) + tuple(v[1:])
            elif isinstance(key, tuple) and key[0] == "col":
                kd[key] = v
        out.append(kd)
    return out


def _unpack_kernel(key, v):
    if isinstance(key, (int, np.integer)):
        bits, shape = v[0], v[1]
        return (np.unpackbits(bits, count=int(np.prod(shape))).reshape(shape).astype(bool),) + tuple(v[2:])
    return v


def _full_payload(pk, templates):
    """the job's full-resolution templates (surface samples at the exact packer's pitch; no kernels, no CAD shape, no
    FCL model) and settings: a worker decodes its share of the finish with them (Host.full)"""
    tdata = []
    for t in templates:
        d = pc.template_data(t)
        d["profiles"] = {k: v for k, v in t.profiles.items()}
        d["ext"] = {k: v for k, v in t.ext.items()}
        tdata.append(d)
    return dict(tdata=tdata, settings=pc.asdict(pk.s))


def _block(prob, seq):
    """seq with the copies of every grouped family moved to the position of its first copy (in their order)"""
    out, seen = [], set()
    for c in seq:
        ti = prob.tmpl[c]
        if not prob.grouped[ti]:
            out.append(c)
        elif ti not in seen:
            seen.add(ti)
            out.extend(c2 for c2 in seq if prob.tmpl[c2] == ti)
    return out


def _initial(prob, templates, settings, order0, placed, seed, C):
    """start solutions: the greedy run (order, its orientations, strategy 0, full pull), the order by size, then
    shuffles with a random strategy and random placement policies"""
    genes = [prob.choices[ti][0] for ti in prob.tmpl]
    for p in placed:
        ti = templates.index(p.template)
        c = prob.copy_id(ti, p.copy)
        g = p.orient_index if p.orient_index < (p.template.n_free or len(p.template.orients)) else \
            (p.template.spin_base or {}).get(p.orient_index, prob.choices[ti][0])
        genes[c] = g if pc.in_lock(p.template, g) else prob.choices[ti][0]   # a relaxed copy: the decoder's fallback
    for ti, g in enumerate(prob.grouped):                     # a family shares the gene of its first copy
        if g:
            fam = prob.family(ti)
            for c in fam:
                genes[c] = genes[fam[0]]
    count = {}
    seq0 = []
    for ti in order0:
        count[ti] = count.get(ti, 0) + 1
        seq0.append(prob.copy_id(ti, count[ti]))
    out = [(_block(prob, seq0), genes, 0)]
    orders = pc.make_orders(templates, settings, max(2, C))
    rng = random.Random(seed)
    for k in range(1, C):
        if k < len(orders):
            count, seq = {}, []
            for ti in orders[k]:
                count[ti] = count.get(ti, 0) + 1
                seq.append(prob.copy_id(ti, count[ti]))
        else:
            seq = list(seq0); rng.shuffle(seq)
        seq = _block(prob, seq)
        if k == 1:
            out.append((seq, list(genes), 0))
        else:                                             # half of the copies with a random placement policy
            out.append((seq, list(genes), rng.choice(prob.strats), [rng.randrange(NP) if rng.random() < 0.5 else 0
                                                                     for _ in genes]))
    return out


def optimize(pk, templates, ctx, order0, placed, unplaced, budget, log=print, progress=None, cancel=None, frames=None,
             seed=0, max_rounds=None, workers=None, evals=0, t_full=None, init=None):
    """Parallel tempering from the greedy layout (placed, unplaced; decoded from order0). Returns (placed, unplaced,
    info) at full resolution - the greedy layout itself if nothing better was found.
    budget   s for the whole stage; the search stops early enough to leave t_full (the expected time of one
             full-resolution decode, default 0.2 x budget, at most half the budget) for the finish. In time mode a
             worker round still running at the end of the budget stops the search, and a decode of the finish stops
             there (pc.OutOfTime; the first candidate gets the reserve once more): the best layout so far is kept,
             info['finish_stopped'] names the candidate
    init     (seq, genes, strategy, policy): the solution that placed / unplaced were decoded from, instead of the
             greedy run - chain 0 starts from it (knapsack_core.pack: a relaxed step continues from the previous
             search's best). info['best_solution'] is the solution of the returned layout, its genes as rotation
             matrices (a relaxed step re-indexes the orientations), with t_decode, the longest full-resolution decode
             of the finish (None if none ran); engine-internal, pack() pops it before the summary
    evals    > 0: the search stops after this many decoder evaluations (whole rounds) instead of the time budget, and
             every best candidate is decoded at full resolution - the result is then the same for a seed on any machine,
             under any load and for any number of worker processes. The wall clock is only a safety cap (EVALS_CAP x
             budget); info['stopped_by'] says 'time cap' when it fired. A time-budget run can be replayed with
             evals = its info['evaluations'] (it runs whole rounds too; a candidate the time budget skipped in the
             finish is decoded in the replay) unless its first round was shortened (info['first_round_steps']: in time
             mode the first round, too, has to end within the search time, judged by the start-up decodes).
    info['trace'] holds full-resolution J only (the greedy layout, then every better candidate of the finish): it is
    the best so far by (copies placed, J) - J never rises at the same number of copies placed. info['trace_coarse'] is
    the best J of the coarse decoder per round, starting with the greedy solution decoded on the coarse grid (another
    scale: 2x the pitch, expected gaps)."""
    log = log or (lambda *a: None)
    t0 = time.time()
    s = pk.s
    J_greedy = objective(placed, unplaced, ctx)[0]
    prob = Problem(templates, ctx, pk=pk)
    L = len(prob.tmpl)
    C = max(1, int(s.attempts or 1))
    ncpu = os.cpu_count() or 1
    nproc = max(1, min(C, int(workers or s.workers or ncpu), ncpu))
    evals = max(0, int(evals or 0))
    info = dict(method="parallel tempering", chains=C, processes=nproc, evaluations=0, rounds=0, runtime_s=0.0,
                J_greedy=round(J_greedy, 3), J_optimizer=round(J_greedy, 3), J_final=round(J_greedy, 3),
                improved=False, trace=[], trace_coarse=[], moves_accepted={}, budget_s=round(budget, 1), seed=int(seed),
                evaluations_budget=evals or None, stopped_by=None)
    H_g = max((float(p.hi[2]) for p in placed), default=0.0)
    n_g = sum(ctx.part(p.template)["count"] for p in placed)
    info["trace"].append([0.0, round(J_greedy, 3), round(H_g, 1), n_g])
    if PROVENANCE:                                       # no search (yet): the start layout
        info["provenance"] = dict(source="start", start="greedy" if init is None else "previous best", candidate=None)
    if L < 2 or budget <= 0:
        return placed, unplaced, info
    inits = _initial(prob, templates, s, order0, placed, seed, C)
    if init is not None:                                 # chain 0 starts from the solution `placed` was decoded from
        inits[0] = (list(init[0]), list(init[1]), int(init[2]), list(init[3]))
    payload = _coarse_payload(pk, templates, ctx, inits, seed, max(1, ncpu // nproc))
    payload["choices"] = prob.choices
    if nproc > 1:
        payload["full"] = _full_payload(pk, templates)
    steps = int(np.clip(round(96 / L), 2, 12))
    # the finish's time: one greedy decode (t_full), twice that when the workers decode side by side with this process
    # (the CPUs are shared: the owner's build of 2026-12-07 16:46 - 150 parts, a 300 s budget - kept the greedy
    # layout after 380 s, most likely every full-resolution decode cut by the budget); at most half of the budget
    reserve = float(np.clip(0.2 * budget if t_full is None else t_full * (2.0 if nproc > 1 else 1.0), 0.0, 0.5 * budget))
    t_search = budget - reserve                          # time mode: rounds end by then; the finish gets the rest
    t_cap = EVALS_CAP * budget                           # evaluation mode: safety cap of the wall clock
    log(f"  optimizer: parallel tempering, {C} chains in {nproc} process{'es' if nproc > 1 else ''}, "
        + (f"{evals} evaluations (time cap {t_cap:.0f} s)" if evals else f"budget {budget:.0f} s (search {t_search:.0f} s)")
        + f", {steps} moves per chain and round, coarse voxel {2 * pk.pitch:.2f} mm, seed {seed}")
    procs, conns, host = [], [], None
    ready = set()                                       # workers that have their payload (sent their first report)
    busy = set()                                        # workers with a message not answered yet (a round, a finish share)
    stop_now = []                                       # cancel: the workers are terminated, not waited for
    owner = {c: c % nproc for c in range(C)}
    dead = set()                                        # workers that failed: their chains are dropped
    why_dead = {}                                       # worker -> why it failed (the finish record)
    last = {}                                           # the latest report of every chain
    best = (float("inf"), None)                          # (J, entry)
    best_k = []
    rnd_n = 0
    key_greedy = Solution(*inits[0]).key(prob)
    ladder = []                                         # the temperatures, coldest first (fixed unless
                                                        # OPT_ADAPTIVE_LADDER; the chains swap them)
    swaps = {}                                          # (rank, rank + 1) -> [tried, accepted, forced by fitting first]
    exact = {}                                          # OPT_EXACT_PEEK: solution key -> its full-resolution decode
    peeks = []                                          # ... [(entry, key, round, (J, placed, unplaced, s) or None)]
    t_peek = []                                         # ... s per peek (time mode: the next one only if it fits)
    rej = {}                                            # OPT_ADAPTIVE_LADDER: lower rank -> [expected rejections,
                                                        # tries]
    ladder0 = []                                        # ... the ladder at the start

    def take(reps):
        nonlocal best
        for c in sorted(reps):                           # chain order: the same for any number of processes
            for b in reps[c]["best"] or []:
                key = _bkey(prob, b)
                # distinct: another key with the very same J (and as many copies placed) is almost always the same
                # layout (genes or order changes that the decoder maps to identical placements) - not worth a
                # full-resolution decode
                if all(e[1] != key and (abs(e[0] - b[0]) > J_SAME or e[2][5] != b[5]) for e in best_k):
                    best_k.append((b[0], key, b))
            best_k.sort(key=lambda e: (-e[2][5], e[0]))            # fitting first (L0): more placed, then J
            # (a larger pool for the diverse finish and beside the peeks, which the finish does not decode again)
            del best_k[(POOL_K if OPT_DIVERSE_FINISH or OPT_EXACT_PEEK else BEST_K) + 1:]
        if best_k and (best[1] is None or (-best_k[0][2][5], best_k[0][0]) < (-best[1][5], best[0] - 1e-9)):
            best = (best_k[0][0], best_k[0][2])
            return True
        return False

    def fail(w, why):
        dead.add(w)
        why_dead[w] = str(why)
        n = sum(1 for c in owner if owner[c] == w)
        log(f"  optimizer: worker {w + 1} failed ({why}) - its {n} chain{'s are' if n != 1 else ' is'} dropped")

    def receive(w, deadline=None):
        """the next message of worker w; None when it died, reported an error or missed the deadline"""
        cn = conns[w]
        while not cn.poll(0.2):
            if cancel and cancel():
                raise pc.Cancelled()
            if not procs[w].is_alive():
                fail(w, "process died")
                return None
            if deadline is not None and time.time() > deadline:
                fail(w, f"no answer after {deadline - t0:.0f} s")
                procs[w].terminate()
                return None
        try:
            tag, data = cn.recv()
        except (EOFError, OSError) as ex:
            fail(w, type(ex).__name__)
            return None
        busy.discard(w)
        if tag == "error":
            fail(w, data.strip().splitlines()[-1] if data.strip() else "error")
            return None
        return data

    def gather(reps):
        for c, r in reps.items():
            last[c] = r
        return reps

    def full_decode(b, deadline):
        """a reported solution b decoded at full resolution with the exact checks in this process (the finish, the
        peeks): (J, placed, unplaced, s); OPT_COARSE_POSE: with the coarse poses of its copies (pc.OutOfTime at the
        deadline)"""
        sol = Solution(b[1], b[2], b[3], b[7])
        order, forced, policy = sol.order(prob)
        td = time.time()
        pl, un, how = _rescued(pk, templates, order, forced, sol.strat, policy, deadline,
                               _hints(b) if OPT_COARSE_POSE else None, b[5], b[0])
        return objective(pl, un, ctx)[0], pl, un, time.time() - td, how

    def peek_due(el):
        """OPT_EXACT_PEEK: (entry, key) of the search's coarse best to decode before this round, or None - every
        PEEK_EVERY rounds a solution not decoded yet; time mode: only while it ends within the search time (one
        process: with the round after it)"""
        if not OPT_EXACT_PEEK or rnd_n == 0 or rnd_n % PEEK_EVERY or best[1] is None:
            return None
        key = _bkey(prob, best[1])
        if key == key_greedy or key in exact:
            return None
        if not evals:
            t_pk = max(t_peek) if t_peek else (t_full if t_full is not None else reserve)
            if el + t_pk + (0.0 if nproc > 1 else t_round) > t_search:
                return None
        return best[1], key

    def peek(task):
        """OPT_EXACT_PEEK: decode the search's coarse best at full resolution now and keep it for the finish's choice
        (beside the workers' round: this process's share of the CPUs; time mode: by the end of the search time)"""
        b, key = task
        fw = pc.FFT_WORKERS
        if nproc > 1:
            pc.FFT_WORKERS = max(1, ncpu - nproc * int(payload.get("fft_workers", 1)))
        try:
            r = full_decode(b, None if evals else t0 + t_search)
        except pc.OutOfTime:
            r = None
        finally:
            pc.FFT_WORKERS = fw
        exact[key] = r
        peeks.append((b, key, rnd_n, r))
        if r is None:
            t_peek.append(max(0.0, t_search - (time.time() - t0)))
            log(f"  optimizer: round {rnd_n}: the full-resolution peek at the coarse best was cut by the search time")
            return
        t_peek.append(r[3])
        log(f"  optimizer: round {rnd_n}: coarse best (J {b[0]:.2f}, {b[5]} placed) at full resolution: J {r[0]:.2f}, "
            f"{sum(ctx.part(p.template)['count'] for p in r[1])} placed ({r[3]:.1f} s)")

    def adapt():
        """OPT_ADAPTIVE_LADDER: the inner temperatures moved toward the ladder on which every neighbouring pair has
        the same expected swap rejection (Syed et al. 2022, schedule update: the communication barrier - the
        cumulative rejection, piecewise linear in the inverse temperature - cut into equal parts), by LADDER_DAMP; the
        coldest and the hottest stay, every chain keeps its rank"""
        n = len(ladder)
        if n < 3:
            return
        r = [(rej.get(a, (0.0, 0))[0] + LADDER_PRIOR) / (rej.get(a, (0.0, 0))[1] + 1.0) for a in range(n - 1)]
        x = 1.0 / np.asarray(ladder, float)                # inverse temperatures, coldest (largest) first
        lam = np.r_[0.0, np.cumsum(r)]                    # the barrier at each rung (rises: the prior keeps r > 0)
        xn = x + LADDER_DAMP * (np.interp(lam[-1] * np.arange(n) / (n - 1), lam, x) - x)
        xn[0], xn[-1] = x[0], x[-1]
        rank = {c: _rank(ladder, temps[c]) for c in temps}
        ladder[:] = [float(v) for v in np.sort(1.0 / xn)]
        for c in temps:
            temps[c] = ladder[rank[c]]
        rej.clear()

    decoded, decoded_procs = None, []

    def finish(use_workers):
        """the finish: the best solutions (best_k, the greedy solution itself is the greedy layout: not decoded again)
        at full resolution with the exact gap check - candidate k on process k mod (1 + live workers), this process
        first (candidate 1, the search's best, here). Time mode: a decode ends with the budget (the first candidate of
        each process with the reserve once more), a share whose next decode would not end in time stops. Evaluation mode: every
        candidate is decoded, a failed worker's here. Returns (candidates, {k: (J, placed, unplaced, s) or None})."""
        info.update(evaluations=sum(r["evals"] for r in last.values()), rounds=rnd_n)
        avail = [e for e in best_k if exact.get(e[1]) is None]   # OPT_EXACT_PEEK: a peeked one is decoded already
        if OPT_DIVERSE_FINISH:
            cands = [e[2] for e in _diverse([e for e in avail if e[1] != key_greedy], BEST_K, L)]
        else:
            cands = [e[2] for e in avail[:BEST_K] if e[1] != key_greedy]
        live = [w for w in range(nproc) if use_workers and nproc > 1 and w in ready and w not in dead]
        slots = [None] + live
        share = {k: slots[k % len(slots)] for k in range(len(cands))}
        decoded_procs[:] = [len({share[k] for k in share}) if share else 1]
        c0 = info["trace_coarse"][0][1] if info["trace_coarse"] else float("nan")
        log(f"  optimizer: {info['evaluations']} evaluations in {rnd_n} rounds, coarse J {c0:.2f} -> {best[0]:.2f}; "
            f"decoding the best {len(cands)} at full resolution in {decoded_procs[0]} process"
            f"{'es' if decoded_procs[0] > 1 else ''}"
            + (f" ({len(peeks)} more decoded during the search)" if peeks else ""))
        rows = info.setdefault("finish_rows", {})          # candidate -> [coarse J, full J, s, status] (the report)
        for k in share:
            rows[k] = [round(float(cands[k][0]), 3), None, None, "skipped"]
        sent = []
        kern = _kernels(templates) if live else None
        for w in live:
            tasks = [(k, cands[k][1], cands[k][2], cands[k][3], cands[k][7])
                     + ((_hints(cands[k]), cands[k][5], cands[k][0]) if OPT_COARSE_POSE else ())
                     for k in sorted(share) if share[k] == w]
            if tasks:
                try:
                    # time mode: a worker's first candidate has the reserve once more, as this process's first one
                    # (they run side by side: the finish still ends by then), the later ones the budget
                    conns[w].send(("full", tasks, None if evals else (t0 + budget + reserve, t0 + budget), kern))
                    sent.append(w)
                    busy.add(w)
                except (BrokenPipeError, OSError) as ex:
                    fail(w, type(ex).__name__)
                    for k in share:                      # its candidates were never sent
                        if share[k] == w:
                            rows[k][3] = "failed"
        res, t_dec = {}, 0.0

        def here(k, first):
            td = time.time()
            try:
                # time mode: the decode itself ends with the budget - the first candidate, the search's result, with
                # its reserve once more (a decode that leaves many copies out searches every orientation, the
                # cavities and the relaxed fallback for each of them: many times the expected decode)
                res[k] = full_decode(cands[k], None if evals else t0 + budget + (reserve if first else 0.0))
            except pc.OutOfTime:
                info["finish_stopped"] = f"candidate {k + 1} (budget)"
                log(f"    candidate {k + 1}: stopped at the end of the budget after {time.time() - td:.1f} s")
                res[k] = None
                rows[k][2:] = [round(time.time() - td, 1), "stopped"]
                return None
            return res[k][3]
        # this process decodes beside the workers: its FFTs take its share of the CPUs, not all of them (oversubscribed,
        # every decode slows down and the first one can miss even its reserve)
        fftw0 = pc.FFT_WORKERS
        if sent:
            pc.FFT_WORKERS = max(1, ncpu // (1 + len(sent)))
        try:
            for n, k in enumerate(sorted(k for k in share if share[k] is None)):
                # time mode: a candidate only while it ends within the budget (the last decode's time); the first one
                # has the reserve - it is skipped when the search ran past its end by more than half of that (a slow
                # start-up): the greedy layout is already a valid full-resolution result
                el = time.time() - t0
                if not evals and (el + t_dec > budget if n > 0 else el > t_search + 0.5 * reserve):
                    log(f"    candidate {k + 1} and later ones of this process: skipped (budget)")
                    break
                if cancel and cancel():
                    raise pc.Cancelled()
                got = here(k, n == 0)
                if got is None:
                    break
                t_dec = got
        finally:
            pc.FFT_WORKERS = fftw0
        for w in sent:
            got = receive(w, None if evals else t0 + budget + reserve + FULL_GRACE)
            if got is None:                              # the worker failed or missed its deadline: its share
                for k in share:
                    if share[k] == w and rows[k][3] == "skipped":
                        rows[k][3] = "stopped" if why_dead.get(w, "").startswith("no answer") else "failed"
            for k, pld, und, tdk, *how in got or []:
                if pld is None:
                    res[k] = None
                    info["finish_stopped"] = f"candidate {k + 1} (budget)"
                    rows[k][3] = "stopped"
                    continue
                pl, un = pc._rebuild(pk, templates, (pld, und, None))
                res[k] = (objective(pl, un, ctx)[0], pl, un, tdk, how[0] if how else None)
        if evals:                                        # reproducible: every candidate, a failed worker's here
            for k in range(len(cands)):
                if k not in res:
                    here(k, False)
        for k, v in res.items():
            if v is not None:
                rows[k][1:] = [round(float(v[0]), 3), round(float(v[3]), 1), "decoded"] + ([v[4]] if v[4] else [])
        return cands, res
    try:
        if nproc > 1:
            import multiprocessing as mp
            mctx = mp.get_context("spawn")
            for w in range(nproc):
                a, b = mctx.Pipe()
                # the payload (MBs) goes through the pipe: as a process argument start() writes it to the child and
                # blocks until the child has imported its main module - the children would start one after another,
                # and a slow start-up (a loaded machine, a main module without its __main__ guard that re-runs a
                # whole job) would hold the optimizer far past its budget, before any deadline is checked
                pr = mctx.Process(target=_worker_main, args=(b, None, [c for c in range(C) if owner[c] == w]), daemon=True)
                pr.start(); procs.append(pr); conns.append(a)
            for cn in conns:
                threading.Thread(target=_send_quiet, args=(cn, ("payload", payload)), daemon=True).start()
            reports = {}
            for w in range(nproc):                       # start-up: bounded by the search time (cap in evaluation mode)
                got = receive(w, t0 + (t_cap if evals else t_search))
                if got is not None:
                    ready.add(w)
                reports.update(got or {})
        else:
            host = Host(payload, list(range(C)), cancel=cancel)
            reports = host.first_report()
        if not reports:
            raise RuntimeError("no optimizer chain started")
        gather(reports)
        # temperatures from the continuous terms only: 5 % of r of the greedy layout, as a J difference (x the slope of
        # Js); the L1 units and the unplaced parts are no part of the scale. T_hi <= 0.05 x SOFT_CAP / 4, so the
        # hottest chain accepts a move that costs an L1 unit (>= 200 against Js < 150) with p <= exp(-50 / 1.875)
        r0 = objective(placed, unplaced, ctx, detail=True)[2]["r"]
        T_hi = max(0.02, 0.05 * r0 * (pc.SOFT_CAP / (pc.SOFT_CAP + r0)) ** 2); T_lo = T_hi / 50.0
        temps = {c: (T_lo * (T_hi / T_lo) ** (k / (C - 1)) if C > 1 else T_lo) for k, c in enumerate(range(C))}
        ladder[:] = sorted(temps.values())
        ladder0[:] = ladder
        rng = random.Random(seed)
        if 0 in reports:                                 # chain 0 starts from the greedy solution
            info["trace_coarse"].append([round(time.time() - t0, 2), round(reports[0]["J"], 3), round(reports[0]["height"], 1),
                                         reports[0]["placed"]])
        take(reports)
        t_round, n_first, last_imp = 0.0, steps, 0
        if not evals:                                    # time mode: the first round ends in time too - its length
            per_step = max((sum(r.get("t_eval", 0.0) / max(1, r["evals"]) for c, r in last.items() if owner[c] == w)
                            for w in range(nproc) if w not in dead), default=0.0)    # from the start-up decodes
            n_first = int(np.clip((t_search - (time.time() - t0)) / max(per_step, 1e-6), 0, steps))
            t_round = per_step * n_first
            if n_first < steps:                          # a shorter first round (or none)
                info["first_round_steps"] = n_first
        while True:
            el = time.time() - t0
            ev = sum(r["evals"] for r in last.values())
            if max_rounds is not None and rnd_n >= max_rounds:
                info["stopped_by"] = "rounds"
                break
            if evals:
                if ev >= evals:
                    info["stopped_by"] = "evaluations"
                    break
                if el > t_cap:
                    info["stopped_by"] = "time cap"
                    log(f"  optimizer: the time cap ({t_cap:.0f} s) stopped the search after {ev} of {evals} evaluations "
                        f"- this run is not reproducible")
                    break
            elif el + t_round > t_search or (rnd_n == 0 and n_first < 1):   # the next round would end too late
                info["stopped_by"] = "time"
                break
            elif rnd_n - last_imp >= max(STALL_ROUNDS, rnd_n // 2):   # converged: the rest of the budget is saved
                info["stopped_by"] = "stagnation"
                break
            n_steps = n_first if rnd_n == 0 else steps
            if cancel and cancel():
                raise pc.Cancelled()
            pt = peek_due(el)                            # OPT_EXACT_PEEK: before this round (beside it, with workers)
            if pt is not None and nproc == 1:
                peek(pt)
            tr0 = time.time()
            if nproc > 1:
                for w, cn in enumerate(conns):
                    if w not in dead:
                        try:
                            cn.send(("run", {c: temps[c] for c in range(C) if owner[c] == w}, n_steps))
                            busy.add(w)
                        except (BrokenPipeError, OSError) as ex:
                            fail(w, type(ex).__name__)
                if pt is not None:                       # this process is idle while they run the round
                    peek(pt)
                reports = {}
                for w in range(nproc):                   # time mode: a round that runs past the budget ends the search
                    if w not in dead:
                        reports.update(receive(w, None if evals else t0 + budget) or {})
                if not reports:
                    if not evals and time.time() > t0 + budget:
                        info["stopped_by"] = "time"
                        break
                    raise RuntimeError("every optimizer worker failed")
            else:
                reports = host.run(temps, n_steps)
            t_round = (time.time() - tr0) * steps / max(1, n_steps)   # a full round (the first may have been shorter)
            gather(reports)
            rnd_n += 1
            improved = take(reports)
            if improved:
                last_imp = rnd_n
            # replica exchange: neighbouring temperatures swap their chains with the Metropolis criterion, fitting
            # first as in Chain.step: the chain that places more copies always takes the colder temperature
            ordr = sorted(reports, key=lambda c: temps[c])
            if OPT_ADAPTIVE_LADDER and C > 2 and len(ordr) == C:
                for a in range(C - 1):                   # every neighbouring pair, tried or not (Syed et al. 2022)
                    ca, cb = ordr[a], ordr[a + 1]
                    if reports[ca]["placed"] == reports[cb]["placed"]:
                        d = (1.0 / temps[ca] - 1.0 / temps[cb]) * (reports[ca]["J"] - reports[cb]["J"])
                        e = rej.setdefault(a, [0.0, 0])
                        e[0] += 1.0 - math.exp(min(0.0, d))
                        e[1] += 1
            for a in range(rnd_n % 2, len(ordr) - 1, 2):
                ca, cb = ordr[a], ordr[a + 1]
                d = (1.0 / temps[ca] - 1.0 / temps[cb]) * (reports[ca]["J"] - reports[cb]["J"])
                u = rng.random() if d < 0 else None
                dn = reports[ca]["placed"] - reports[cb]["placed"]
                sw = swaps.setdefault((_rank(ladder, temps[ca]), _rank(ladder, temps[cb])), [0, 0, 0])
                sw[0] += 1
                if dn < 0 or (dn == 0 and (u is None or u < math.exp(d))):
                    temps[ca], temps[cb] = temps[cb], temps[ca]
                    sw[1] += 1
                    sw[2] += int(dn < 0)
            if OPT_ADAPTIVE_LADDER and rnd_n % LADDER_EVERY == 0:
                adapt()
            ev = sum(r["evals"] for r in last.values())
            bJ, bE = best
            info["trace_coarse"].append([round(time.time() - t0, 2), round(bJ, 3), round(bE[4], 1), bE[5]])
            if improved and frames is not None:
                frames.layout("optimizing", _pseudo(templates, bE[6]), dict(J=round(bJ, 3), height_mm=round(bE[4], 1), placed=bE[5]))
            if progress:
                progress(dict(stage="optimizing", index=ev if evals else int(time.time() - t0),
                              total=evals if evals else int(max(1, budget)), part=f"best J {bJ:.1f} (coarse)",
                              J=round(bJ, 3), J_scale="coarse", height_mm=round(bE[4], 1), evaluations=ev, round=rnd_n,
                              elapsed_s=round(time.time() - t0, 1), budget_s=round(budget, 1)))
        info.update(temperatures=[round(temps[c], 3) for c in range(C)])
        decoded = finish(True)                       # the workers decode their share before they stop
    except pc.Cancelled:
        stop_now.append(True)
        raise
    except Exception as ex:                              # the search stops; the layouts found so far are still decoded
        info["error"] = f"{type(ex).__name__}: {ex}"
        info["stopped_by"] = info["stopped_by"] or "error"
        log(f"  optimizer: search stopped by an error ({info['error']}) - finishing with the best layouts found so far")
    finally:
        for w, cn in enumerate(conns):
            # its payload may still be on the way (no message after it), it is busy (a finish share of full-resolution
            # decodes takes seconds: 'stop' would be read only after it) or the job was cancelled: terminated at once
            if w not in ready or w in busy or stop_now:
                procs[w].terminate()
                continue
            try:
                cn.send(("stop",))
            except Exception:
                pass
        for pr in procs:
            pr.join(timeout=2.0)
            if pr.is_alive():
                pr.terminate()
    if decoded is None:                                  # the search failed: the finish in this process alone
        decoded = finish(False)
    if dead and evals:
        log("  optimizer: a worker failed - this run is not reproducible")
    acc_tot = {}
    for r in last.values():
        for k, v in r["acc"].items():
            acc_tot[k] = acc_tot.get(k, 0) + v
    info.update(evaluations=sum(r["evals"] for r in last.values()), rounds=rnd_n, moves_accepted=acc_tot)
    cands, res = decoded
    rows = info.setdefault("finish_rows", {})
    for b, key, rnd, r in peeks:                         # OPT_EXACT_PEEK: the peeks join the choice, after the finish
        k = len(cands)
        cands.append(b)
        res[k] = r
        rows[k] = [round(float(b[0]), 3)] + ([None, None, "stopped"] if r is None else
                                             [round(float(r[0]), 3), round(float(r[3]), 1), "decoded"]) \
            + [f"peek {rnd}" + (f", {r[4]}" if r is not None and r[4] else "")]
    out = (J_greedy, placed, unplaced)
    nu = lambda un: sum(ctx.part(t)["count"] for t, _ in un)
    best_sol = Solution(*inits[0])                       # the solution of the layout returned (the greedy one so far)
    win_k = None                                         # the finish candidate that won (None: the start layout kept)
    t_dec_max = None
    for k in sorted(res):                                # candidate order: the same choice for any number of processes
        if res[k] is None:
            continue
        J, pl, un, t_dec = res[k][:4]
        b = cands[k]
        t_dec_max = max(t_dec_max or 0.0, t_dec)
        H = max((float(p.hi[2]) for p in pl), default=0.0)
        log(f"    candidate {k + 1}: coarse J {b[0]:.2f} -> full resolution J {J:.2f} ({len(pl)} placed, height {H:.1f} mm, "
            f"{t_dec:.1f} s)")
        if (nu(un), J) < (nu(out[2]), out[0] - 1e-9):          # fitting first (L0): fewer unplaced, then J
            out = (J, pl, un)
            best_sol = Solution(b[1], b[2], b[3], b[7])
            win_k = k
            info["trace"].append([round(time.time() - t0, 2), round(J, 3), round(H, 1), sum(ctx.part(p.template)["count"] for p in pl)])
    # P-NEST large cavities (knapsack_core.CAVITY_J_TOL): J has no term for a nest, so of the layouts within the
    # tolerance of the lowest J - the start layout and the decoded candidates that leave as few copies out - the one
    # with the most copies in large cavities is taken (the lower J among equals, then the earlier one)
    tol = float(pc.CAVITY_J_TOL or 0.0)
    tol_h = max(tol, float(pc.CAVITY_J_TOL_H or 0.0))    # the wider bound of a layout that is not higher
    if tol_h > 0 and pc.CAVITY_PREFER and getattr(pk.s, "nest_cavities", True):
        J_low, n_low = out[0], nu(out[2])
        top = lambda pl: max((float(p.hi[2]) for p in pl), default=0.0)
        H_low = top(out[1])
        field = [(None, J_greedy, placed, unplaced)] + [(k, res[k][0], res[k][1], res[k][2]) for k in sorted(res)
                                                        if res[k] is not None]
        field = [e for e in field if nu(e[3]) == n_low and (
            e[1] <= J_low + tol * abs(J_low) + 1e-9
            or (e[1] <= J_low + tol_h * abs(J_low) + 1e-9 and top(e[2]) <= H_low + 1e-6))]
        if len(field) > 1:
            nest = [len(pk.cavity_guests(e[2])) for e in field]
            n_win = len(pk.cavity_guests(out[1]))
            j = min(range(len(field)), key=lambda a: (-nest[a], field[a][1], a))
            if nest[j] > n_win:
                k, J, pl, un = field[j]
                tol_j = tol if J <= J_low + tol * abs(J_low) + 1e-9 else tol_h
                log(f"    large cavities: {'the start layout' if k is None else f'candidate {k + 1}'} taken - {nest[j]} "
                    f"copies in large cavities against {n_win}, J {J:.2f} against {J_low:.2f} (within {100 * tol_j:g} %"
                    f"{'' if tol_j == tol else ', not higher'})")
                info["nest_choice"] = dict(candidate=None if k is None else k + 1, nested=int(nest[j]), J=round(float(J), 3),
                                           nested_lowest_J=int(n_win), lowest_J=round(float(J_low), 3), tolerance=tol_j,
                                           height=round(top(pl), 1), height_lowest_J=round(H_low, 1))
                out, win_k = (J, pl, un), k
                best_sol = Solution(*inits[0]) if k is None else Solution(cands[k][1], cands[k][2], cands[k][3], cands[k][7])
    fr = info.pop("finish_rows", {})
    # per candidate: [k, coarse J, full-resolution J (None: not decoded), s, decoded | stopped (budget) | skipped]
    info["finish"] = dict(candidates=len(cands), decoded=sum(1 for v in res.values() if v is not None),
                          processes=decoded_procs[0] if decoded_procs else 1, reserve_s=round(reserve, 1),
                          rows=[[k + 1] + fr[k] for k in sorted(fr)])
    if peeks:
        info["finish"]["peeks"] = len(peeks)
    J_opt, placed_o, unplaced = out
    # the returned layout's solution, its genes as rotation matrices: a relaxed step re-indexes the orientation lists
    info["best_solution"] = dict(seq=list(best_sol.seq), tmpl=list(prob.tmpl), strat=int(best_sol.strat),
                                 pol=list(best_sol.pol), t_decode=t_dec_max,
                                 R=[np.array(templates[prob.tmpl[c]].orients[g]) for c, g in enumerate(best_sol.genes)])
    info.update(J_optimizer=round(J_opt, 3), improved=placed_o is not placed, runtime_s=round(time.time() - t0, 1))
    if PROVENANCE:
        info["provenance"] = _provenance(cands, res, win_k, best_sol, ladder, swaps, last, temps if ladder else {},
                                         "greedy" if init is None else "previous best", J_greedy)
        if OPT_ADAPTIVE_LADDER and ladder0:
            info["provenance"]["ladder_start"] = [_sig(T) for T in ladder0]
        if info.get("nest_choice"):                      # the layout returned is not the one with the lowest J
            info["provenance"]["nest_choice"] = dict(info["nest_choice"])
    placed = placed_o
    log(f"  optimizer: J {J_greedy:.2f} (greedy) -> {J_opt:.2f}{'' if info['improved'] else ' (greedy layout kept)'} in "
        f"{info['runtime_s']} s (stopped by {info['stopped_by'] or '-'})")
    if PROVENANCE:
        log("  optimizer: " + provenance_line(info["provenance"]))
    if frames is not None:
        frames.layout("optimizing", placed, pc.best_info(placed, unplaced, ctx, J_opt), force=True)
    return placed, unplaced, info


def _rescued(pk, templates, order, forced, strat, policy, deadline, hints, n_coarse, J_coarse=float("inf")):
    """a full-resolution decode with the exact checks (pk.run) - OPT_COARSE_POSE (hints: the coarse poses, n_coarse:
    copies the coarse decode placed, J_coarse its J): a copy that finds no place tries its coarse pose; if the decode
    still places fewer copies than the coarse one, or lost a tier the coarse one had (J more than SOFT_CAP above the
    coarse J: the soft terms Js differ by less than that between the grids, so it is a rule unit of J1 - a family's
    extra level, a copy off its orientation - or a part), once more following the coarse layout (follow), the better
    of the two by (copies left out, J). Returns (placed, unplaced, 'coarse poses' when the second one counts, else
    None)"""
    pl, un = pk.run(templates, order, forced=forced, exact=True, strategy=STRATEGIES[strat], policy=policy,
                    deadline=deadline, hints=hints)
    if not hints:
        return pl, un, None
    cnt = lambda ps: sum(pk.ctx.part(p.template)["count"] for p in ps)
    Jf = objective(pl, un, pk.ctx)[0]
    if cnt(pl) >= n_coarse and Jf <= J_coarse + pc.SOFT_CAP:
        return pl, un, None
    try:
        pl2, un2 = pk.run(templates, order, forced=forced, exact=True, strategy=STRATEGIES[strat], policy=policy,
                          deadline=deadline, hints=hints, follow=True)
    except pc.OutOfTime:
        return pl, un, None
    nu = lambda u: sum(pk.ctx.part(t)["count"] for t, _ in u)
    if (nu(un2), objective(pl2, un2, pk.ctx)[0]) < (nu(un), Jf - 1e-9):
        return pl2, un2, "coarse poses"
    return pl, un, None


def _bkey(prob, b):
    """the key (Solution.key) of a solution a chain reported (Chain.report best entry b)"""
    return (tuple(prob.tmpl[x] for x in b[1]), tuple(b[2][x] for x in b[1]), prob.skey[b[3]],
            tuple(b[7][x] for x in b[1]))


def _hints(b):
    """OPT_COARSE_POSE: the pose of every copy in the coarse decode of a reported solution b (its layout b[6]: template
    index, copy, R, t, orientation index) as knapsack_core.Packer.run hints {(template index, copy): (i, R, t)}"""
    return {(int(e[0]), int(e[1])): (int(e[4]), np.asarray(e[2], float), np.asarray(e[3], float))
            for e in b[6] if len(e) > 4}


def _prefix(k1, k2):
    """positions that two solution keys decode alike: the common prefix of (template, gene, policy) - 0 when their
    strategies differ (a decode is deterministic: the same prefix places the same copies, at either resolution)"""
    if k1[2] != k2[2]:
        return 0
    n = 0
    for a in zip(k1[0], k2[0], k1[1], k2[1], k1[3], k2[3]):
        if a[0] != a[1] or a[2] != a[3] or a[4] != a[5]:
            break
        n += 1
    return n


def _diverse(pool, k, L):
    """OPT_DIVERSE_FINISH: k finish candidates of a pool [(J, key, entry)] sorted by (more copies placed, J): the
    best layout of each of the DIV_LOWER next lower counts of copies placed, then by (placed, J) every one that shares
    with no chosen one the strategy and the first (1 - DIV_TAIL) of the order (a near-duplicate decodes like it up to
    its last positions), then the free slots by (placed, J). Returned in pool order."""
    if not pool or k <= 0:
        return []
    counts = sorted({e[2][5] for e in pool}, reverse=True)
    pick = [0] + [next(n for n, e in enumerate(pool) if e[2][5] == c) for c in counts[1:1 + DIV_LOWER]][:k - 1]
    near = L - max(1, int(math.ceil(DIV_TAIL * L)))
    for n, e in enumerate(pool):                       # indices into the pool (entries hold arrays: no ==)
        if len(pick) >= k:
            break
        if n not in pick and all(_prefix(e[1], pool[m][1]) < near for m in pick):
            pick.append(n)
    for n in range(len(pool)):
        if len(pick) >= k:
            break
        if n not in pick:
            pick.append(n)
    return [pool[n] for n in sorted(pick)]


def _rank(ladder, T):
    """the rank of temperature T on the ladder (0 = the coldest)"""
    return int(np.argmin([abs(T - x) for x in ladder])) if ladder else 0


def _sig(x, n=4):
    return None if x is None else float(f"{float(x):.{n}g}")


def strategy_gene(k):
    """a strategy gene in words (PROVENANCE, the report): index and fields - floor-weight multiplier, corner bias x / y,
    thermal multiplier (None: the greedy default, weaker while the volume is scarce; 0: no thermal term while
    placing), room look-ahead of grouped copies (0: off)"""
    fw, cx, cy, tm, room = pc.strategy_fields(STRATEGIES[int(k)])
    return dict(index=int(k), floor_weight=fw, corner_x=cx, corner_y=cy, thermal=tm, room=room)


def _origin(b, ladder, start="greedy"):
    """where a chain's best entry b (Chain.report) was found: chain, temperature and its rank (0 = the coldest; the
    start decode is at the chain's start temperature, rank = chain), round (0: the chain's start solution), the
    chain's evaluation count, the move that produced it ('start': the chain's start solution) and what the chain
    started from (start: chain 0's, the greedy run or a relaxed step's previous best)"""
    o = b[8] if len(b) > 8 else None
    if o is None:
        return None
    cid, T, rnd, ev, move = o
    if rnd == 0 and 0 <= cid < len(ladder):
        T = ladder[cid]
    return dict(chain=int(cid), T=_sig(T), T_rank=_rank(ladder, T), round=int(rnd), evaluation=int(ev), move=str(move),
                chain_start=start if cid == 0 else START_KIND[cid] if cid < len(START_KIND) else "shuffled order")


def _provenance(cands, res, win_k, best_sol, ladder, swaps, last, temps, start, J_greedy):
    """info['provenance'] (PROVENANCE): where the returned layout came from - source 'optimizer' (finish candidate
    win_k, with its origin and strategy gene) or 'start' (the start layout kept: the greedy run, or a relaxed step's
    previous best) - and its placement-policy genes (copies per pc.PLACE_POLICIES index); the finish candidates'
    origins ([k, chain, T rank, round, move, strategy, coarse J, full J]); the replica swaps per temperature pair
    (coldest pair first: tried, accepted, forced by fitting first); per chain its evaluations, accepted moves and
    final temperature rank. optimize() adds 'nest_choice' when the choice by nests (knapsack_core.CAVITY_J_TOL) took
    this layout instead of the one with the lowest J: its copies in large cavities, its J and the lowest J"""
    out = dict(source="optimizer" if win_k is not None else "start", start=start, candidate=None,
               ladder=[_sig(T) for T in ladder], J_start=round(float(J_greedy), 3),
               strategy=strategy_gene(best_sol.strat), policies=[best_sol.pol.count(k) for k in range(NP)])
    if win_k is not None:
        b = cands[win_k]
        out.update(candidate=win_k + 1, origin=_origin(b, ladder, start), J_coarse=round(float(b[0]), 3),
                   J_full=round(float(res[win_k][0]), 3))
    out["candidates"] = []
    for k, b in enumerate(cands):
        o = _origin(b, ladder, start) or {}
        v = res.get(k)
        out["candidates"].append([k + 1, o.get("chain"), o.get("T_rank"), o.get("round"), o.get("move"), int(b[3]),
                                  round(float(b[0]), 3), None if v is None else round(float(v[0]), 3)])
    out["swaps"] = [dict(T_rank=[a, c], T=[_sig(ladder[a]), _sig(ladder[c])] if c < len(ladder) else None,
                         tried=v[0], accepted=v[1], forced=v[2], rate=round(v[1] / max(1, v[0]), 3))
                    for (a, c), v in sorted(swaps.items())]
    out["chains"] = [dict(chain=int(c), evaluations=int(r["evals"]), accepted=int(sum(r["acc"].values())),
                          T_rank=_rank(ladder, temps[c]) if c in temps else None) for c, r in sorted(last.items())]
    return out


def provenance_line(pv):
    """the log line of info['provenance']: the winner's origin and strategy gene, the swaps accepted per pair"""
    st = pv.get("strategy") or {}
    tm = st.get("thermal")
    gene = (f", strategy {st.get('index')} (floor x{st.get('floor_weight')}, thermal "
            f"{'default' if tm is None else 'off' if tm == 0 else f'x{tm:g}'}, room {st.get('room')})") if st else ""
    if pv.get("source") == "optimizer":
        o = pv.get("origin") or {}
        txt = (f"winner candidate {pv.get('candidate')} from chain {o.get('chain')} (temperature {o.get('T_rank')} of "
               f"{len(pv.get('ladder') or [])}, 0 = coldest), round {o.get('round')}, move {o.get('move')}{gene}")
    else:
        txt = f"winner the start layout ({pv.get('start')}){gene}"
    nc = pv.get("nest_choice") or {}
    if nc:
        txt += (f"; taken for {nc.get('nested')} copies in large cavities, J {nc.get('J')} against the lowest "
                f"{nc.get('lowest_J')}")
    sw = pv.get("swaps") or []
    return txt + ("; swaps accepted " + ", ".join(f"{x['T_rank'][0]}-{x['T_rank'][1]} {x['accepted']}/{x['tried']}"
                                                  for x in sw) if sw else "")


def _pseudo(templates, lay):
    """placements (template, copy, R, t only) of a layout reported by a chain, for the live frames"""
    return [pc.Placement(templates[ti], c, R, tr, 0.0) for ti, c, R, tr, *_ in lay]
