"""
knapsack_geom - small geometry helpers shared by the rule book (knapsack_rules) and the packing engine (knapsack_core).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.ndimage import binary_dilation, distance_transform_edt, label


def pool2(A):
    """2x2x2 max-pool (conservative: a coarse cell is occupied if any fine voxel is)"""
    A = np.asarray(A, bool)
    A = np.pad(A, [(0, n % 2) for n in A.shape])
    n = A.shape
    return A.reshape(n[0] // 2, 2, n[1] // 2, 2, n[2] // 2, 2).any(axis=(1, 3, 5))


def ball(r):
    g = np.mgrid[-r:r + 1, -r:r + 1, -r:r + 1]
    return (g ** 2).sum(0) <= r * r + 0.5


def dilate(K, r):
    """K padded by r and dilated by ball(r). Identical to binary_dilation(pad(K, r), ball(r)); the distance
    transform is used for larger radii, where it is many times faster (r = 8: ~18x)."""
    P = np.pad(K, r)
    if r <= 3:
        return binary_dilation(P, ball(r))
    return distance_transform_edt(~P) ** 2 <= r * r + 0.5


def fill_holes(K):
    """binary_fill_holes (6-connected background) via one labelling pass, ~3-4x faster"""
    lab, _ = label(np.pad(~K, 1, constant_values=True))
    return (lab != lab[0, 0, 0])[1:-1, 1:-1, 1:-1]


def _bucket(n):
    """round up to the next value of a ~1.19x geometric series (few distinct grid shapes, <= 19 % oversampling)"""
    n = np.maximum(1, n)
    return np.ceil(np.round(1.19 ** np.ceil(np.log(n) / np.log(1.19)), 6)).astype(int)


def _row_grid(k1, k2):
    """barycentric weights (w0, w1, w2) of rows parallel to edge 0-1: row r at s = r/k2 towards vertex 2, each row
    split into ceil((1 - s) k1) segments"""
    W = []
    for r in range(k2 + 1):
        s = r / k2
        n = int(math.ceil((1 - s) * k1 - 1e-9))
        if n <= 0:
            W.append((0.0, 0.0, 1.0))
            continue
        t = np.arange(n + 1) / n
        W += list(zip((1 - s) * (1 - t), (1 - s) * t, np.full(n + 1, s)))
    return np.array(W)


def surface_samples(V, F, h):
    """points on every triangle with spacing <= h, and the triangle each point lies on. Rows run parallel to the
    longest edge and are as many as the triangle's height needs, so long sliver triangles (typical of CAD exports)
    get points in proportion to their area, not to their longest edge squared."""
    T = V[F]
    L = np.linalg.norm(T[:, [1, 2, 0]] - T, axis=2)                 # edge i: vertex i -> i+1
    i0 = np.argmax(L, 1)
    T = T[np.arange(len(T))[:, None], (i0[:, None] + np.arange(3)) % 3]   # longest edge first: 0 -> 1
    base = np.linalg.norm(T[:, 1] - T[:, 0], axis=1)
    cr = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    height = cr / np.maximum(base, 1e-12)
    k1 = _bucket(np.ceil(base / h)); k2 = _bucket(np.ceil(height / h))
    key = k1.astype(np.int64) * 100003 + k2
    pts, fid = [], []
    for kk in np.unique(key):
        sel = np.flatnonzero(key == kk)
        W = _row_grid(int(k1[sel[0]]), int(k2[sel[0]]))
        pts.append(np.einsum("wk,nkd->nwd", W, T[sel]).reshape(-1, 3))
        fid.append(np.repeat(sel, len(W)))
    return np.vstack(pts), np.concatenate(fid)


def surface_points(V, F, h):
    """points on every triangle on a barycentric grid with spacing <= h (replaces subdivide_to_size + face
    centres: same coverage, ~5-10x faster, no vertex merging)"""
    return surface_samples(V, F, h)[0]


def voxelize_solid(mesh, pitch, cavities=False):
    """filled voxel model of a (closed) mesh at the given pitch: (bool grid, origin). Open meshes give a shell.
    cavities=True keeps enclosed cavities empty: bodies with inverted normals (negative volume, the inner shells of a
    hollow part) are subtracted instead of filled."""
    V = np.asarray(mesh.vertices, float)
    o = V.min(0)
    shape = np.floor((V.max(0) - o) / pitch).astype(int) + 1

    def shell(m):
        pts = surface_points(np.asarray(m.vertices, float), np.asarray(m.faces), pitch / 3)
        idx = np.clip(np.floor((pts - o) / pitch).astype(int), 0, shape - 1)   # rounding can put samples at -1
        K = np.zeros(shape, bool)
        K[idx[:, 0], idx[:, 1], idx[:, 2]] = True
        return K

    inner = []
    if cavities:
        try:
            bodies = mesh.split(only_watertight=False)
            inner = [b for b in bodies if len(bodies) > 1 and b.is_watertight and float(b.volume) < -1e-6]
        except Exception:
            inner = []
    if not inner:
        return fill_holes(shell(mesh)), o
    S = shell(mesh)
    solid = fill_holes(S)
    for b in inner:
        Kb = shell(b)
        solid &= ~(fill_holes(Kb) & ~Kb)                            # the cavity's inside, not its wall
    return solid | S, o


def area_profile(mesh, R, step=0.25):
    """Exact cross-sectional area (mm²) of a closed mesh in orientation R at heights (j + 0.5)·step above its
    lowest point. Each slice segment is oriented by its face normal, so the shoelace sum needs no loop assembly
    (holes subtract automatically)."""
    V = mesh.vertices @ R.T
    V = V - V.min(0)
    F = mesh.faces
    nrm = mesh.face_normals @ R.T
    zf = V[F][:, :, 2]
    nplanes = max(1, int(math.ceil(V[:, 2].max() / step)))
    hs = (np.arange(nplanes) + 0.5) * step
    j0 = np.searchsorted(hs, zf.min(1), "right")
    j1 = np.searchsorted(hs, zf.max(1), "left")
    cnt = np.maximum(j1 - j0, 0)
    A = np.zeros(nplanes)
    faces = np.nonzero(cnt)[0]
    if len(faces) == 0:
        return A
    # chunks of faces, so that (face, plane) pairs stay below ~400k per step
    csum = np.cumsum(cnt[faces])
    bounds = np.searchsorted(csum, np.arange(400_000, csum[-1] + 400_000, 400_000))
    lo = 0
    for hi in list(bounds) + [len(faces)]:
        hi = min(max(hi, lo + 1), len(faces))
        if hi <= lo:
            continue
        fs = faces[lo:hi]; lo = hi
        c = cnt[fs]
        fi = np.repeat(fs, c)
        jj = np.repeat(j0[fs], c) + (np.arange(c.sum()) - np.repeat(np.cumsum(c) - c, c))
        T = V[F[fi]]                                       # (M,3,3)
        sd = T[:, :, 2] - hs[jj][:, None]                  # signed height of the 3 vertices above the plane
        pos = sd > 0
        npos = pos.sum(1)
        lone = np.where(npos == 1, np.argmax(pos, 1), np.argmax(~pos, 1))
        o1, o2 = (lone + 1) % 3, (lone + 2) % 3
        r = np.arange(len(T))
        L, P1, P2 = T[r, lone], T[r, o1], T[r, o2]
        sl, s1, s2 = sd[r, lone], sd[r, o1], sd[r, o2]
        pa = L + (P1 - L) * (sl / (sl - s1))[:, None]
        pb = L + (P2 - L) * (sl / (sl - s2))[:, None]
        n = nrm[fi]
        dx, dy = pb[:, 0] - pa[:, 0], pb[:, 1] - pa[:, 1]
        sign = np.sign(dy * n[:, 0] - dx * n[:, 1])        # outward normal must point to the right of the segment
        A += np.bincount(jj, 0.5 * (pa[:, 0] * pb[:, 1] - pb[:, 0] * pa[:, 1]) * sign, minlength=nplanes)
    return np.abs(A)
