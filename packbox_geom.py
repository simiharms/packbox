"""
packbox_geom - small geometry helpers shared by the rule book (packbox_rules) and the packing engine (packbox_core).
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


def voxelize_solid(mesh, pitch):
    """filled voxel model of a (closed) mesh at the given pitch: (bool grid, origin). Open meshes give a shell."""
    V = np.asarray(mesh.vertices, float)
    pts = surface_points(V, np.asarray(mesh.faces), pitch / 3)
    o = V.min(0)
    idx = np.floor((pts - o) / pitch).astype(int)
    K = np.zeros(idx.max(0) + 1, bool)
    K[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    return fill_holes(K), o
