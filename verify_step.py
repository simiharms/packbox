"""Independent check of a packed STEP: solid count, validity, box fit, exact B-rep gaps (close pairs)."""
import sys, itertools, cadquery as cq
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
path, X, Y, Z, gap = sys.argv[1], *map(float, sys.argv[2:6])
S = cq.importers.importStep(path).solids().vals()
bbs = [s.BoundingBox(tolerance=1e-4) for s in S]
lo = [min(b.xmin for b in bbs), min(b.ymin for b in bbs), min(b.zmin for b in bbs)]
hi = [max(b.xmax for b in bbs), max(b.ymax for b in bbs), max(b.zmax for b in bbs)]
print(f"{len(S)} solids, all valid: {all(s.isValid() for s in S)}")
print(f"envelope {[round(v,3) for v in lo]} → {[round(v,3) for v in hi]}  inside box: "
      f"{lo[0]>=-1e-3 and lo[1]>=-1e-3 and lo[2]>=-1e-3 and hi[0]<=X+1e-3 and hi[1]<=Y+1e-3 and hi[2]<=Z+1e-3}")
dmin, n = 1e9, 0
for i, j in itertools.combinations(range(len(S)), 2):
    a, b = bbs[i], bbs[j]
    if max(a.xmin-b.xmax, b.xmin-a.xmax, a.ymin-b.ymax, b.ymin-a.ymax, a.zmin-b.zmax, b.zmin-a.zmax) > gap + 5:
        continue
    e = BRepExtrema_DistShapeShape(S[i].wrapped, S[j].wrapped); e.Perform(); dmin = min(dmin, e.Value()); n += 1
print(f"exact B-rep distance on {n} close pairs: min {dmin:.2f} mm (required {gap})  ->  {'OK' if dmin >= gap else 'FAIL'}")
