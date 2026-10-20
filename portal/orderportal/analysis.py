"""the bridge to knapsack's analysis: load an upload, measure and classify every part (knapsack_rules.analyze), find
the rule-book orientation per material (Packer.best_orientation), the print-risk map in it (knapsack_rules.issue_map),
hole diameters, a preview image, and the design suggestions (suggestions.py). Runs in the worker."""
from __future__ import annotations

import logging
import math
from pathlib import Path

import numpy as np

from . import config  # noqa: F401  (puts the knapsack repository on sys.path)
import knapsack_core as pc
import knapsack_rules as pr

from . import suggestions

log = logging.getLogger("portal.analysis")
WALL_XY, WALL_Z, WALL_TOP = 10.0, 5.0, 10.0          # knapsack's default clearances (C-BOX)


def usable_box(box):
    X, Y, Z = box
    return np.array([X - 2 * WALL_XY, Y - 2 * WALL_XY, Z - WALL_Z - WALL_TOP], float)


def fits_box(dims, box):
    """the part's oriented box fits the usable build volume in some axis-aligned orientation"""
    return bool(np.all(np.sort(np.asarray(dims, float))[::-1] <= np.sort(usable_box(box))[::-1] + 1e-6))


def hole_diameters(t):
    """diameters (mm) of the concave cylindrical patches (holes) of the part's mesh, with their axes"""
    out = []
    m = t.mesh
    C = m.triangles_center
    for ax, f, hole in pr.cylinder_patches(t):
        if not hole or len(f) < 6:
            continue
        ax = np.asarray(ax, float)
        u1 = np.cross(ax, [1.0, 0, 0] if abs(ax[0]) < 0.9 else [0, 1.0, 0]); u1 /= np.linalg.norm(u1)
        u2 = np.cross(ax, u1)
        p = np.stack([C[f] @ u1, C[f] @ u2], 1)
        A = np.c_[2 * p, np.ones(len(p))]
        try:
            sol = np.linalg.lstsq(A, (p ** 2).sum(1), rcond=None)[0]
        except np.linalg.LinAlgError:
            continue
        r2 = sol[2] + sol[0] ** 2 + sol[1] ** 2
        if r2 <= 0:
            continue
        depth = float(np.ptp(m.vertices[m.faces[f]].reshape(-1, 3) @ ax))
        out.append(dict(d=round(2 * math.sqrt(r2), 2), depth=round(depth, 1), axis=[round(float(x), 3) for x in ax]))
    out.sort(key=lambda h: h["d"])
    return out


def settings_for(material, goal="balanced", box=(380.0, 284.0, 380.0)):
    return pc.Settings.from_dict(dict(box=list(box), material=material, priority=goal, learn_log=False,
                                      use_learned="off", orient_level="normal"))


def euler_up(R):
    """xyz Euler angles (deg) and which side of the part faces up in rotation R"""
    from scipy.spatial.transform import Rotation as Rot
    import warnings
    R = np.asarray(R, float)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                 # gimbal lock: the third angle is set to zero, still exact
        e = Rot.from_matrix(R).as_euler("xyz", degrees=True)
    up = R.T @ np.array([0, 0, 1.0])                   # the part's own direction that points up
    k = int(np.argmax(np.abs(up)))
    side = ("+" if up[k] > 0 else "-") + "XYZ"[k] if abs(up[k]) > 0.94 else \
        "tilted ({:.2f}, {:.2f}, {:.2f})".format(*up)
    return [round(float(x), 2) for x in e], side


def render_png(t, R, path, face_rgb=None, px=320):
    """a small shaded iso view of the part in orientation R (knapsack_report's rasteriser)"""
    import knapsack_report as kr
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    V = np.asarray(t.mesh.vertices, float) @ np.asarray(R, float).T
    lo, hi = V.min(0), V.max(0)
    tr = -lo + 2.0
    box = tuple(float(x) for x in (hi - lo + 4.0))
    cam = kr._Camera(24, -55)
    corners = np.array([[x, y, z] for x in (0, box[0]) for y in (0, box[1]) for z in (0, box[2])], float)
    sx, sy, _ = cam.project(corners)
    scale = max(np.ptp(sx), np.ptp(sy)) * 1.04 / px
    rgb = face_rgb if face_rgb is not None else np.array([0.62, 0.66, 0.72])
    view = kr.render_view([(t.mesh, R, tr, rgb)], box, cam, scale, ss=2, floor=False)
    img = view["img"]
    fig = Figure(figsize=(img.shape[1] / 100, img.shape[0] / 100), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1]); ax.imshow(img); ax.set_axis_off()
    fig.savefig(path, dpi=100, facecolor="white")


GLB_MAX_FACES = 1_500_000


