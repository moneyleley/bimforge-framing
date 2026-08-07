# Integrating the framing engine into bimforge/

## Files
```
bimforge/ifc/framing.py          -> drop into your existing bimforge/ifc/
bimforge/blender/ops_framing.py  -> drop into your existing bimforge/blender/
tests/test_framing.py            -> drop into your existing tests/
examples/demo_frame_house.py     -> standalone demo, run as-is (see below)
examples/render_preview.py       -> optional matplotlib preview, standalone
claude/status-framing-v0.10.md   -> project status doc
```

## framing.py
Zero dependencies beyond `ifcopenshell` (already a project dependency) and
the standard library. No changes needed — copy it in and
`from bimforge.ifc import framing` works immediately, same as any other
`ifc/*.py` module.

Run its test suite on its own before wiring up the Blender layer:
```
pip install pytest --break-system-packages   # if not already present
python3 -m pytest tests/test_framing.py -v
```
All 22 should pass headless, no Blender required — same pattern as every
prior milestone's "tested headless via pip `bpy` module" convention.

## ops_framing.py — 3 integration points
This file is written against what architecture.md documents about
store.py/sync.py, not their literal source (unavailable in the session
that built this). Search for `ADAPT:` — three spots:

1. **`_active_ifc_file()`** — currently `return IfcStore.file`. Point this
   at however your real `IfcStore` exposes the active `ifcopenshell.file`.
2. **`_body_context()`** — tries `IfcStore.body_context` first, falls back
   to searching the file for the Body sub-context by name. If store.py
   already caches this (likely, since project.py sets it up), prefer that.
3. **`IfcStore.get_element(obj)`** (used in 3 places) — GlobalId-based
   Blender-object → IfcElement lookup. architecture.md confirms objects
   are linked by GlobalId in a custom property, so this should be a thin
   wrapper either way; match it to your actual accessor name.

Also uses `sync.refresh()` after every generation call to rebuild
viewport meshes for the newly-created entities — adjust the call if your
sync module's refresh entry point has a different name or needs a more
targeted arg (e.g. a list of new entities rather than a full refresh).

`_wall_spec_from_object()` assumes wall params live in a
`BIMForge_Parameters` pset with keys `start`/`end`/`base_elevation`/
`height` (matching status-m2's JSON-pset convention) and that door/window
openings are reachable via `element.HasOpenings[*].RelatedOpeningElement
.HasFillings[*].RelatedBuildingElement`, each with its own
`BIMForge_Parameters` pset holding `distance_along_wall`/`width`/
`height`/`sill_height`. If your actual wall pset schema differs, this is
the one function to adjust — everything it hands off to
(`generate_wall_framing` onward) is real, tested code that doesn't change.

## Panel placement
`BIMFORGE_PT_framing` registers under `bl_category = "BIMForge"`, as a
peer to the Project/Architecture/Structure/MEP/Documentation/Coordination
sub-panels architecture.md describes. Confirm that category string
matches what ui.py uses for the others (single string constant, should be
a one-line check).

## Demo / examples
`demo_frame_house.py` and `render_preview.py` are standalone — they
construct `WallSpec`/`FloorSpec`/`RoofWing` by hand rather than reading
them from Blender objects, so they run with just `ifcopenshell` +
`matplotlib` installed, no addon install required:
```
python3 examples/demo_frame_house.py     # -> demo_framed_house.ifc, lumber_takeoff.csv
python3 examples/render_preview.py       # -> framing_preview.png
```
Useful as a regression check after any future edit to framing.py: if the
member counts or the render silhouette change unexpectedly, something moved.
