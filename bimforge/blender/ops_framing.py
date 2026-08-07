"""
bimforge/blender/ops_framing.py — Blender operator/UI layer for framing.py.

Same shape as every other blender/ops_*.py: a thin shell that reads Scene
PropertyGroup parameters + each element's BIMForge_Parameters pset (the
M2 convention -- status-m2.md), calls the pure ifc/framing.py logic, and
refreshes the viewport.

HONESTY NOTE ON INTEGRATION: this session has architecture.md and the
status-*.md files, but not the literal source of store.py / sync.py /
props.py / ui.py (those were delivered as zips in earlier sessions this
one can't see -- conversation_search came back empty, see the top of this
chat). Two things follow from that:

  1. Everything that only touches framing.py (all the parameter reading,
     WallSpec/FloorSpec/RoofWing construction, calling generate_*_framing,
     calling emit_members_to_ifc) is real and needs no adaptation --
     framing.py is real and independently tested.
  2. The handful of spots that need "the active ifcopenshell.file" and
     "Blender object <-> IfcElement" are written against the ONE thing
     architecture.md states explicitly -- objects are linked to their IFC
     entity by GlobalId in a custom property -- and marked ADAPT: where
     I've had to guess the surrounding access pattern (e.g. exactly how
     IfcStore exposes the active file). Search this file for "ADAPT:" --
     there are 3 such spots, all small.
"""
import json

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from ..ifc import framing as fr

# ADAPT: replace with the real import if the module path differs.
from ..ifc.store import IfcStore  # architecture.md: "IfcStore: file lifecycle (new/open/save), id<->entity lookup"
from . import sync  # architecture.md: "entity -> Blender mesh/object sync (geom iterator)"


def _read_pset_json(element, pset_name: str, prop_name: str = "Data"):
    """Find `pset_name` by NAME among element.IsDefinedBy (not just index
    [0] -- an element can carry other psets too, e.g. Qto_* per
    architecture.md section 4) and json.loads its `prop_name` property.
    Returns None if the element has no such pset."""
    for rel in getattr(element, "IsDefinedBy", None) or []:
        pdef = rel.RelatingPropertyDefinition
        if not pdef.is_a("IfcPropertySet") or pdef.Name != pset_name:
            continue
        for prop in pdef.HasProperties:
            if prop.Name == prop_name:
                return json.loads(prop.NominalValue.wrappedValue)
    return None


LUMBER_SIZE_ITEMS = [
    (k, k, f"actual {v[0]*1000:.0f}x{v[1]*1000:.0f}mm") for k, v in fr.LUMBER_SIZES_M.items()
]
ROOF_STYLE_ITEMS = [("HIP", "Hip", "4 hip rafters + jacks at each end"),
                     ("GABLE", "Gable", "Ridge runs full length, triangular pediment at each end")]


# ===========================================================================
# Scene properties
# ===========================================================================

class BIMForge_PG_Framing(PropertyGroup):
    stud_size: EnumProperty(name="Stud Size", items=LUMBER_SIZE_ITEMS, default="2x6")
    stud_spacing_mm: FloatProperty(name="Stud Spacing", default=406.4, min=200.0, max=800.0,
                                    subtype="DISTANCE", description="On-center spacing, mm (406.4 = 16\")")
    plate_count: IntProperty(name="Top Plates", default=2, min=1, max=3)
    king_trimmer_size: EnumProperty(name="King/Trimmer Size", items=LUMBER_SIZE_ITEMS, default="2x6")
    header_size: EnumProperty(name="Header Size", items=LUMBER_SIZE_ITEMS, default="2x10")

    joist_size: EnumProperty(name="Joist Size", items=LUMBER_SIZE_ITEMS, default="2x10")
    joist_spacing_mm: FloatProperty(name="Joist Spacing", default=406.4, min=200.0, max=800.0, subtype="DISTANCE")
    joist_rim: BoolProperty(name="Rim/Band Joists", default=True)

    roof_style: EnumProperty(name="Roof Style", items=ROOF_STYLE_ITEMS, default="HIP")
    pitch_rise: FloatProperty(name="Pitch Rise", default=6.0, min=0.5, max=24.0)
    pitch_run: FloatProperty(name="Pitch Run", default=12.0, min=1.0, max=24.0)
    overhang_mm: FloatProperty(name="Eave Overhang", default=457.2, min=0.0, max=1500.0, subtype="DISTANCE")
    rafter_size: EnumProperty(name="Rafter Size", items=LUMBER_SIZE_ITEMS, default="2x8")
    rafter_spacing_mm: FloatProperty(name="Rafter Spacing", default=609.6, min=300.0, max=1200.0, subtype="DISTANCE")
    ridge_size: EnumProperty(name="Ridge Size", items=LUMBER_SIZE_ITEMS, default="2x10")
    ceiling_joist_size: EnumProperty(name="Ceiling Joist Size", items=LUMBER_SIZE_ITEMS, default="2x8")

    takeoff_path: StringProperty(name="Takeoff CSV", subtype="FILE_PATH", default="//lumber_takeoff.csv")
    last_report: StringProperty(name="Last Run", default="")


