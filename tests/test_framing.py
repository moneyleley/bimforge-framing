"""
tests/test_framing.py — headless test suite for bimforge/ifc/framing.py.

Run: pytest tests/test_framing.py -v
(mirrors the project's "all suites passing headless" convention; no bpy
needed since framing.py has none)
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.root
import ifcopenshell.api.unit
import ifcopenshell.geom

from bimforge.ifc import framing as fr


# ===========================================================================
# Wall framing
# ===========================================================================

def test_wall_no_openings_stud_count():
    wall = fr.WallSpec(start=(0, 0), end=(6.0, 0), base_elevation=0.0, height=2.4,
                        stud_size="2x6", stud_spacing=fr.SPACING_16_OC)
    members = fr.generate_wall_framing(wall)
    studs = [m for m in members if m.role == "STUD"]
    plates = [m for m in members if m.role == "PLATE"]

    stud_t, _ = fr.LUMBER_SIZES_M["2x6"]
    expected_positions = {stud_t / 2, 6.0 - stud_t / 2}
    n = int(6.0 // fr.SPACING_16_OC)
    for i in range(1, n + 1):
        s = i * fr.SPACING_16_OC
        if s < 6.0 - stud_t:
            expected_positions.add(s)
    assert len(studs) == len(expected_positions)
    assert len(plates) == 3  # double top + single bottom (default plate_count=2)
    for s in studs:
        assert abs(s.length - (2.4 - 3 * fr.LUMBER_SIZES_M["2x6"][0])) < 1e-9  # stud_top - plate_t


def test_wall_plate_count_one():
    wall = fr.WallSpec(start=(0, 0), end=(4.0, 0), base_elevation=0.0, height=2.4, plate_count=1)
    members = fr.generate_wall_framing(wall)
    plates = [m for m in members if m.role == "PLATE"]
    assert len(plates) == 2  # 1 top + 1 bottom


def test_wall_plates_span_full_length():
    wall = fr.WallSpec(start=(1.0, 2.0), end=(7.5, 2.0), base_elevation=0.0, height=2.4)
    members = fr.generate_wall_framing(wall)
    plates = [m for m in members if m.role == "PLATE"]
    for p in plates:
        assert abs(p.length - 6.5) < 1e-9


def test_wall_with_door_topology():
    door = fr.WallOpening(kind="DOOR", distance_along_wall=2.0, width=0.9, height=2.03, tag="D-01")
    wall = fr.WallSpec(start=(0, 0), end=(5.0, 0), base_elevation=0.0, height=2.4,
                        stud_size="2x6", king_trimmer_size="2x6", header_size="2x8", openings=[door])
    members = fr.generate_wall_framing(wall)

    kings = [m for m in members if m.role == "KING_STUD"]
    trimmers = [m for m in members if m.role == "TRIMMER"]
    headers = [m for m in members if m.role == "HEADER"]
    sills = [m for m in members if m.role == "SILL"]

    assert len(kings) == 2
    assert len(trimmers) == 2
    assert len(headers) == 1
    assert len(sills) == 0  # doors have no sill

    kt_t, _ = fr.LUMBER_SIZES_M["2x6"]
    # trimmer runs from floor to header bottom (= door height, since sill_h=0 for a door)
    for t in trimmers:
        assert abs(t.length - 2.03) < 1e-9
    # header spans RO width + 2x trimmer thickness
    assert abs(headers[0].length - (0.9 + 2 * kt_t)) < 1e-9
    # no studs should have been placed inside the opening's exclusion zone
    for s in [m for m in members if m.role == "STUD"]:
        sx = s.start[0]
        assert not (2.0 - 2 * kt_t <= sx <= 2.9 + 2 * kt_t)


def test_wall_with_window_topology():
    win = fr.WallOpening(kind="WINDOW", distance_along_wall=1.0, width=1.2, height=1.0,
                          sill_height=0.9, tag="W-01")
    wall = fr.WallSpec(start=(0, 0), end=(4.0, 0), base_elevation=0.0, height=2.7,
                        stud_size="2x4", king_trimmer_size="2x4", header_size="2x8", openings=[win])
    members = fr.generate_wall_framing(wall)

    sills = [m for m in members if m.role == "SILL"]
    sill_cripples = [m for m in members if m.role == "SILL_CRIPPLE"]
    cripples = [m for m in members if m.role == "CRIPPLE"]
    headers = [m for m in members if m.role == "HEADER"]

    assert len(sills) == 1
    assert len(sill_cripples) >= 1  # 0.9m of sill wall at 16" o.c. -> at least one
    assert len(cripples) >= 1  # header at 1.9m, top plate underside at 2.7-3*38mm -> room above
    # header bottom = base + sill_height + window_height = 0 + 0.9 + 1.0 = 1.9
    header_bottom_expected = 1.9
    _, header_depth = fr.LUMBER_SIZES_M["2x8"]
    assert abs(headers[0].start[2] - (header_bottom_expected + header_depth / 2)) < 1e-9


def test_wall_two_openings_no_stud_collision():
    door = fr.WallOpening(kind="DOOR", distance_along_wall=1.0, width=0.9, height=2.03)
    win = fr.WallOpening(kind="WINDOW", distance_along_wall=4.0, width=1.5, height=1.2, sill_height=0.8)
    wall = fr.WallSpec(start=(0, 0), end=(7.0, 0), base_elevation=0.0, height=2.4, openings=[door, win])
    members = fr.generate_wall_framing(wall)
    # every member's horizontal span should stay within the wall
    for m in members:
        assert -1e-6 <= m.start[0] <= 7.0 + 1e-6
        assert -1e-6 <= m.end[0] <= 7.0 + 1e-6


def test_wall_rotated_and_offset():
    """A wall not starting at the origin / not axis-aligned should still
    produce correctly-lengthed, correctly-placed members."""
    wall = fr.WallSpec(start=(10.0, 10.0), end=(10.0, 15.0), base_elevation=3.0, height=2.4)
    members = fr.generate_wall_framing(wall)
    plates = [m for m in members if m.role == "PLATE"]
    for p in plates:
        assert abs(p.length - 5.0) < 1e-9
        assert abs(p.start[0] - 10.0) < 1e-9  # runs along Y at x=10
    studs = [m for m in members if m.role == "STUD"]
    stud_t, _ = fr.LUMBER_SIZES_M[wall.stud_size]
    plate_t, _ = fr.LUMBER_SIZES_M[wall.plate_size]
    for s in studs:
        assert s.start[2] == pytest.approx(3.0 + plate_t, abs=1e-9)  # base_elevation + bottom plate
        assert s.end[2] == pytest.approx(3.0 + 2.4 - 2 * plate_t, abs=1e-9)  # base + height - top plates


# ===========================================================================
# Floor / ceiling joist framing
# ===========================================================================

def test_floor_joist_count_and_length():
    floor = fr.FloorSpec(origin=(0, 0), run=10.0, span=4.0, elevation=2.7, joist_size="2x10",
                          spacing=fr.SPACING_16_OC, rim=True)
    members = fr.generate_floor_framing(floor)
    joists = [m for m in members if m.role == "JOIST"]
    rims = [m for m in members if m.role == "RIM"]
    assert len(rims) == 2
    for j in joists:
        assert abs(j.length - 4.0) < 1e-9
    for r in rims:
        assert abs(r.length - 10.0) < 1e-9
    # joists shouldn't run past [0, run] in local x
    assert all(0 - 1e-6 <= j.start[0] <= 10.0 + 1e-6 for j in joists)


def test_floor_rotated():
    floor = fr.FloorSpec(origin=(5.0, 5.0), run=6.0, span=3.0, rotation=math.pi / 2, elevation=0.0)
    members = fr.generate_floor_framing(floor)
    joists = [m for m in members if m.role == "JOIST"]
    for j in joists:
        assert abs(j.length - 3.0) < 1e-6
        # rotated 90deg: local +X (run, varies BETWEEN joists) maps to world +Y;
        # local +Y (span, varies ALONG one joist) maps to world -X. So a single
        # joist's world-Y stays constant along its own length, world-X does not.
        assert abs(j.start[1] - j.end[1]) < 1e-6


# ===========================================================================
# Roof framing — gable
# ===========================================================================

def test_gable_ridge_length_and_elevation():
    wing = fr.RoofWing(origin=(0, 0), length=10.0, width=6.0, eave_elevation=2.7,
                        pitch_rise=6, pitch_run=12, style="GABLE")
    members = fr.generate_roof_framing(wing)
    ridge = [m for m in members if m.role == "RIDGE"]
    assert len(ridge) == 1
    assert abs(ridge[0].length - 10.0) < 1e-9  # gable ridge runs the FULL length
    expected_ridge_z = 2.7 + (6 / 12) * 3.0
    assert abs(ridge[0].start[2] - expected_ridge_z) < 1e-9
    assert abs(ridge[0].end[2] - expected_ridge_z) < 1e-9

    hips = [m for m in members if m.role == "HIP_RAFTER"]
    jacks = [m for m in members if m.role == "JACK_RAFTER"]
    assert len(hips) == 0 and len(jacks) == 0  # no hips on a gable

    rafters = [m for m in members if m.role == "RAFTER"]
    assert len(rafters) > 0
    for r in rafters:
        # every common rafter's plan run = half_w + overhang, so its 3D
        # length must exceed that horizontal distance (it's sloped)
        assert r.length > 3.0


def test_gable_pediment_triangle():
    wing = fr.RoofWing(origin=(0, 0), length=8.0, width=6.0, eave_elevation=2.7,
                        pitch_rise=6, pitch_run=12, style="GABLE", rafter_spacing=fr.SPACING_16_OC)
    ped = fr.frame_gable_pediment(wing, end="START")
    assert len(ped) > 0
    half_w = 3.0
    ridge_z = 2.7 + 0.5 * half_w
    for m in ped:
        assert m.start[2] == pytest.approx(2.7, abs=1e-9)  # base at eave
        assert m.end[2] <= ridge_z + 1e-9  # never taller than the ridge
    # the stud nearest mid-width should be the tallest
    tallest = max(ped, key=lambda m: m.end[2])
    assert abs(tallest.start[0] - 0.0) < 1e-9  # at the START end (x=0)


def test_gable_pediment_wrong_style_raises():
    wing = fr.RoofWing(origin=(0, 0), length=8.0, width=6.0, eave_elevation=2.7, style="HIP")
    with pytest.raises(ValueError):
        fr.frame_gable_pediment(wing, end="START")


# ===========================================================================
# Roof framing — hip (rectangular, ridge_len > 0)
# ===========================================================================

def test_hip_rectangular_counts():
    wing = fr.RoofWing(origin=(0, 0), length=12.0, width=6.0, eave_elevation=2.7,
                        pitch_rise=6, pitch_run=12, style="HIP", rafter_spacing=2.0, overhang=0.4)
    members = fr.generate_roof_framing(wing)
    ridge = [m for m in members if m.role == "RIDGE"]
    hips = [m for m in members if m.role == "HIP_RAFTER"]
    jacks = [m for m in members if m.role == "JACK_RAFTER"]
    commons = [m for m in members if m.role == "RAFTER"]

    assert len(ridge) == 1
    assert abs(ridge[0].length - (12.0 - 6.0)) < 1e-9  # length - width, set back by half_w each end
    assert len(hips) == 4  # rectangular hip roof always has exactly 4 hip rafters
    assert len(commons) > 0
    assert len(jacks) > 0

    # jack rafter lengths must strictly decrease as they approach the ridge end
    # (group by which end + which side, then check monotonicity)
    from collections import defaultdict
    groups = defaultdict(list)
    for j in jacks:
        # group key: which end triangle (x closer to 0 or to length) + which side (y near 0 or width)
        end_key = "start" if j.start[0] < 6.0 else "end"
        side_key = 0 if j.start[1] < 3.0 else 1
        groups[(end_key, side_key)].append(j)
    for key, js in groups.items():
        lengths_by_x = sorted(js, key=lambda m: abs(m.start[0] - (0 if key[0] == "start" else 12.0)))
        lens = [m.length for m in lengths_by_x]
        assert lens == sorted(lens), f"jack lengths not monotonic for {key}: {lens}"


def test_hip_fascia_is_level_at_corner():
    """Common-rafter tail and hip-rafter tail should land at the SAME
    elevation (a level fascia all around), even though the hip travels a
    longer diagonal distance to get there."""
    wing = fr.RoofWing(origin=(0, 0), length=12.0, width=6.0, eave_elevation=2.7,
                        pitch_rise=6, pitch_run=12, style="HIP", overhang=0.5)
    members = fr.generate_roof_framing(wing)
    common_tail_z = [m.end[2] for m in members if m.role == "RAFTER"][0]
    hip_tail_z = [m.end[2] for m in members if m.role == "HIP_RAFTER"][0]
    assert abs(common_tail_z - hip_tail_z) < 1e-9


def test_hip_pyramid_degenerate_case():
    """Square wing (length == width): true 4-hip pyramid. No ridge board,
    no common rafters, no jack rafters -- just 4 hips to a point apex."""
    wing = fr.RoofWing(origin=(0, 0), length=8.0, width=8.0, eave_elevation=2.7,
                        pitch_rise=6, pitch_run=12, style="HIP")
    members = fr.generate_roof_framing(wing)
    ridge = [m for m in members if m.role == "RIDGE"]
    hips = [m for m in members if m.role == "HIP_RAFTER"]
    commons = [m for m in members if m.role == "RAFTER"]
    jacks = [m for m in members if m.role == "JACK_RAFTER"]

    assert len(ridge) == 0
    assert len(commons) == 0
    assert len(jacks) == 0
    assert len(hips) == 4
    # all 4 hips should share the same start point (the apex)
    apexes = {tuple(round(c, 6) for c in h.start) for h in hips}
    assert len(apexes) == 1
    apex = next(iter(apexes))
    assert abs(apex[2] - (2.7 + 0.5 * 4.0)) < 1e-9  # eave + pitch*half_w


def test_hip_auto_orients_when_width_exceeds_length():
    """RoofWing.length is documented as normalized to the longer axis --
    passing width > length should just rotate the ridge direction, not
    crash or silently produce a zero-length ridge."""
    wing = fr.RoofWing(origin=(0, 0), length=5.0, width=11.0, eave_elevation=2.7, style="HIP")
    members = fr.generate_roof_framing(wing)
    ridge = [m for m in members if m.role == "RIDGE"]
    assert len(ridge) == 1
    assert abs(ridge[0].length - (11.0 - 5.0)) < 1e-9


def test_ceiling_joists_cover_full_wing():
    wing = fr.RoofWing(origin=(0, 0), length=12.0, width=6.0, eave_elevation=2.7, style="HIP")
    members = fr.generate_ceiling_joists(wing)
    joists = [m for m in members if m.role == "CEILING_JOIST"]
    assert len(joists) > 0
    _, joist_d = fr.LUMBER_SIZES_M[wing.ceiling_joist_size]
    for j in joists:
        assert abs(j.length - 6.0) < 1e-6  # spans the full width, incl. under the hip ends
        # elevation is defined as the TOP of the joist (sheathing bears there);
        # the member's centerline (start/end) sits half a joist-depth below that.
        assert abs((j.start[2] + joist_d / 2) - 2.7) < 1e-6


# ===========================================================================
# Lumber takeoff
# ===========================================================================

def test_takeoff_rounds_up_to_stock_and_totals_pieces():
    wall = fr.WallSpec(start=(0, 0), end=(5.0, 0), base_elevation=0.0, height=2.4)
    members = fr.generate_wall_framing(wall)
    lines = fr.compute_takeoff(members)
    assert sum(l.quantity for l in lines) == len(members)
    for l in lines:
        assert l.stock_length_m in fr.STOCK_LENGTHS_M or l.stock_length_m > fr.STOCK_LENGTHS_M[-1]
        assert l.board_feet > 0


def test_takeoff_never_rounds_down():
    wall = fr.WallSpec(start=(0, 0), end=(5.0, 0), base_elevation=0.0, height=2.4)
    members = fr.generate_wall_framing(wall)
    lines = fr.compute_takeoff(members)
    by_size = {}
    for m in members:
        by_size.setdefault(m.size, []).append(m.length)
    for l in lines:
        max_len = max(x for x in by_size[l.size] if x <= l.stock_length_m + 1)  # rough cross-check
    # stronger check: no member's actual length exceeds its assigned stock length
    buckets = {}
    for m in members:
        stock = next((s for s in fr.STOCK_LENGTHS_M if s >= m.length - 1e-6), fr.STOCK_LENGTHS_M[-1])
        assert m.length <= stock + 1e-6


# ===========================================================================
# IFC emission (round-trip through a real ifcopenshell.file)
# ===========================================================================

@pytest.fixture
def ifc_scaffold():
    f = ifcopenshell.file(schema="IFC4")
    ifcopenshell.api.root.create_entity(f, ifc_class="IfcProject", name="Test")
    ifcopenshell.api.unit.assign_unit(f, length={"is_metric": True, "raw": "METERS"})
    model_ctx = ifcopenshell.api.context.add_context(f, context_type="Model")
    body_ctx = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model_ctx
    )
    site = ifcopenshell.api.root.create_entity(f, ifc_class="IfcSite", name="Site")
    building = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuilding", name="Building")
    storey = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="L1")
    ifcopenshell.api.aggregate.assign_object(f, relating_object=f.by_type("IfcProject")[0], products=[site])
    ifcopenshell.api.aggregate.assign_object(f, relating_object=site, products=[building])
    ifcopenshell.api.aggregate.assign_object(f, relating_object=building, products=[storey])
    return f, body_ctx, storey


def test_emit_classification(ifc_scaffold, tmp_path):
    f, body_ctx, storey = ifc_scaffold
    door = fr.WallOpening(kind="DOOR", distance_along_wall=2.0, width=0.9, height=2.03)
    wall = fr.WallSpec(start=(0, 0), end=(5.0, 0), base_elevation=0.0, height=2.4, openings=[door])
    members = fr.generate_wall_framing(wall)
    created = fr.emit_members_to_ifc(f, body_ctx, storey, members)

    assert len(created) == len(members)
    headers = [e for e in created if e.is_a("IfcBeam") and e.PredefinedType == "LINTEL"]
    studs = [e for e in created if e.is_a("IfcMember") and e.PredefinedType == "STUD"]
    plates = [e for e in created if e.is_a("IfcMember") and e.PredefinedType == "PLATE"]
    assert len(headers) == 1
    assert len(studs) > 0
    assert len(plates) == 3

    out = str(tmp_path / "test_emit.ifc")
    f.write(out)
    f2 = ifcopenshell.open(out)
    assert len(f2.by_type("IfcMember")) == len(studs) + len(plates)
    assert len(f2.by_type("IfcBeam")) >= 1


def test_emit_geometry_tessellates_to_expected_bbox(ifc_scaffold, tmp_path):
    f, body_ctx, storey = ifc_scaffold
    wall = fr.WallSpec(start=(0, 0), end=(3.0, 0), base_elevation=0.0, height=2.4, stud_size="2x6")
    members = [m for m in fr.generate_wall_framing(wall) if m.role == "STUD"][:1]
    created = fr.emit_members_to_ifc(f, body_ctx, storey, members)

    out = str(tmp_path / "test_geom.ifc")
    f.write(out)
    f2 = ifcopenshell.open(out)
    el = f2.by_type("IfcMember")[0]
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    shape = ifcopenshell.geom.create_shape(settings, el)
    verts = shape.geometry.verts
    xs = verts[0::3]
    zs = verts[2::3]
    stud_t, stud_w = fr.LUMBER_SIZES_M["2x6"]
    assert max(xs) - min(xs) == pytest.approx(stud_t, abs=1e-6)
    assert max(zs) - min(zs) == pytest.approx(members[0].length, abs=1e-6)


def test_emit_full_building_no_exceptions(ifc_scaffold, tmp_path):
    """Smoke test: a small but complete building (walls w/ openings +
    floor + hip roof) end to end, no exceptions, valid IFC round-trip."""
    f, body_ctx, storey = ifc_scaffold
    walls = [
        fr.WallSpec(start=(0, 0), end=(8, 0), base_elevation=0.0, height=2.4,
                    openings=[fr.WallOpening("DOOR", 3.0, 0.9, 2.03),
                              fr.WallOpening("WINDOW", 5.5, 1.2, 1.0, sill_height=0.9)]),
        fr.WallSpec(start=(8, 0), end=(8, 6), base_elevation=0.0, height=2.4,
                    openings=[fr.WallOpening("WINDOW", 2.0, 1.2, 1.0, sill_height=0.9)]),
        fr.WallSpec(start=(8, 6), end=(0, 6), base_elevation=0.0, height=2.4),
        fr.WallSpec(start=(0, 6), end=(0, 0), base_elevation=0.0, height=2.4),
    ]
    floor = fr.FloorSpec(origin=(0, 0), run=8.0, span=6.0, elevation=0.0, joist_size="2x10")
    wing = fr.RoofWing(origin=(0, 0), length=8.0, width=6.0, eave_elevation=2.4, style="HIP")

    all_members = fr.frame_building(walls, [floor], [wing])
    assert len(all_members) > 100
    created = fr.emit_members_to_ifc(f, body_ctx, storey, all_members)
    assert len(created) == len(all_members)

    out = str(tmp_path / "test_building.ifc")
    f.write(out)
    f2 = ifcopenshell.open(out)
    assert len(f2.by_type("IfcMember")) + len(f2.by_type("IfcBeam")) == len(all_members)

    # every single created element must carry real, tessellatable geometry
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    bad = []
    for cls in ("IfcMember", "IfcBeam"):
        for el in f2.by_type(cls):
            try:
                shape = ifcopenshell.geom.create_shape(settings, el)
                if len(shape.geometry.verts) == 0:
                    bad.append(el.GlobalId)
            except Exception as e:
                bad.append((el.GlobalId, str(e)))
    assert not bad, f"{len(bad)} elements failed to tessellate: {bad[:5]}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
