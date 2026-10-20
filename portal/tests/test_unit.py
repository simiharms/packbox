"""unit tests: prices, finish rules, passwords, upload content checks, suggestions, workload, accounting CSV"""
from __future__ import annotations

import io
import zipfile

import pytest

from orderportal import catalog, security as sec, suggestions


def test_finish_matrix_defaults(portal):
    with portal.Session() as db:
        assert catalog.finish_allowed(db, "PA12", ["dyeing"])[0]
        assert catalog.finish_allowed(db, "PA12", ["vapor_smoothing"])[0]
        assert catalog.finish_allowed(db, "PA12", ["dyeing", "vapor_smoothing"])[0]
        assert catalog.finish_allowed(db, "TPU", ["vapor_smoothing"])[0]
        ok, note = catalog.finish_allowed(db, "TPU", ["dyeing"])
        assert not ok and "dye" in note.lower()
        assert not catalog.finish_allowed(db, "TPU", ["dyeing", "vapor_smoothing"])[0]
        assert not catalog.finish_allowed(db, "ABS", [])[0]
        assert not catalog.finish_allowed(db, "PA12", ["chrome"])[0]


def test_owner_can_switch_tpu_dyeing_on(portal):
    with portal.Session() as db:
        m = catalog.get(db, "finish_matrix")
        m["TPU"]["dyeing"]["ok"] = True
        catalog.put(db, "finish_matrix", m)
        db.commit()
        assert catalog.finish_allowed(db, "TPU", ["dyeing"])[0]


def test_price_logic():
    prices = catalog.DEFAULTS["prices"]
    unit, total, lines = catalog.price_item(prices, "PA12", [], 1, 10.0, 100.0, 50.0)
    assert unit == pytest.approx(catalog.round5(0.8 * 10 + 0.06 * 100))
    unit_min, _, _ = catalog.price_item(prices, "PA12", [], 1, 0.1, 0.1, 1)
    assert unit_min == prices["materials"]["PA12"]["min_per_part"]
    u1, _, _ = catalog.price_item(prices, "PA12", [], 1, 20, 100, 50)
    u10, t10, l10 = catalog.price_item(prices, "PA12", [], 10, 20, 100, 50)
    assert u10 == pytest.approx(catalog.round5(u1 * 0.9), abs=0.05) and t10 == pytest.approx(u10 * 10)
    assert any("discount" in x for x in l10)
    uf, _, _ = catalog.price_item(prices, "PA12", ["dyeing"], 1, 20, 100, 50)
    assert uf > u1
    assert catalog.round5(1.02) == 1.0 and catalog.round5(1.03) == 1.05


def test_quote_vat_by_payment(portal):
    with portal.Session() as db:
        it = [dict(material="PA12", finishes=[], qty=2, volume_cm3=10, box_cm3=50, area_cm2=40, name="x")]
        q_t = catalog.quote(db, it, "twint")
        q_k = catalog.quote(db, it, "kostenstelle")
        assert q_t["vat"] > 0 and q_k["vat"] == 0 and q_t["net"] == q_k["net"]
        assert q_t["placeholder"] is True
        with pytest.raises(ValueError):
            catalog.quote(db, [dict(it[0], material="TPU", finishes=["dyeing"])], "twint")


def test_passwords():
    h = sec.hash_password("a long passphrase 1")
    assert h.startswith("$argon2id$")
    assert sec.verify_password(h, "a long passphrase 1")[0]
    assert not sec.verify_password(h, "wrong")[0]
    assert sec.password_problem("short") is not None
    assert sec.password_problem("password1") is not None
    assert sec.password_problem("aaaaaaaaaaaa") is not None
    assert sec.password_problem("simon.harms-2026x", "simon.harms@example.org") is not None
    assert sec.password_problem("correct horse battery") is None


def test_rate_limiter():
    rl = sec.RateLimiter()
    assert all(rl.hit("k", 3, 60) for _ in range(3))
    assert not rl.hit("k", 3, 60)
    assert rl.hit("other", 3, 60)


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_upload_checks(tmp_path):
    cap = 10_000_000
    step = b"ISO-10303-21;\nHEADER;\n"
    assert sec.check_upload("a.step", step, write(tmp_path, "a", step), len(step), cap, 1000) == "step"
    with pytest.raises(sec.UploadRejected):
        sec.check_upload("a.step", b"<html>", write(tmp_path, "b", b"<html>"), 6, cap, 1000)
    with pytest.raises(sec.UploadRejected):
        sec.check_upload("a.exe", step, write(tmp_path, "c", step), len(step), cap, 1000)
    with pytest.raises(sec.UploadRejected):
        sec.check_upload("a.step", step, write(tmp_path, "d", step), cap + 1, cap, 1000)
    # binary STL: header + count must match the size
    stl = b"\0" * 80 + (2).to_bytes(4, "little") + b"\0" * 100
    assert sec.check_upload("p.stl", stl[:4096], write(tmp_path, "e", stl), len(stl), cap, 1000) == "stl"
    with pytest.raises(sec.UploadRejected):                     # too many triangles
        big = b"\0" * 80 + (5000).to_bytes(4, "little") + b"\0" * 250000
        sec.check_upload("p.stl", big[:4096], write(tmp_path, "f", big), len(big), cap, 1000)
    bad = b"\0" * 80 + (7).to_bytes(4, "little") + b"\0" * 10
    with pytest.raises(sec.UploadRejected):
        sec.check_upload("p.stl", bad, write(tmp_path, "g", bad), len(bad), cap, 1000)
    asc = b"solid x\nfacet normal 0 0 1\n"
    assert sec.check_upload("p.stl", asc, write(tmp_path, "h", asc), len(asc), cap, 1000) == "stl"