# ===========================================================================
# ADAPT: the 3 integration points
# ===========================================================================

def _active_ifc_file():
    """ADAPT: matches the "id<->entity lookup" role architecture.md gives
    store.py. If your IfcStore exposes a different accessor (a property,
    a get_file() method, ...) swap this one line."""
    return IfcStore.file


def _body_context(ifc_file):
    """ADAPT: architecture.md doesn't name a specific accessor for "the
    Body sub-context" -- store.py almost certainly already has one
    (project.py sets up Model/Body/Axis contexts per architecture.md
    section 4). Falls back to searching the file directly so this still
    works if wired in standalone."""
    if hasattr(IfcStore, "body_context"):
        return IfcStore.body_context
    for ctx in ifc_file.by_type("IfcGeometricRepresentationSubContext"):
        if ctx.ContextIdentifier == "Body":
            return ctx
    raise RuntimeError("No Body sub-context found -- run Project > New Project first")


def _wall_spec_from_object(obj, props: BIMForge_PG_Framing) -> fr.WallSpec:
    """Read a wall's BIMForge_Parameters pset (the M2 JSON-params
    convention) plus its hosted door/window children, and translate into
    a framing.WallSpec. The exact key names below (start/end/height/
    base_elevation, and how hosted openings are found) match what
    status-m2.md describes walls storing; adjust field names here if your
    actual pset schema differs -- everything downstream of the returned
    WallSpec is real, tested code."""
    ifc_file = _active_ifc_file()
    element = IfcStore.get_element(obj)  # ADAPT: GlobalId-custom-prop lookup, per architecture.md
    params = _read_pset_json(element, "BIMForge_Parameters")
    if params is None:
        raise RuntimeError(f"{obj.name}: no BIMForge_Parameters pset found on the linked IfcWall")

    openings = []
    for rel in getattr(element, "HasOpenings", []) or []:
        opening = rel.RelatedOpeningElement
        for fill_rel in getattr(opening, "HasFillings", []) or []:
            filler = fill_rel.RelatedBuildingElement
            fp = _read_pset_json(filler, "BIMForge_Parameters") or {}
            openings.append(fr.WallOpening(
                kind="DOOR" if filler.is_a("IfcDoor") else "WINDOW",
                distance_along_wall=fp["distance_along_wall"], width=fp["width"], height=fp["height"],
                sill_height=fp.get("sill_height", 0.0), tag=filler.Name or "",
            ))

    return fr.WallSpec(
        start=tuple(params["start"]), end=tuple(params["end"]),
        base_elevation=params["base_elevation"], height=params["height"],
        stud_size=props.stud_size, stud_spacing=props.stud_spacing_mm / 1000.0,
        plate_count=props.plate_count, king_trimmer_size=props.king_trimmer_size,
        header_size=props.header_size, openings=openings, tag=element.Name or "W",
    )


# ===========================================================================
# Operators
# ===========================================================================

class BIMFORGE_OT_frame_walls(Operator):
    bl_idname = "bimforge.frame_walls"
    bl_label = "Frame Selected Walls"
    bl_description = "Generate stud/plate/header framing for the selected wall(s)"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return any(o.type == "MESH" and "GlobalId" in o for o in context.selected_objects)

    def execute(self, context):
        props = context.scene.bimforge_framing
        ifc_file = _active_ifc_file()
        body_ctx = _body_context(ifc_file)
        storey = IfcStore.get_element(context.scene.bimforge_active_storey)  # ADAPT: active-storey accessor

        walls = [o for o in context.selected_objects if o.type == "MESH" and "GlobalId" in o]
        total = 0
        for obj in walls:
            spec = _wall_spec_from_object(obj, props)
            members = fr.generate_wall_framing(spec)
            fr.emit_members_to_ifc(ifc_file, body_ctx, storey, members)
            total += len(members)

        sync.refresh()  # ADAPT: rebuild Blender meshes for newly-created IFC entities
        props.last_report = f"Framed {len(walls)} wall(s): {total} members"
        self.report({"INFO"}, props.last_report)
        return {"FINISHED"}


