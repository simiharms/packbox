"""where a customer's parts lay in the build unit, for their QM report (v0.4): the build unit as a wire box, the
customer's own copies in their places from knapsack's layout - and nothing else. The other parts of the build belong
to other customers (their designs are their intellectual property), so they are never drawn, named or outlined.

The copies come from knapsack's result: each copy's 3 x 4 placement matrix (build_copies.pose["m"]) applied to its
part's geometry as knapsack packed it (saved with the print job at the take-over: builds/<job>/geom/<key>.glb).
Drawn with matplotlib on the report's page: an isometric view (shaded), a top view and a front view."""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

log = logging.getLogger("portal.layout")
FACE_BUDGET = 6000                    # triangles per part for the picture (the report is small; vertex clustering)
PART = np.array([0.043, 0.482, 0.847])                # the report's accent blue
BOX = "#9aa3b2"


def simplify(mesh, budget=FACE_BUDGET):
    """(vertices, faces) with at most about `budget` faces: vertex clustering on a grid that grows until it fits"""
    V, F = np.asarray(mesh.vertices, float), np.asarray(mesh.faces, int)
    if len(F) <= budget:
        return V, F
    cell = max(float(np.ptp(V, axis=0).max()), 1e-6) / 80.0
    for _ in range(12):
        q = np.floor(V / cell).astype(np.int64)
        _, idx, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
        inv = inv.reshape(-1)
        W = np.zeros((len(idx), 3))
        np.add.at(W, inv, V)
        W /= np.bincount(inv, minlength=len(idx))[:, None]
        G = inv[F]
        G = G[(G[:, 0] != G[:, 1]) & (G[:, 1] != G[:, 2]) & (G[:, 0] != G[:, 2])]
        G = np.unique(np.sort(G, axis=1), axis=0) if len(G) > budget else G
        if len(G) <= budget:
            return W, G
        cell *= 1.4
    return W, G[np.linspace(0, len(G) - 1, budget).astype(int)]


def copies_in_box(build, labelled, cache=None):
    """[(label, vertices in the build unit, faces)] of the given [(label, copy)] of a print job (those with a
    placement and the part's geometry saved with the job)"""
    import trimesh
    cache = {} if cache is None else cache
    files = (build.files or {}).get("geom") or {}
    folder = Path(build.dir) / "geom" if build.dir else None
    out = []
    for label, c in labelled:
        pose = c.pose or {}
        m, key = pose.get("m"), pose.get("key")
        if not m or not key or key not in files or folder is None:
            continue
        if key not in cache:
            try:
                cache[key] = simplify(trimesh.load(folder / files[key], force="mesh"))
            except Exception as ex:
                log.warning("geometry %s of %s: %s", key, build.number, ex)
                cache[key] = None
        if cache[key] is None:
            continue
        V, F = cache[key]
        M = np.asarray(m, float).reshape(3, 4)
        out.append((label, V @ M[:, :3].T + M[:, 3], F))
    return out


def _iso(P, box):
    """isometric view from the front-left above, as knapsack's Iso view: (x, y on paper, depth)"""
    c = np.asarray(box, float) / 2.0
    az, el = np.radians(-45.0), np.radians(30.0)
    Rz = np.array([[np.cos(az), -np.sin(az), 0], [np.sin(az), np.cos(az), 0], [0, 0, 1]])
    Rx = np.array([[1, 0, 0], [0, np.cos(el), -np.sin(el)], [0, np.sin(el), np.cos(el)]])
    Q = (np.asarray(P, float) - c) @ Rz.T @ Rx.T
    return Q[..., 0], Q[..., 2], Q[..., 1]


def _box_edges(box):
    X, Y, Z = box
    pts = np.array([[x, y, z] for x in (0, X) for y in (0, Y) for z in (0, Z)], float)
    edges = [(a, b) for a in range(8) for b in range(a + 1, 8) if np.sum(pts[a] != pts[b]) == 1]
    return pts, edges


def draw(page, x, y, w, h, parts, box, kr):
    """the three views into the rectangle (mm) of a report page; parts = copies_in_box(...)"""
    from matplotlib.collections import PolyCollection
    from matplotlib.patches import Rectangle
    box = [float(v) for v in box]
    gap = 4.0
    wi = w * 0.46                                       # iso | top over front
    ws = w - wi - gap
    # ---- isometric, shaded
    ax = page.axes(x, y, wi, h)
    pts, edges = _box_edges(box)
    bx, by, _ = _iso(pts, box)
    floor = [i for i in range(8) if pts[i][2] == 0]                     # the build platform, lightly shaded
    fu, fv, _ = _iso(pts[[floor[0], floor[1], floor[3], floor[2]]], box)
    ax.fill(fu, fv, color="#eef1f5", zorder=0)
    for a, b in edges:
        ax.plot([bx[a], bx[b]], [by[a], by[b]], color=BOX, lw=0.6, zorder=1)
    polys, cols, depth = [], [], []
    light = np.array([-0.35, -0.6, 0.72])
    light /= np.linalg.norm(light)
    for _, V, F in parts:
        u, v, d = _iso(V, box)
        T = V[F]
        n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        shade = 0.45 + 0.55 * np.abs(n @ light)
        polys.append(np.stack([u[F], v[F]], axis=-1))
        cols.append(np.clip(PART[None, :] * shade[:, None] + (1 - shade[:, None]) * 0.12, 0, 1))
        depth.append(d[F].mean(axis=1))
    if polys:
        P, C, D = np.concatenate(polys), np.concatenate(cols), np.concatenate(depth)
        order = np.argsort(-D)                          # far first
        ax.add_collection(PolyCollection(P[order], facecolors=C[order], edgecolors="none", rasterized=True,
                                         zorder=2))
        for label, V, F in parts:
            u, v, _ = _iso(V.mean(axis=0, keepdims=True), box)
            ax.text(u[0], v[0], label, fontsize=5.6, ha="center", va="center", color="#1d2330", zorder=3,
                    bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85))
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.margins(0.02)
    ax.set_axis_off()
    ax.text(0.5, -0.04, "Isometric view: the build unit and your parts", transform=ax.transAxes, ha="center",
            va="top", fontsize=6.4, color=kr.MUTED)
    # ---- top (x, y) and front (x, z)
    hs = (h - gap) * box[1] / (box[1] + box[2])
    for (i, j, name), yy, hh in (((0, 1, "Top view (x / y)"), y, hs),
                                 ((0, 2, "Front view (x / z) - the height in the build"), y + hs + gap, h - hs - gap)):
        ax = page.axes(x + wi + gap, yy, ws, hh - 3.5)
        ax.add_patch(Rectangle((0, 0), box[i], box[j], fill=False, ec=BOX, lw=0.6))
        for label, V, F in parts:
            ax.add_collection(PolyCollection(np.stack([V[F][..., i], V[F][..., j]], axis=-1), facecolors=PART,
                                             edgecolors="none", alpha=0.55, rasterized=True))
            ax.text(V[:, i].mean(), V[:, j].mean(), label, fontsize=5.2, ha="center", va="center", color="#1d2330",
                    bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.8))
        ax.set_xlim(-4, box[i] + 4)
        ax.set_ylim(-4, box[j] + 4)
        ax.set_aspect("equal")
        ax.set_axis_off()
        ax.text(0.5, -0.03, name, transform=ax.transAxes, ha="center", va="top", fontsize=6.2, color=kr.MUTED)