def zipbytes(entries, compress=zipfile.ZIP_DEFLATED):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", compress) as z:
        for n, d in entries:
            z.writestr(n, d)
    return b.getvalue()


def test_3mf_checks(tmp_path):
    cap = 10_000_000
    good = zipbytes([("[Content_Types].xml", "<x/>"), ("3D/3dmodel.model", "<model/>")])
    assert sec.check_upload("b.3mf", good[:4096], write(tmp_path, "a.3mf", good), len(good), cap, 1000) == "3mf"
    for i, data in enumerate([
        zipbytes([("readme.txt", "hi")]),                                         # no model
        zipbytes([("3D/3dmodel.model", "<m/>"), ("../evil.sh", "x")]),           # path traversal
        zipbytes([("3D/3dmodel.model", "\0" * 50_000_000)]),                     # zip bomb (ratio)
        b"not a zip at all",
    ]):
        with pytest.raises(sec.UploadRejected):
            sec.check_upload("b.3mf", data[:4096], write(tmp_path, f"b{i}.3mf", data), len(data), cap, 1000)


def test_safe_name():
    assert sec.safe_name("../../etc/passwd") == "passwd"
    assert sec.safe_name("C:\\x\\part<script>.stl") == "part_script_.stl"
    assert sec.safe_name("") == "part"


def part(**kw):
    d = dict(dims=[100, 50, 20], volume_cm3=30.0, classes=[], fits=True, thin_share=0.0, hole_list=[], holes=0,
             cavities=0, materials={})
    d.update(kw)
    return d


def titles(s, sev=None):
    return [r["title"] for r in s["general"] if sev is None or r["severity"] == sev]


def test_suggestions_rules():
    box = (380, 284, 380)
    s = suggestions.for_part(part(fits=False, dims=[400, 50, 20]), box)
    assert "Larger than the build volume" in titles(s, "block")
    s = suggestions.for_part(part(volume_cm3=None), box)
    assert "The mesh is not closed" in titles(s, "block")
    s = suggestions.for_part(part(thin_share=0.2, classes=["thin_walls"]), box)
    assert "Thin walls and fine features" in titles(s, "warn")
    s = suggestions.for_part(part(hole_list=[dict(d=1.2, depth=5, axis=[0, 0, 1])], holes=1), box)
    assert "Small holes" in titles(s, "warn")
    assert any(r["title"] == "Small holes and smoothing" for r in s["finish"]["vapor_smoothing"])
    s = suggestions.for_part(part(classes=["plate", "flat_panel"]), box)
    assert "Flat panel: warpage" in titles(s, "warn")
    s = suggestions.for_part(part(classes=["dense"], thick_max_mm=40), box)
    assert "Massive part: sinks and elephant skin" in titles(s, "warn")
    s = suggestions.for_part(part(cavities=1, classes=["hollow"]), box)
    assert "Enclosed cavity: trapped powder and hot spots" in titles(s, "warn")
    s = suggestions.for_part(part(classes=["long_thin"]), box)
    assert "Long and thin: warpage and bending" in titles(s, "warn")
    s = suggestions.for_part(part(materials={"PA12": dict(height_mm=150, extent_mm=[30, 30, 150], issues=[], terms=[])}), box)
    assert "Tall in the build" in titles(s)
    # every rule cites an HP / partner source or is labelled a shop default
    for r in s["general"]:
        assert r["basis"] in (suggestions.HP, suggestions.PARTNER, suggestions.SHOP)
        assert r["basis"] != suggestions.HP or "HP" in r["source"]


def test_suggestions_tpu_and_issues():
    md = dict(height_mm=20, extent_mm=[100, 50, 20], issues=[dict(key="stair", label="Stair-stepping", rule="O-STAIR",
                                                                  share=0.2, what="w", fix="f")], terms=[])
    s = suggestions.for_part(part(classes=["plate"], materials={"PA12": md, "TPU": md}), (380, 284, 380))
    assert [r["title"] for r in s["material"]["PA12"]] == ["Stair-stepping"]
    tpu = [r["title"] for r in s["material"]["TPU"]]
    assert "TPU: large horizontal cross-sections" in tpu
    c = suggestions.counts(s, "TPU", ["vapor_smoothing"])
    assert c["warn"] >= 2


def test_no_non_hp_handbook_sources():
    """sources only HP / HP-partner documents or shop defaults (the owner's rule)"""
    import inspect
    src = inspect.getsource(suggestions)
    for bad in ("Materialise", "Protolabs", "Shapeways", "Sculpteo", "Xometry", "handbook"):
        assert bad.lower() not in src.lower().replace("no other handbook", "")
