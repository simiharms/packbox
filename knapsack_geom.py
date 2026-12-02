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


# =========================================================================== cavities and straight extraction (P-NEST)
# A voxel part (filled: fill_holes, closed voids are solid) keeps its open cavities empty. seal_cavities() closes the
# cavities behind openings narrower than the minimum cavity size; line_fill() closes every region the part encloses
# along a straight line (no nesting). The extraction test (ray_blocked over line_maps) asks whether a voxel set moved
# along one of the 26 lattice directions, one voxel per step, ever meets another one: then it cannot be taken out
# along that direction.
def _lattice_dirs():
    """the 26 lattice directions: +z first, then the other axis directions, the face and the corner diagonals"""
    d = [(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1) if (x, y, z) != (0, 0, 0)]
    return tuple(sorted(d, key=lambda v: (sum(abs(c) for c in v), -v[2], -v[1], -v[0])))


LATTICE_DIRS = _lattice_dirs()
LINE_NONE = 1 << 24                 # line_maps: no voxel on the line (min map +LINE_NONE, max map -LINE_NONE)


def line_family(d):
    """(f, s, m) of a lattice direction d: the lines along d are those of the family f (d or -d, whose first non-zero
    component, on axis m, is +1); moving along d runs along f forwards (s = +1) or backwards (s = -1)"""
    m = next(k for k in range(3) if d[k])
    s = 1 if d[m] > 0 else -1
    return tuple(int(c * s) for c in d), s, m


LINE_FAMILIES = tuple(sorted({line_family(d)[0] for d in LATTICE_DIRS}, reverse=True))      # 13


def line_maps(K, f):
    """per lattice line of family f (line_family) through the voxel grid K: the smallest and the largest coordinate
    along the main axis m of K's voxels on the line (int32; +LINE_NONE / -LINE_NONE where the line misses K), and lo,
    the line id of index (0, 0). A voxel v lies on the line (v_a - v_m f_a, v_b - v_m f_b) over the other axes a < b."""
    m = next(k for k in range(3) if f[k])
    a, b = [k for k in range(3) if k != m]
    S = K.shape
    lo = np.array([-(S[m] - 1) if f[c] == 1 else 0 for c in (a, b)])
    size = [S[c] + (S[m] - 1 if f[c] else 0) for c in (a, b)]
    mn = np.full(size, LINE_NONE, np.int32)
    mx = np.full(size, -LINE_NONE, np.int32)
    Km = np.moveaxis(np.asarray(K, bool), m, 0)
    for x in np.flatnonzero(Km.reshape(S[m], -1).any(axis=1)):
        sl = Km[x]
        ia, ib = -int(x) * f[a] - int(lo[0]), -int(x) * f[b] - int(lo[1])
        wn = mn[ia:ia + S[a], ib:ib + S[b]]
        wn[sl & (wn == LINE_NONE)] = x
        mx[ia:ia + S[a], ib:ib + S[b]][sl] = x
    return mn, mx, lo


