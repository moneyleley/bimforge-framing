# bimforge-framing

Parametric wood stick-framing engine for **BIMForge** — v0.10.0.

Generates real IFC4 framing members (studs, plates, joists, rafters and more) from wall, floor, and roof parameters, with a lumber takeoff, a Blender operator layer, and a headless test suite.

![Framing preview](examples/framing_preview.png)

## What it does

- **Wall framing** — plates, studs at spacing, full rough-opening topology: king studs, trimmers, headers, cripples, plus sill and sill cripples for windows.
- **Floor/ceiling framing** — joists with rim/band joists and cantilever support; the same generator doubles as the ceiling-joist generator for roofs.
- **Roof framing** — ridge and common rafters; HIP roofs add 4 hip rafters plus jack rafters with correct length tapering; GABLE roofs add a full-length ridge and triangular gable-pediment stud infill. `frame_wing()` / `frame_building()` convenience wrappers handle multi-wing buildings.
- **IFC classification** — verified against the real IFC4 schema via ifcopenshell introspection: `IfcMember`/STUD, `IfcMember`/PLATE, `IfcMember`/RAFTER, `IfcBeam`/JOIST, `IfcBeam`/LINTEL.
- **Lumber takeoff** — `compute_takeoff` / `write_takeoff_csv` group members by (size, stock length rounded up) with board-feet on nominal dimensions.

## Layout

```
bimforge/ifc/framing.py          Pure-Python framing engine (no bpy; ifcopenshell + stdlib only)
bimforge/blender/ops_framing.py  Blender operators + N-panel (4 operators, scene properties)
tests/test_framing.py            22 pytest cases, all passing headless
examples/demo_frame_house.py     2-storey L-shaped demo house — 495 members, real IFC4 output
examples/render_preview.py       Matplotlib preview renderer for the generated geometry
examples/demo_framed_house.ifc   Generated IFC4 file from the demo
examples/lumber_takeoff.csv      Generated takeoff (8,138 board-ft across 15 size/length lines)
claude/status-framing-v0.10.md   Project status / engineering notes for this milestone
README_INTEGRATION.md            How to integrate into an existing BIMForge tree
```

## Quick start

```bash
pip install ifcopenshell pytest

# Run the test suite (headless, no Blender required)
python3 -m pytest tests/test_framing.py -v

# Build the demo house and takeoff
python3 examples/demo_frame_house.py

# Render a preview image of the generated geometry
python3 examples/render_preview.py
```

## Integration

`bimforge/ifc/framing.py` drops into an existing BIMForge tree unchanged. `bimforge/blender/ops_framing.py` has three integration points marked `ADAPT:` that need wiring to your real `IfcStore` — see [README_INTEGRATION.md](README_INTEGRATION.md) for details.

## Known limitations

No birdsmouth/tail cuts (straight prismatic members only), multi-wing valleys are not mitred, hip/jack rafter tails are cut at the wall face without overhang mitres, wall corner studs are not consolidated, and there is no gable rake ladder/barge framing yet. See `claude/status-framing-v0.10.md` for the full engineering notes, gotchas found, and roadmap.
