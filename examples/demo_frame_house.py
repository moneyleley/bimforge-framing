"""
examples/demo_frame_house.py — end-to-end demo of bimforge/ifc/framing.py.

Builds a small but non-trivial 2-storey house (hip-roofed main volume +
gable-roofed wing, real door/window openings, floor framing between
storeys) entirely through the framing engine, the same way the real
BIMForge addon would after a wall-modeling session:

    1. plain WallSpec/FloorSpec/RoofWing parameter objects
       (in the real addon these get built by reading each element's
       BIMForge_Parameters pset off already-modeled IfcWall/IfcSlab
       entities -- see status-m2.md. This demo constructs them by hand
       so it stays runnable standalone, without the rest of bimforge/.)
    2. generate_*_framing() -> plain FramingMember lists (no IFC yet)
    3. emit_members_to_ifc() -> real IfcMember/IfcBeam entities
    4. write_takeoff_csv() -> lumber takeoff

Run: python3 examples/demo_frame_house.py
Outputs (next to this script): demo_framed_house.ifc, lumber_takeoff.csv
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.root
import ifcopenshell.api.unit

from bimforge.ifc import framing as fr

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Building parameters
# ---------------------------------------------------------------------------
L1_HEIGHT = 2.4  # storey height, base to top of top plates
L2_HEIGHT = 2.4
L1_ELEV = 0.0
L2_ELEV = L1_ELEV + L1_HEIGHT
EAVE_ELEV = L2_ELEV + L2_HEIGHT

STUD = "2x6"
PLATE = "2x6"
KT = "2x6"
HEADER = "2x10"
JOIST = "2x10"
RAFTER = "2x8"
RIDGE = "2x10"

# Main volume: 9m x 7m, hip roof. Wing: 4m x 3m off the back, gable roof
# (an L-shaped footprint -- exercises the multi-wing / documented valley
# limitation on purpose).
MAIN = dict(x0=0.0, y0=0.0, x1=9.0, y1=7.0)
WING = dict(x0=2.0, y0=7.0, x1=6.0, y1=10.0)


def rect_walls(x0, y0, x1, y1, base_elev, height, openings_by_edge=None, tag_prefix="W"):
    """4 WallSpecs going around a rectangle, counter-clockwise from the
    bottom edge. openings_by_edge: {edge_index: [WallOpening, ...]}."""
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    openings_by_edge = openings_by_edge or {}
    walls = []
    for i in range(4):
        start, end = corners[i], corners[(i + 1) % 4]
        walls.append(fr.WallSpec(
            start=start, end=end, base_elevation=base_elev, height=height,
            stud_size=STUD, plate_size=PLATE, king_trimmer_size=KT, header_size=HEADER,
            openings=openings_by_edge.get(i, []), tag=f"{tag_prefix}{i+1}",
        ))
    return walls


def build_members():
    all_members = []

    # ---- L1 walls ----
    main_l1_openings = {
        0: [fr.WallOpening("DOOR", 4.0, 0.914, 2.032, tag="D-01"),
            fr.WallOpening("WINDOW", 1.2, 1.2, 1.2, sill_height=0.9, tag="W-01")],
        1: [fr.WallOpening("WINDOW", 3.0, 1.5, 1.2, sill_height=0.9, tag="W-02")],
        3: [fr.WallOpening("WINDOW", 2.0, 1.2, 1.2, sill_height=0.9, tag="W-03")],
    }
    all_members += sum((fr.generate_wall_framing(w) for w in
                         rect_walls(**MAIN, base_elev=L1_ELEV, height=L1_HEIGHT,
                                    openings_by_edge=main_l1_openings, tag_prefix="L1-M")), [])

    wing_l1_openings = {2: [fr.WallOpening("DOOR", 1.0, 0.914, 2.032, tag="D-02")]}
    all_members += sum((fr.generate_wall_framing(w) for w in
                         rect_walls(**WING, base_elev=L1_ELEV, height=L1_HEIGHT,
                                    openings_by_edge=wing_l1_openings, tag_prefix="L1-W")), [])

    # ---- floor framing between L1 and L2 (joists run across the SHORT
    #      plan dimension so spans stay reasonable) ----
    main_floor = fr.FloorSpec(origin=(MAIN["x0"], MAIN["y0"]), run=MAIN["x1"] - MAIN["x0"],
                               span=MAIN["y1"] - MAIN["y0"], elevation=L2_ELEV,
                               joist_size=JOIST, tag="F-M")
    wing_floor = fr.FloorSpec(origin=(WING["x0"], WING["y0"]), run=WING["x1"] - WING["x0"],
                               span=WING["y1"] - WING["y0"], elevation=L2_ELEV,
                               joist_size=JOIST, tag="F-W")
    all_members += fr.generate_floor_framing(main_floor)
    all_members += fr.generate_floor_framing(wing_floor)

    # ---- L2 walls ----
    main_l2_openings = {
        0: [fr.WallOpening("WINDOW", 1.5, 1.2, 1.2, sill_height=0.9, tag="W-04"),
            fr.WallOpening("WINDOW", 5.5, 1.2, 1.2, sill_height=0.9, tag="W-05")],
        1: [fr.WallOpening("WINDOW", 3.0, 1.5, 1.2, sill_height=0.9, tag="W-06")],
        3: [fr.WallOpening("WINDOW", 2.0, 1.2, 1.2, sill_height=0.9, tag="W-07")],
    }
    all_members += sum((fr.generate_wall_framing(w) for w in
                         rect_walls(**MAIN, base_elev=L2_ELEV, height=L2_HEIGHT,
                                    openings_by_edge=main_l2_openings, tag_prefix="L2-M")), [])
    wing_l2_openings = {2: [fr.WallOpening("WINDOW", 1.2, 1.0, 1.0, sill_height=1.0, tag="W-08")]}
    all_members += sum((fr.generate_wall_framing(w) for w in
                         rect_walls(**WING, base_elev=L2_ELEV, height=L2_HEIGHT,
                                    openings_by_edge=wing_l2_openings, tag_prefix="L2-W")), [])

    # ---- roofs: hip over the main volume, gable over the wing ----
    main_wing_len = MAIN["x1"] - MAIN["x0"]
    main_wing_wid = MAIN["y1"] - MAIN["y0"]
    main_roof = fr.RoofWing(origin=(MAIN["x0"], MAIN["y0"]), length=main_wing_len, width=main_wing_wid,
                             eave_elevation=EAVE_ELEV, pitch_rise=6, pitch_run=12, style="HIP",
                             rafter_size=RAFTER, ridge_size=RIDGE, overhang=0.4572, tag="R-M")
    sub_wing_len = WING["x1"] - WING["x0"]
    sub_wing_wid = WING["y1"] - WING["y0"]
    sub_roof = fr.RoofWing(origin=(WING["x0"], WING["y0"]), length=sub_wing_len, width=sub_wing_wid,
                            eave_elevation=EAVE_ELEV, pitch_rise=6, pitch_run=12, style="GABLE",
                            rafter_size=RAFTER, ridge_size=RIDGE, overhang=0.4572, tag="R-W")

    all_members += fr.frame_wing(main_roof)
    all_members += fr.frame_wing(sub_roof)
    all_members += fr.frame_gable_pediment(sub_roof, end="START")
    all_members += fr.frame_gable_pediment(sub_roof, end="END")

    return all_members


def build_ifc(members):
    f = ifcopenshell.file(schema="IFC4")
    ifcopenshell.api.root.create_entity(f, ifc_class="IfcProject", name="BIMForge Framing Demo House")
    ifcopenshell.api.unit.assign_unit(f, length={"is_metric": True, "raw": "METERS"})
    model_ctx = ifcopenshell.api.context.add_context(f, context_type="Model")
    body_ctx = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model_ctx
    )
    site = ifcopenshell.api.root.create_entity(f, ifc_class="IfcSite", name="Site")
    building = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuilding", name="Demo House")
    l1 = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="L1")
    l1.Elevation = L1_ELEV
    l2 = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="L2")
    l2.Elevation = L2_ELEV
    roof_storey = ifcopenshell.api.root.create_entity(f, ifc_class="IfcBuildingStorey", name="Roof")
    roof_storey.Elevation = EAVE_ELEV

    project = f.by_type("IfcProject")[0]
    ifcopenshell.api.aggregate.assign_object(f, relating_object=project, products=[site])
    ifcopenshell.api.aggregate.assign_object(f, relating_object=site, products=[building])
    ifcopenshell.api.aggregate.assign_object(f, relating_object=building, products=[l1, l2, roof_storey])

    # bucket members to their nearest storey purely for spatial containment
    # (doesn't affect geometry -- world placements are absolute either way)
    def storey_for(m: fr.FramingMember):
        z = min(m.start[2], m.end[2])
        if z >= EAVE_ELEV - 1e-6:
            return roof_storey
        if z >= L2_ELEV - 1e-6:
            return l2
        return l1

    created = []
    for storey, group in (
        (l1, [m for m in members if storey_for(m) is l1]),
        (l2, [m for m in members if storey_for(m) is l2]),
        (roof_storey, [m for m in members if storey_for(m) is roof_storey]),
    ):
        created += fr.emit_members_to_ifc(f, body_ctx, storey, group)

    return f, created


def main():
    members = build_members()
    print(f"Generated {len(members)} framing members (pure python, no IFC yet)")

    by_role = {}
    for m in members:
        by_role[m.role] = by_role.get(m.role, 0) + 1
    for role, count in sorted(by_role.items(), key=lambda kv: -kv[1]):
        print(f"  {role:14s} {count:4d}")

    f, created = build_ifc(members)
    ifc_path = os.path.join(HERE, "demo_framed_house.ifc")
    f.write(ifc_path)
    print(f"\nWrote {ifc_path} ({len(created)} IfcMember/IfcBeam entities)")

    # round-trip sanity check, same spirit as every prior milestone's
    # "IFC4 save/open round-trip" test
    f2 = ifcopenshell.open(ifc_path)
    n_members = len(f2.by_type("IfcMember"))
    n_beams = len(f2.by_type("IfcBeam"))
    assert n_members + n_beams == len(created), "round-trip entity count mismatch"
    print(f"Round-trip OK: {n_members} IfcMember + {n_beams} IfcBeam after reopen")

    csv_path = os.path.join(HERE, "lumber_takeoff.csv")
    lines = fr.write_takeoff_csv(csv_path, members)
    total_bf = sum(l.board_feet for l in lines)
    total_pieces = sum(l.quantity for l in lines)
    print(f"\nWrote {csv_path}")
    print(f"Lumber takeoff: {total_pieces} pieces, {total_bf:,.0f} board feet, {len(lines)} size/length lines")

    return members


if __name__ == "__main__":
    main()