def write_glb(t, path):
    """the part as imported, centred on its bounding box (the 3D view of the order pages); very large meshes are
    left to the PNG preview"""
    m = t.mesh
    if len(m.faces) > GLB_MAX_FACES:
        return None
    c = m.copy()
    c.apply_translation(-c.bounding_box.centroid)
    c.visual = __import__("trimesh").visual.ColorVisuals(c)
    c.export(str(path), file_type="glb")
    return Path(path).name


def analyse_file(path, kind, original_name, box=(380.0, 284.0, 380.0), out_dir=None, max_triangles=10_000_000,
                 materials=("PA12", "TPU"), images=True):
    """every part of an upload: [dict(index, name, qty, info..., per material: orientation, issues, problems,
    suggestions)]. A part whose analysis fails gets an error entry instead (the upload still counts)."""
    path = Path(path)
    ext = {"step": ".step", "stl": ".stl", "3mf": ".3mf"}[kind]
    if path.suffix.lower() != ext:                      # knapsack picks the reader by the suffix
        alias = path.with_suffix(ext)
        if not alias.exists():
            try:
                alias.symlink_to(path.name)
            except OSError:
                import shutil
                shutil.copyfile(path, alias)
        path = alias
    stem = Path(original_name).stem[:60] or "part"
    templates = pc.load_file(path, 1, "solid", None, stem)
    if not templates:
        raise ValueError("no parts found in the file")
    if len(templates) > 50:
        raise ValueError(f"the file holds {len(templates)} parts; at most 50 per file")
    parts = []
    for k, t in enumerate(templates):
        if len(t.mesh.faces) > max_triangles:
            raise ValueError(f"{t.name}: {len(t.mesh.faces):,} triangles, at most {max_triangles:,}")
        info = t.info or pr.analyze(t)
        vol, vol_est = info.get("volume_cm3"), False
        if not vol:                                     # an open mesh: knapsack leaves the volume out; estimate it
            try:
                v = abs(float(t.mesh.volume)) / 1000.0
                if math.isfinite(v) and v > 0:
                    vol, vol_est = round(v, 2), True
            except Exception:
                pass
        dims = info.get("dims") or [0, 0, 0]
        ext_aa = np.ptp(np.asarray(t.mesh.vertices, float), axis=0)
        d = dict(index=k, name=t.name, qty=int(t.qty), dims=dims, volume_cm3=vol, volume_estimated=vol_est, area_cm2=info.get("area_cm2"),
                 box_cm3=round(float(np.prod(dims)) / 1000.0, 1), classes=info.get("classes", []),
                 wall_mm=info.get("wall_mm"), thick_max_mm=info.get("thick_max_mm"), holes=info.get("holes", 0),
                 cavities=info.get("cavities", 0), thin_share=info.get("thin_share", 0.0),
                 watertight=info.get("watertight"), brep=info.get("brep"), triangles=info.get("triangles"),
                 fits=fits_box(dims, box), hole_list=hole_diameters(t)[:20],
                 bbox_import=[round(float(x), 1) for x in ext_aa], materials={})
        for mat in materials:
            s = settings_for(mat, box=box)
            try:
                t.rules = {"orientation": "auto"}
                R, pen, terms = pc.Packer(s).best_orientation(t)
                prio = pc.part_weights(t, s)
                imap = pr.issue_map(t, R, s, prio)
                expl = pc.explain_terms(terms, prio)
                V = np.asarray(t.mesh.vertices, float) @ np.asarray(R, float).T
                e, up = euler_up(R)
                md = dict(R=np.round(np.asarray(R, float), 6).tolist(), penalty=round(float(pen), 3),
                          euler=e, up=up, height_mm=round(float(np.ptp(V[:, 2])), 1),
                          extent_mm=[round(float(x), 1) for x in np.ptp(V, axis=0)],
                          issues=[dict(key=i["key"], label=i["label"], rule=i["rule"], share=i["share"],
                                       what=i["what"], fix=i["fix"]) for i in imap["issues"] if i["share"] > 0.002],
                          terms=[dict(term=k_, rule=rid, value=round(v, 3), weight=round(w, 3), contribution=round(c, 3))
                                 for k_, rid, v, w, c in expl if c > 0.004][:10])
                if images and out_dir is not None:
                    try:
                        png = Path(out_dir) / f"{path.stem}_p{k}_{mat}.png"
                        rgb = pr.issue_colors(imap["mask"], "light", base=(0.70, 0.73, 0.78))
                        render_png(t, R, png, face_rgb=rgb)
                        md["image"] = png.name
                    except Exception as ex:                     # a preview is optional
                        log.warning("preview of %s failed: %s", t.name, ex)
                d["materials"][mat] = md
            except Exception as ex:
                log.exception("orientation of %s (%s) failed", t.name, mat)
                d["materials"][mat] = dict(error=f"{type(ex).__name__}: {ex}")
        if out_dir is not None:
            try:
                d["glb"] = write_glb(t, Path(out_dir) / f"{path.stem}_p{k}.glb")
            except Exception as ex:
                log.warning("3D view of %s failed: %s", t.name, ex)
        d["suggestions"] = suggestions.for_part(d, box)
        d["blocking"] = [s_["title"] for s_ in d["suggestions"]["general"] if s_["severity"] == "block"]
        parts.append(d)
    return parts