class BIMFORGE_OT_frame_floor(Operator):
    bl_idname = "bimforge.frame_floor"
    bl_label = "Frame Floor / Ceiling"
    bl_description = "Generate joist framing across the active storey's footprint"
    bl_options = {"REGISTER", "UNDO"}

    run: FloatProperty(name="Run (spacing direction)", default=8.0, min=0.5)
    span: FloatProperty(name="Span (joist length)", default=6.0, min=0.5)
    origin_x: FloatProperty(name="Origin X", default=0.0)
    origin_y: FloatProperty(name="Origin Y", default=0.0)
    rotation_deg: FloatProperty(name="Rotation", default=0.0)
    elevation: FloatProperty(name="Elevation (joist top)", default=0.0)

    def execute(self, context):
        import math
        props = context.scene.bimforge_framing
        ifc_file = _active_ifc_file()
        body_ctx = _body_context(ifc_file)
        storey = IfcStore.get_element(context.scene.bimforge_active_storey)  # ADAPT

        spec = fr.FloorSpec(
            origin=(self.origin_x, self.origin_y), run=self.run, span=self.span,
            rotation=math.radians(self.rotation_deg), elevation=self.elevation,
            joist_size=props.joist_size, spacing=props.joist_spacing_mm / 1000.0, rim=props.joist_rim,
        )
        members = fr.generate_floor_framing(spec)
        fr.emit_members_to_ifc(ifc_file, body_ctx, storey, members)
        sync.refresh()  # ADAPT
        props.last_report = f"Framed floor: {len(members)} members"
        self.report({"INFO"}, props.last_report)
        return {"FINISHED"}


class BIMFORGE_OT_frame_roof(Operator):
    bl_idname = "bimforge.frame_roof"
    bl_label = "Generate Framing (Roof)"
    bl_description = "Generate rafter/ridge (+ hip/jack, or gable pediment) framing for a rectangular roof wing"
    bl_options = {"REGISTER", "UNDO"}

    length: FloatProperty(name="Length", default=9.0, min=1.0)
    width: FloatProperty(name="Width", default=7.0, min=1.0)
    origin_x: FloatProperty(name="Origin X", default=0.0)
    origin_y: FloatProperty(name="Origin Y", default=0.0)
    rotation_deg: FloatProperty(name="Rotation", default=0.0)
    eave_elevation: FloatProperty(name="Eave Elevation", default=2.4)
    include_gable_pediments: BoolProperty(name="Include Gable Pediments", default=True)

    def execute(self, context):
        import math
        props = context.scene.bimforge_framing
        ifc_file = _active_ifc_file()
        body_ctx = _body_context(ifc_file)
        storey = IfcStore.get_element(context.scene.bimforge_active_storey)  # ADAPT

        wing = fr.RoofWing(
            origin=(self.origin_x, self.origin_y), length=self.length, width=self.width,
            eave_elevation=self.eave_elevation, pitch_rise=props.pitch_rise, pitch_run=props.pitch_run,
            overhang=self.overhang_m(props), rotation=math.radians(self.rotation_deg), style=props.roof_style,
            rafter_size=props.rafter_size, rafter_spacing=props.rafter_spacing_mm / 1000.0,
            ridge_size=props.ridge_size, ceiling_joist_size=props.ceiling_joist_size,
        )
        members = fr.frame_wing(wing)
        if props.roof_style == "GABLE" and self.include_gable_pediments:
            members += fr.frame_gable_pediment(wing, end="START")
            members += fr.frame_gable_pediment(wing, end="END")

        fr.emit_members_to_ifc(ifc_file, body_ctx, storey, members)
        sync.refresh()  # ADAPT
        props.last_report = f"Framed {props.roof_style.lower()} roof: {len(members)} members"
        self.report({"INFO"}, props.last_report)
        return {"FINISHED"}

    @staticmethod
    def overhang_m(props):
        return props.overhang_mm / 1000.0