def dilate_line_maps(maps, f, r):
    """the line_maps of a voxel set dilated by ball(r) (as dilate(), anchored r voxels lower on every axis), from the
    set's own maps: a voxel v + D (|D|^2 <= r^2 + 0.5) lies on the line id(v) + id(D) at the coordinate v_m + D_m, so
    each line's extremes are the extremes over the ball's offsets - exact, and a 2-d filter instead of a 3-d dilation"""
    if r <= 0:
        return maps
    mn, mx, lo = maps
    m = next(k for k in range(3) if f[k])
    a, b = [k for k in range(3) if k != m]
    g = np.mgrid[-r:r + 1, -r:r + 1, -r:r + 1].reshape(3, -1).T
    g = g[(g ** 2).sum(1) <= r * r + 0.5]
    da = g[:, a] - g[:, m] * f[a]
    db = g[:, b] - g[:, m] * f[b]
    groups = {}
    for x, y, z in zip(da.tolist(), db.tolist(), g[:, m].tolist()):
        e = groups.get((x, y))
        groups[(x, y)] = (z, z) if e is None else (min(e[0], z), max(e[1], z))
    ra, rb = int(np.abs(da).max()), int(np.abs(db).max())
    # the set's anchor moves r voxels lower on every axis: its line ids by (r - r f_a, r - r f_b) in local terms
    sa, sb = r - r * f[a], r - r * f[b]
    shape = (mn.shape[0] + 2 * ra, mn.shape[1] + 2 * rb)
    nmn = np.full(shape, 2 * LINE_NONE, np.int32)
    nmx = np.full(shape, -2 * LINE_NONE, np.int32)
    bmn, bmx = mn + r, mx + r                     # the sentinels stay far out of range (|offsets| <= 2r << LINE_NONE)
    for (x, y), (z0, z1) in groups.items():
        sl = (slice(ra + x, ra + x + mn.shape[0]), slice(rb + y, rb + y + mn.shape[1]))
        np.minimum(nmn[sl], bmn + z0, out=nmn[sl])
        np.maximum(nmx[sl], bmx + z1, out=nmx[sl])
    nmn[nmn > LINE_NONE // 2] = LINE_NONE
    nmx[nmx < -LINE_NONE // 2] = -LINE_NONE
    return nmn, nmx, np.asarray(lo) - np.array([ra, rb]) + np.array([sa, sb])


def ray_blocked(G, A, H, B, d):
    """True when the voxel set with the line maps G (of d's family, line_maps) at the voxel anchor A, moved along the
    lattice direction d by k = 0, 1, 2, ... voxels, meets the voxel set with the line maps H at the anchor B: some
    line carries a voxel of H at or beyond (in the direction of motion) the first voxel of G. Exact for the lattice
    shifts; between them the caller keeps a margin."""
    f, s, m = line_family(d)
    a, b = [k for k in range(3) if k != m]
    gmn, gmx, glo = G
    hmn, hmx, hlo = H
    ga, gb = int(glo[0]) + A[a] - A[m] * f[a], int(glo[1]) + A[b] - A[m] * f[b]       # global line ids of index (0, 0)
    ha, hb = int(hlo[0]) + B[a] - B[m] * f[a], int(hlo[1]) + B[b] - B[m] * f[b]
    a0, a1 = max(ga, ha), min(ga + gmn.shape[0], ha + hmn.shape[0])
    b0, b1 = max(gb, hb), min(gb + gmn.shape[1], hb + hmn.shape[1])
    if a1 <= a0 or b1 <= b0:
        return False
    gs = (slice(a0 - ga, a1 - ga), slice(b0 - gb, b1 - gb))
    hs = (slice(a0 - ha, a1 - ha), slice(b0 - hb, b1 - hb))
    off = int(B[m]) - int(A[m])                         # H's coordinate along m in G's frame
    if s > 0:                                           # (the sentinels never compare true)
        return bool(np.any(hmx[hs] + off >= gmn[gs]))
    return bool(np.any(hmn[hs] + off <= gmx[gs]))


def seal_cavities(K, rho, D=None):
    """the open cavities of the filled voxel part K whose opening is at most about 2 rho voxels wide, with their
    openings: the holes that appear when the walls of K are thickened by rho (D = dilate(K, rho), then fill_holes),
    grown back to the walls (the closing of K near those holes). A cavity behind such a narrow opening counts as closed
    (P-NEST, Settings.nest_min_cavity_mm). Returns a grid of K's shape (empty: no such cavity)."""
    if rho <= 0 or not K.any():
        return np.zeros(K.shape, bool)
    if D is None:
        D = dilate(K, rho)
    F = fill_holes(D)
    H = F & ~D
    if not H.any():
        return np.zeros(K.shape, bool)
    lim = rho * rho + 0.5
    E = distance_transform_edt(F) ** 2 > lim                 # F eroded by ball(rho): the closing of K with its holes
    N = distance_transform_edt(~H) <= rho * math.sqrt(3.0) + 1.0     # near the holes (their corners included)
    S = (E & N) | H
    return S[rho:-rho, rho:-rho, rho:-rho] & ~K


def line_fill(K):
    """K and every voxel between two voxels of K on one lattice line (13 line families): everything K encloses along
    a straight line, about its convex hull - a part's cavities closed for other parts (P-NEST off)"""
    K = np.asarray(K, bool)
    out = K.copy()
    S = K.shape
    for f in LINE_FAMILIES:
        mn, mx, lo = line_maps(K, f)
        m = next(k for k in range(3) if f[k])
        a, b = [k for k in range(3) if k != m]
        Om = np.moveaxis(out, m, 0)
        for x in range(S[m]):
            ia, ib = -x * f[a] - int(lo[0]), -x * f[b] - int(lo[1])
            Om[x] |= (mn[ia:ia + S[a], ib:ib + S[b]] <= x) & (mx[ia:ia + S[a], ib:ib + S[b]] >= x)
    return out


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


def area_profile(mesh, R, step=0.25, offset=0.0):
    """Exact cross-sectional area (mm²) of a closed mesh in orientation R at heights (j + 0.5)·step + offset above its
    lowest point. Each slice segment is oriented by its face normal, so the shoelace sum needs no loop assembly
    (holes subtract automatically). A horizontal face exactly in a plane counts on neither side: offset (mm) moves
    the planes off round heights (knapsack_rules.xsec_term)."""
    V = mesh.vertices @ R.T
    V = V - V.min(0)
    nplanes = max(1, int(math.ceil(V[:, 2].max() / step)))
    hs = (np.arange(nplanes) + 0.5) * step + offset
    return areas_at(mesh, R, hs, V)


def areas_at(mesh, R, hs, V=None):
    """Exact cross-sectional areas (mm²) of a closed mesh in orientation R at the ascending heights hs (mm above its
    lowest point); the slicing of area_profile (knapsack_rules.ramp_term: a few planes at the part's ends)"""
    if V is None:
        V = mesh.vertices @ R.T
        V = V - V.min(0)
    hs = np.asarray(hs, float)
    F = mesh.faces
    nrm = mesh.face_normals @ R.T
    zf = V[F][:, :, 2]
    nplanes = len(hs)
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