def load_template(data_dir, upload, index, cache):
    """knapsack's template of part `index` of an upload (read with knapsack's loader; cached per upload)"""
    import shutil
    key = (upload.id, index)
    if key not in cache:
        p = Path(data_dir) / "uploads" / upload.stored_name
        ext = {"step": ".step", "stl": ".stl", "3mf": ".3mf"}[upload.kind]
        alias = p.with_suffix(ext)
        if not alias.exists():
            shutil.copyfile(p, alias)
        ts = pc.load_file(alias, 1, "solid", None, "part")
        for k, t in enumerate(ts):
            cache[(upload.id, k)] = t
    return cache[key]


# ------------------------------------------------------------------ the customer's orientation (v0.2)
def clean_rotation(R):
    """a proper rotation matrix (3 x 3, orthonormal, det +1, finite) from a request, else ValueError"""
    try:
        R = np.asarray(R, float).reshape(3, 3)
    except (TypeError, ValueError):
        raise ValueError("a 3 x 3 rotation expected")
    if not np.all(np.isfinite(R)) or np.abs(R @ R.T - np.eye(3)).max() > 1e-3 or abs(np.linalg.det(R) - 1) > 1e-3:
        raise ValueError("not a rotation")
    U, _, Vt = np.linalg.svd(R)                      # re-orthonormalise what the browser rounded
    R = U @ Vt
    R[np.abs(R) < 1e-9] = 0.0
    return R


def rotate_template(t, R):
    """the part turned into the customer's orientation (mesh and B-rep), analysed again in it"""
    import copy as _copy
    R = np.asarray(R, float)
    M = np.eye(4)
    M[:3, :3] = R
    c = pc.clone_template(t, share=False)
    c.mesh = t.mesh.copy()
    c.mesh.apply_transform(M)
    if t.shape is not None:
        try:
            import cadquery as cq
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
            from OCP.gp import gp_Trsf
            tr = gp_Trsf()
            tr.SetValues(*[float(x) for x in R[0]], 0.0, *[float(x) for x in R[1]], 0.0,
                         *[float(x) for x in R[2]], 0.0)
            c.shape = cq.Shape.cast(BRepBuilderAPI_Transform(t.shape.wrapped, tr, True).Shape())
        except Exception as ex:                         # the STEP export then carries the mesh of this part
            log.warning("B-rep of %s not turned (%s): mesh only", t.name, ex)
            c.shape = None
    c.info = {}
    c.rules = _copy.deepcopy(t.rules or {})
    pr.analyze(c)
    return c


def issues_in(t, R, material, box=(380.0, 284.0, 380.0)):
    """the print risks of part t in rotation R (as the suggestion rows of the order page) and how the orientation
    compares with the rule book's best one"""
    from . import suggestions as sg
    s = settings_for(material, box=box)
    t.rules = {"orientation": "auto"}
    prio = pc.part_weights(t, s)
    R = np.asarray(R, float)
    imap = pr.issue_map(t, R, s, prio)
    pen, _terms = pc.hp_penalty(t, R, prio, with_xsec=True)
    R0, pen0, _ = pc.Packer(s).best_orientation(t)
    V = np.asarray(t.mesh.vertices, float) @ R.T
    ext = np.ptp(V, axis=0)
    rows = []
    for i in imap["issues"]:
        if i["share"] < 0.01:
            continue
        rows.append(sg.S("warn" if i["share"] >= 0.05 else "info", i["label"],
                         f"{100 * i['share']:.0f} % of the surface in your orientation: {i['what']}.",
                         sg.DESIGN_FIX.get(i["key"], i["fix"]), i["rule"], sg.ISSUE_SOURCE.get(i["key"], "")))
    fits = bool(np.all(ext <= usable_box(box) + 1e-6))
    if not fits:
        rows.insert(0, sg.S("block", "Does not fit the build in this orientation",
                            f"{ext[0]:.0f} × {ext[1]:.0f} × {ext[2]:.0f} mm in your orientation.",
                            "Turn the part so it fits, or let the rule book choose.", "C-BOX", "HP56 p39"))
    worse = float(pen) > float(pen0) * 1.05 + 0.02
    e, up = euler_up(R)
    return dict(issues=rows, penalty=round(float(pen), 3), best_penalty=round(float(pen0), 3), worse=worse,
                up=up, height_mm=round(float(ext[2]), 1), fits=fits,
                verdict=("The rule book's orientation prints this part better (fewer risks)." if worse else
                         "As good as the rule book's orientation."))