class BIMFORGE_OT_export_lumber_takeoff(Operator):
    bl_idname = "bimforge.export_lumber_takeoff"
    bl_label = "Export Lumber Takeoff"
    bl_description = "Write a CSV lumber takeoff for every IfcMember/IfcBeam in the active IFC file"
    bl_options = {"REGISTER"}

    def execute(self, context):
        props = context.scene.bimforge_framing
        ifc_file = _active_ifc_file()
        members = []
        # Reconstruct FramingMember-equivalents straight from the
        # BIMForge_Parameters pset every emitted element carries (framing.py
        # emit_members_to_ifc stores role/size/start/end there), so the
        # takeoff works even on a file re-opened in a later session.
        for cls in ("IfcMember", "IfcBeam"):
            for el in ifc_file.by_type(cls):
                data = _read_pset_json(el, "BIMForge_Parameters")
                if data is None:
                    continue
                members.append(fr.FramingMember(
                    role=data["role"], start=tuple(data["start"]), end=tuple(data["end"]),
                    size=data["size"], x_hint=(0.0, 0.0, 1.0), label=el.Name or "",
                ))

        path = bpy.path.abspath(props.takeoff_path)
        lines = fr.write_takeoff_csv(path, members)
        total_bf = sum(l.board_feet for l in lines)
        props.last_report = f"Takeoff: {len(members)} members, {total_bf:,.0f} board ft -> {path}"
        self.report({"INFO"}, props.last_report)
        return {"FINISHED"}


# ===========================================================================
# Panel
# ===========================================================================

class BIMFORGE_PT_framing(Panel):
    """New sub-panel under the BIMForge N-panel tab (architecture.md
    section 1: "single BIMForge tab ... sub-panels mirroring Revit's
    ribbon"). Peer to Project/Architecture/Structure/MEP/Documentation/
    Coordination -- framing touches walls+floors+roofs so it gets its own
    section rather than nesting under one of those."""
    bl_label = "Framing"
    bl_idname = "BIMFORGE_PT_framing"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BIMForge"  # ADAPT: confirm this matches ui.py's bl_category for the other sub-panels

    def draw(self, context):
        layout = self.layout
        props = context.scene.bimforge_framing

        box = layout.box()
        box.label(text="Wall Framing", icon="MOD_BUILD")
        box.prop(props, "stud_size")
        box.prop(props, "stud_spacing_mm")
        box.prop(props, "plate_count")
        box.prop(props, "header_size")
        box.operator("bimforge.frame_walls", icon="SNAP_FACE")

        box = layout.box()
        box.label(text="Floor / Ceiling Joists", icon="MESH_GRID")
        box.prop(props, "joist_size")
        box.prop(props, "joist_spacing_mm")
        box.prop(props, "joist_rim")
        box.operator("bimforge.frame_floor", icon="SNAP_FACE")

        box = layout.box()
        box.label(text="Roof Framing", icon="HOME")
        box.prop(props, "roof_style")
        row = box.row(align=True)
        row.prop(props, "pitch_rise", text="Pitch")
        row.label(text="/")
        row.prop(props, "pitch_run", text="")
        box.prop(props, "overhang_mm")
        box.prop(props, "rafter_size")
        box.prop(props, "rafter_spacing_mm")
        box.prop(props, "ridge_size")
        box.prop(props, "ceiling_joist_size")
        box.operator("bimforge.frame_roof", icon="SNAP_FACE")

        box = layout.box()
        box.label(text="Lumber Takeoff", icon="EXPORT")
        box.prop(props, "takeoff_path")
        box.operator("bimforge.export_lumber_takeoff", icon="SPREADSHEET")

        if props.last_report:
            layout.label(text=props.last_report, icon="INFO")


# ===========================================================================
# Registration
# ===========================================================================

classes = (
    BIMForge_PG_Framing,
    BIMFORGE_OT_frame_walls,
    BIMFORGE_OT_frame_floor,
    BIMFORGE_OT_frame_roof,
    BIMFORGE_OT_export_lumber_takeoff,
    BIMFORGE_PT_framing,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.bimforge_framing = PointerProperty(type=BIMForge_PG_Framing)


def unregister():
    del bpy.types.Scene.bimforge_framing
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
