"""
bimforge/ifc/framing.py — parametric wood stick-framing generator.

PURE PYTHON. Zero bpy imports (unit-testable headless, same rule as every
other module under ifc/). Depends only on ifcopenshell + stdlib.

Generalizes the one-off `frame_house.py` script from the Maple Duplex
dogfood into a real BIMForge module, per the candidate-features note at
the end of status-house-model.md:

    "frame_house.py generalizes -> bimforge/ifc/framing.py module +
     operator; lumber takeoff schedule kind; IfcMember classes; slab
     openings/sleeves at riser penetrations."

This module covers the first three. Slab openings/sleeves at riser
penetrations are not in scope here (separate follow-up).

--------------------------------------------------------------------------
WHAT THIS GENERATES (three independent generators, same conventions)
--------------------------------------------------------------------------
  generate_wall_framing(...)   -> plates, studs, king studs, trimmers,
                                   headers, cripples, sills, sill cripples,
                                   with real rough-opening topology.
  generate_floor_framing(...)  -> joists + rim/band joists, with cantilever
                                   support. Doubles as the ceiling-joist
                                   generator for roofs (same geometry).
  generate_roof_framing(...)   -> ridge, common rafters, and — for HIP
                                   roofs — hip rafters + jack rafters,
                                   for a rectangular wing. Multi-wing
                                   buildings are handled by calling this
                                   once per wing (see LIMITATIONS).
  generate_ceiling_joists(...) -> thin wrapper over generate_floor_framing
                                   for the flat ceiling under a roof wing.
  frame_gable_pediment(...)    -> the triangular stud infill above the
                                   eave line at a GABLE wing's end (varying
                                   height, following the roof slope up to
                                   the ridge). The gable end WALL itself
                                   below eave height is just an ordinary
                                   generate_wall_framing() call — no special
                                   treatment needed there.

Every generator returns a flat list[FramingMember] (pure data, no IFC
touched yet). emit_members_to_ifc(...) is the one place that talks to
ifcopenshell, so the geometry/topology logic is fully testable without a
file open at all.

--------------------------------------------------------------------------
IFC CLASSIFICATION (the "IfcMember classes" backlog item)
--------------------------------------------------------------------------
frame_house.py used IfcBeam for everything. Real classification, verified
against the actual IFC4 schema via ifcopenshell (not just recalled from
memory — see claude/status-framing-v0.10.md "Gotchas"):

    IfcMember, PredefinedType=STUD    studs, king studs, trimmers, cripples
    IfcMember, PredefinedType=PLATE   top/bottom/sole plates, ridge board,
                                       window sill
    IfcMember, PredefinedType=RAFTER  common / hip / jack rafters
    IfcBeam,   PredefinedType=JOIST   floor joists, ceiling joists, rim/band
    IfcBeam,   PredefinedType=LINTEL  headers over door/window openings

LINTEL for headers is a deliberate, useful bit of schema-correct choice:
IfcBeamTypeEnum has a dedicated LINTEL value for exactly this.

--------------------------------------------------------------------------
UNITS
--------------------------------------------------------------------------
Metres throughout (matches the METRE-unit fix from status-m1.md — do NOT
feed this millimetres). Lumber sizes/spacings are still given the
familiar imperial-derived labels ("2x6", "406 o.c.") because that's what
a framer reads off a takeoff; LUMBER_SIZES_M below is the metric-actual
translation table, using standard dressed-lumber dimensions.

--------------------------------------------------------------------------
LIMITATIONS (mirrors the project's own "known limits" convention)
--------------------------------------------------------------------------
- No birdsmouth/tail cuts — every rafter is a single straight prismatic
  member from bearing point to tail point. Visually/dimensionally correct
  for a takeoff; not a fabrication-ready cut.
- Multi-wing roofs: each wing is framed independently. Where two wings'
  roof planes should form a valley, this instead produces overlapping
  members (same category of simplification as "wall corner joins not
  mitred" from M2/dogfood-clinic).
- Hip/jack rafter tails are cut at the wall face, not carried through the
  overhang — the diagonal corner fascia mitre (sub-fascia/fly rafters) is
  not modelled. Common-rafter overhangs on straight eaves are unaffected.
- Wall corner studs are not consolidated (each wall frames independently,
  same simplification as the wall module itself already carries).
- No ladder/barge framing at gable rakes.
"""

import json
import math
from dataclasses import dataclass, field
from typing import Iterable, List, Literal, Optional, Sequence, Tuple

import ifcopenshell
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial

Vec3 = Tuple[float, float, float]
Vec2 = Tuple[float, float]

# ===========================================================================
# 1. CONSTANTS — dimensional lumber, spacing, stock lengths
# ===========================================================================

# Actual dressed size (thickness, width) in METRES, keyed by nominal label.
# These are standard SPF dimensional-lumber actual sizes (metric-equivalent
# of the familiar 1.5" thickness / dressed widths) — e.g. "2x8" = 38x184mm,
# matching the header size already used in status-house-model.md.
LUMBER_SIZES_M = {
    "2x3": (0.038, 0.064),
    "2x4": (0.038, 0.089),
    "2x6": (0.038, 0.140),
    "2x8": (0.038, 0.184),
    "2x10": (0.038, 0.235),
    "2x12": (0.038, 0.286),
}

# Standard stock lengths available to buy, metres (8ft-20ft).
STOCK_LENGTHS_M = [2.438, 3.048, 3.658, 4.267, 4.877, 5.486, 6.096]

# Common spacings, metres (16", 12", 24" o.c.)
SPACING_16_OC = 0.4064
SPACING_12_OC = 0.3048
SPACING_24_OC = 0.6096

MIN_JACK_RAFTER_LENGTH = 0.15  # jacks shorter than this are omitted
MIN_CRIPPLE_LENGTH = 0.05  # cripples shorter than this are omitted


def nominal_inches(size: str) -> Tuple[float, float]:
    """'2x8' -> (2.0, 8.0), for board-foot style takeoff math."""
    t, w = size.lower().split("x")
    return float(t), float(w)


# ===========================================================================
# 2. DATA MODEL — pure-python description of what to frame
# ===========================================================================


@dataclass
class WallOpening:
    kind: Literal["DOOR", "WINDOW"]
    distance_along_wall: float  # rough-opening start, metres from wall start
    width: float  # rough-opening width
    height: float  # rough-opening height
    sill_height: float = 0.0  # above wall base; ignored (treated as 0) for DOOR
    header_size: Optional[str] = None  # overrides WallSpec.header_size
    tag: str = ""


@dataclass
class WallSpec:
    start: Vec2
    end: Vec2
    base_elevation: float
    height: float  # total wall height, base to top of top plate(s)
    stud_size: str = "2x6"
    stud_spacing: float = SPACING_16_OC
    plate_size: Optional[str] = None  # defaults to stud_size
    plate_count: int = 2  # 2 = double top plate + single bottom plate
    king_trimmer_size: Optional[str] = None  # defaults to stud_size
    header_size: str = "2x10"
    sill_size: Optional[str] = None  # defaults to stud_size
    openings: List[WallOpening] = field(default_factory=list)
    tag: str = "W"

    def __post_init__(self):
        self.plate_size = self.plate_size or self.stud_size
        self.king_trimmer_size = self.king_trimmer_size or self.stud_size
        self.sill_size = self.sill_size or self.stud_size
        self.openings = sorted(self.openings, key=lambda o: o.distance_along_wall)


@dataclass
class FloorSpec:
    """A rectangular field of parallel joists. Also used for ceiling joists."""

    origin: Vec2  # corner the local frame is measured from
    run: float  # extent along which joists are spaced (local X)
    span: float  # length of each joist, including any cantilever (local Y)
    rotation: float = 0.0  # radians, local X axis relative to world +X
    elevation: float = 0.0  # TOP of joists (sheathing bears here)
    joist_size: str = "2x10"
    spacing: float = SPACING_16_OC
    rim: bool = True
    cantilever_length: float = 0.0  # informational only, see FloorSpec docs
    tag: str = "J"


@dataclass
class RoofWing:
    origin: Vec2
    length: float  # NOTE: normalized internally to the longer plan axis
    width: float
    eave_elevation: float
    pitch_rise: float = 6.0  # "rise" in a rise/run pitch, e.g. 6/12
    pitch_run: float = 12.0
    overhang: float = 0.4572  # 18"
    rotation: float = 0.0  # radians
    style: Literal["HIP", "GABLE"] = "HIP"
    rafter_size: str = "2x8"
    rafter_spacing: float = SPACING_24_OC
    ridge_size: str = "2x10"
    hip_size: Optional[str] = None  # defaults to rafter_size
    ceiling_joist_size: str = "2x8"
    ceiling_joist_spacing: float = SPACING_16_OC
    tag: str = "R"

    @property
    def pitch_ratio(self) -> float:
        return self.pitch_rise / self.pitch_run


@dataclass
class FramingMember:
    role: str  # STUD | PLATE | HEADER | KING_STUD | TRIMMER | CRIPPLE |
    # SILL | SILL_CRIPPLE | JOIST | RIM | RAFTER | HIP_RAFTER |
    # JACK_RAFTER | RIDGE | CEILING_JOIST
    start: Vec3
    end: Vec3
    size: str
    x_hint: Vec3  # world direction used to orient the cross-section
    label: str = ""

    @property
    def length(self) -> float:
        return _dist(self.start, self.end)

    @property
    def ifc_class(self) -> str:
        return _ROLE_TO_IFC_CLASS[self.role]

    @property
    def predefined_type(self) -> str:
        return _ROLE_TO_PREDEFINED_TYPE[self.role]


_ROLE_TO_IFC_CLASS = {
    "STUD": "IfcMember",
    "KING_STUD": "IfcMember",
    "TRIMMER": "IfcMember",
    "CRIPPLE": "IfcMember",
    "SILL_CRIPPLE": "IfcMember",
    "PLATE": "IfcMember",
    "SILL": "IfcMember",
    "RIDGE": "IfcMember",
    "RAFTER": "IfcMember",
    "HIP_RAFTER": "IfcMember",
    "JACK_RAFTER": "IfcMember",
    "JOIST": "IfcBeam",
    "CEILING_JOIST": "IfcBeam",
    "RIM": "IfcBeam",
    "HEADER": "IfcBeam",
}
_ROLE_TO_PREDEFINED_TYPE = {
    "STUD": "STUD",
    "KING_STUD": "STUD",
    "TRIMMER": "STUD",
    "CRIPPLE": "STUD",
    "SILL_CRIPPLE": "STUD",
    "PLATE": "PLATE",
    "SILL": "PLATE",
    "RIDGE": "PLATE",
    "RAFTER": "RAFTER",
    "HIP_RAFTER": "RAFTER",
    "JACK_RAFTER": "RAFTER",
    "JOIST": "JOIST",
    "CEILING_JOIST": "JOIST",
    "RIM": "JOIST",
    "HEADER": "LINTEL",
}

# ===========================================================================
# 3. VECTOR HELPERS (plain tuples, no numpy dependency at runtime)
# ===========================================================================


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _normalize(a: Vec3) -> Vec3:
    n = _norm(a)
    if n < 1e-9:
        raise ValueError(f"cannot normalize zero-length vector {a}")
    return _scale(a, 1.0 / n)


def _dist(a: Vec3, b: Vec3) -> float:
    return _norm(_sub(a, b))


def _to3(p: Vec2, z: float) -> Vec3:
    return (p[0], p[1], z)


def _lerp2(a: Vec2, b: Vec2, t: float) -> Vec2:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _rotate2(p: Vec2, angle: float) -> Vec2:
    c, s = math.cos(angle), math.sin(angle)
    return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def _local_to_world(origin: Vec2, rotation: float, local_x: float, local_y: float) -> Vec2:
    rx, ry = _rotate2((local_x, local_y), rotation)
    return (origin[0] + rx, origin[1] + ry)


# ===========================================================================
# 4. WALL FRAMING
# ===========================================================================


def generate_wall_framing(wall: WallSpec) -> List[FramingMember]:
    """
    Standard North American platform-frame wall: continuous sole + top
    plate(s), regular studs at wall.stud_spacing, and full rough-opening
    topology (king stud + trimmer + header + cripples, sill + sill
    cripples for windows) at every opening.
    """
    start3 = _to3(wall.start, wall.base_elevation)
    end3 = _to3(wall.end, wall.base_elevation)
    wall_dir = _normalize(_sub(end3, start3))
    wall_len = _dist(start3, end3)
    up: Vec3 = (0.0, 0.0, 1.0)
    # horizontal, perpendicular to the wall run -- used only to orient
    # cross-sections consistently; which physical side is "in"/"out"
    # doesn't matter for a symmetric rectangular profile.
    wall_normal = (-wall_dir[1], wall_dir[0], 0.0)
    if _norm(wall_normal) < 1e-6:
        wall_normal = (0.0, 1.0, 0.0)  # wall_dir was vertical-ish; degenerate guard

    stud_t, stud_w = LUMBER_SIZES_M[wall.stud_size]
    plate_t, plate_w = LUMBER_SIZES_M[wall.plate_size]
    kt_t, kt_w = LUMBER_SIZES_M[wall.king_trimmer_size]

    plate_stack = wall.plate_count * plate_t
    # NOTE: every z passed to at()/add() below is an ABSOLUTE elevation
    # (base_elevation + local offset), matching how header_bottom/sill_z/
    # trimmer bounds are computed further down -- do not pass a bare local
    # offset here, it will silently land at the wrong height for any wall
    # with base_elevation != 0 (caught by test_wall_rotated_and_offset).
    stud_bottom = wall.base_elevation + plate_t
    stud_top = wall.base_elevation + wall.height - plate_stack
    members: List[FramingMember] = []
    counters = {"STUD": 0, "KING_STUD": 0, "TRIMMER": 0, "CRIPPLE": 0, "SILL_CRIPPLE": 0}

    def at(s: float, z_abs: float) -> Vec3:
        return _add(start3, _add(_scale(wall_dir, s), (0.0, 0.0, z_abs - wall.base_elevation)))

    def add(role, s0, z0, s1, z1, size, tag):
        counters[role] = counters.get(role, 0) + 1
        members.append(
            FramingMember(role, at(s0, z0), at(s1, z1), size, wall_normal, f"{wall.tag}-{tag}{counters[role]:03d}")
        )

    # --- plates: continuous full length (bottom plate treated as continuous
    #     across door openings -- see module LIMITATIONS) ---
    for i in range(wall.plate_count):
        z_center = wall.base_elevation + wall.height - plate_t * i - plate_t / 2
        add("PLATE", 0.0, z_center, wall_len, z_center, wall.plate_size, f"TP{i+1}-")
    add("PLATE", 0.0, wall.base_elevation + plate_t / 2, wall_len, wall.base_elevation + plate_t / 2,
        wall.plate_size, "BP-")

    # --- opening exclusion zones (regular studs skip these) ---
    exclusion = []
    for op in wall.openings:
        op_end = op.distance_along_wall + op.width
        exclusion.append((op.distance_along_wall - 2 * kt_t, op_end + 2 * kt_t))

    def in_exclusion(s: float) -> bool:
        return any(lo <= s <= hi for lo, hi in exclusion)

    # --- regular studs: at both ends, then at spacing in between ---
    positions = {stud_t / 2, wall_len - stud_t / 2}
    n = int(wall_len // wall.stud_spacing)
    for i in range(1, n + 1):
        s = i * wall.stud_spacing
        if s < wall_len - stud_t:
            positions.add(s)
    for s in sorted(positions):
        if not in_exclusion(s):
            add("STUD", s, stud_bottom, s, stud_top, wall.stud_size, "S")

    # --- openings: king studs, trimmers, header, cripples, sill ---
    for op in wall.openings:
        op_end = op.distance_along_wall + op.width
        sill_h = 0.0 if op.kind == "DOOR" else op.sill_height
        header_bottom = wall.base_elevation + sill_h + op.height
        header_size = op.header_size or wall.header_size
        _, header_depth = LUMBER_SIZES_M[header_size]

        king_l = op.distance_along_wall - 1.5 * kt_t
        king_r = op_end + 1.5 * kt_t
        trim_l = op.distance_along_wall - 0.5 * kt_t
        trim_r = op_end + 0.5 * kt_t

        add("KING_STUD", king_l, stud_bottom, king_l, stud_top, wall.king_trimmer_size, "K")
        add("KING_STUD", king_r, stud_bottom, king_r, stud_top, wall.king_trimmer_size, "K")
        add("TRIMMER", trim_l, wall.base_elevation, trim_l, header_bottom, wall.king_trimmer_size, "T")
        add("TRIMMER", trim_r, wall.base_elevation, trim_r, header_bottom, wall.king_trimmer_size, "T")

        header_z = header_bottom + header_depth / 2
        counters["HEADER"] = counters.get("HEADER", 0) + 1
        members.append(
            FramingMember(
                "HEADER", at(op.distance_along_wall - kt_t, header_z), at(op_end + kt_t, header_z),
                header_size, up, f"{wall.tag}-H{counters['HEADER']:03d} ({op.tag or op.kind})",
            )
        )

        # cripples above header, up to underside of top plate stack
        cripple_top = stud_top
        if cripple_top - (header_bottom + header_depth) > MIN_CRIPPLE_LENGTH:
            cs = op.distance_along_wall
            while cs <= op_end + 1e-6:
                add("CRIPPLE", cs, header_bottom + header_depth, cs, cripple_top, wall.stud_size, "C")
                cs += wall.stud_spacing

        if op.kind == "WINDOW":
            sill_t, sill_w = LUMBER_SIZES_M[wall.sill_size]
            sill_bottom = wall.base_elevation + sill_h - sill_t
            sill_z = wall.base_elevation + sill_h - sill_t / 2
            counters["SILL"] = counters.get("SILL", 0) + 1
            members.append(
                FramingMember(
                    "SILL", at(op.distance_along_wall - kt_t, sill_z), at(op_end + kt_t, sill_z),
                    wall.sill_size, up, f"{wall.tag}-SL{counters['SILL']:03d} ({op.tag or 'window'})",
                )
            )
            if sill_bottom - wall.base_elevation > MIN_CRIPPLE_LENGTH:
                cs = op.distance_along_wall
                while cs <= op_end + 1e-6:
                    add("SILL_CRIPPLE", cs, wall.base_elevation, cs, sill_bottom, wall.stud_size, "SC")
                    cs += wall.stud_spacing

    return members


def frame_gable_pediment(
    wing: "RoofWing", end: Literal["START", "END"], spacing: Optional[float] = None
) -> List[FramingMember]:
    """
    The triangular stud infill above the eave line at a GABLE wing's end
    wall, following the roof slope up to the ridge. The gable end wall
    itself, below eave height, needs no special treatment -- just frame
    it with an ordinary generate_wall_framing() call.
    """
    if wing.style != "GABLE":
        raise ValueError("frame_gable_pediment is only meaningful for GABLE wings")
    length, width, rotation, origin = _normalized_wing_axes(wing)
    x = 0.0 if end == "START" else length
    half_w = width / 2.0
    ridge_elevation = wing.eave_elevation + wing.pitch_ratio * half_w
    sp = spacing or wing.rafter_spacing
    # cross-section orientation: these studs sit in the plane of the gable
    # end wall (the wing's local X=x-const plane), so hint with the wing's
    # local-X world direction -- same role wall_normal plays in
    # generate_wall_framing for a regular wall's studs.
    p1 = _local_to_world(origin, rotation, 1.0, 0.0)
    p0 = _local_to_world(origin, rotation, 0.0, 0.0)
    x_hint: Vec3 = (p1[0] - p0[0], p1[1] - p0[1], 0.0)

    members: List[FramingMember] = []
    counters = 0
    y = sp
    while y < width:
        top_z = wing.eave_elevation + wing.pitch_ratio * (half_w - abs(y - half_w))
        if top_z - wing.eave_elevation > MIN_CRIPPLE_LENGTH:
            p0 = _to3(_local_to_world(origin, rotation, x, y), wing.eave_elevation)
            p1 = _to3(_local_to_world(origin, rotation, x, y), top_z)
            counters += 1
            members.append(FramingMember("STUD", p0, p1, wing.rafter_size, x_hint,
                                          f"{wing.tag}-PED{end[0]}{counters:03d}"))
        y += sp
    return members


# ===========================================================================
# 5. FLOOR / CEILING JOIST FRAMING
# ===========================================================================


def generate_floor_framing(floor: FloorSpec) -> List[FramingMember]:
    """Parallel joists across `floor.run`, each `floor.span` long, plus
    optional rim/band joists closing the two ends. Reused as-is for roof
    ceiling joists (a ceiling is just a floor with nothing living on it)."""
    joist_t, joist_d = LUMBER_SIZES_M[floor.joist_size]
    members: List[FramingMember] = []
    counters = {"JOIST": 0, "RIM": 0}

    def world(lx: float, ly: float) -> Vec2:
        return _local_to_world(floor.origin, floor.rotation, lx, ly)

    up: Vec3 = (0.0, 0.0, 1.0)

    positions = sorted({joist_t / 2, floor.run - joist_t / 2} | {
        i * floor.spacing for i in range(1, int(floor.run // floor.spacing) + 1)
        if i * floor.spacing < floor.run - joist_t
    })
    for lx in positions:
        p0 = _to3(world(lx, 0.0), floor.elevation - joist_d / 2)
        p1 = _to3(world(lx, floor.span), floor.elevation - joist_d / 2)
        counters["JOIST"] += 1
        members.append(FramingMember("JOIST", p0, p1, floor.joist_size, up, f"{floor.tag}-J{counters['JOIST']:03d}"))

    if floor.rim:
        for ly in (0.0, floor.span):
            p0 = _to3(world(0.0, ly), floor.elevation - joist_d / 2)
            p1 = _to3(world(floor.run, ly), floor.elevation - joist_d / 2)
            counters["RIM"] += 1
            members.append(FramingMember("RIM", p0, p1, floor.joist_size, up, f"{floor.tag}-R{counters['RIM']:03d}"))

    return members


# ===========================================================================
# 6. ROOF FRAMING (gable + hip, rectangular wing)
# ===========================================================================


def _normalized_wing_axes(wing: RoofWing) -> Tuple[float, float, float, Vec2]:
    """Return (length, width, rotation, origin) with length always the
    LONGER plan dimension -- the ridge always runs along the returned
    'length' axis. Callers that need width>length (a wing rotated 90 deg
    from how they specified it) get an adjusted rotation instead, so the
    hip-roof math below never has to special-case which axis is longer."""
    if wing.length >= wing.width:
        return wing.length, wing.width, wing.rotation, wing.origin
    return wing.width, wing.length, wing.rotation + math.pi / 2, wing.origin


def generate_roof_framing(wing: RoofWing) -> List[FramingMember]:
    length, width, rotation, origin = _normalized_wing_axes(wing)
    half_w = width / 2.0
    pitch_ratio = wing.pitch_ratio
    ridge_elevation = wing.eave_elevation + pitch_ratio * half_w
    hip_size = wing.hip_size or wing.rafter_size
    up: Vec3 = (0.0, 0.0, 1.0)

    def W(lx: float, ly: float, z: float) -> Vec3:
        return _to3(_local_to_world(origin, rotation, lx, ly), z)

    members: List[FramingMember] = []
    counters = {"RIDGE": 0, "RAFTER": 0, "HIP_RAFTER": 0, "JACK_RAFTER": 0}

    is_hip = wing.style == "HIP"
    ridge_x0 = half_w if is_hip else 0.0
    ridge_x1 = (length - half_w) if is_hip else length
    ridge_len = ridge_x1 - ridge_x0
    has_ridge_run = ridge_len > 1e-6

    # ridge board
    if has_ridge_run:
        counters["RIDGE"] += 1
        members.append(FramingMember(
            "RIDGE", W(ridge_x0, half_w, ridge_elevation), W(ridge_x1, half_w, ridge_elevation),
            wing.ridge_size, up, f"{wing.tag}-RIDGE",
        ))

    # common rafters across the field zone (both eaves), spaced along x.
    # A wing with length==width exactly (has_ridge_run False) is a true
    # 4-hip pyramid: no field zone exists, so no common rafters either --
    # the whole roof is just the 4 hips generated below.
    if has_ridge_run:
        for x in _range_inclusive(ridge_x0, ridge_x1, wing.rafter_spacing):
            ridge_pt = W(x, half_w, ridge_elevation)
            for side, y_eave in ((0, 0.0), (1, width)):
                tail_y = -wing.overhang if side == 0 else width + wing.overhang
                tail_z = wing.eave_elevation - pitch_ratio * wing.overhang
                tail_pt = W(x, tail_y, tail_z)
                counters["RAFTER"] += 1
                members.append(FramingMember("RAFTER", ridge_pt, tail_pt, wing.rafter_size, up,
                                              f"{wing.tag}-CR{counters['RAFTER']:03d}"))

    if is_hip:
        # hip rafters: one from each ridge end to each of that end's two corners
        for x_end, ridge_x, dx_sign in ((0.0, ridge_x0, -1.0), (length, ridge_x1, 1.0)):
            ridge_end_pt = W(ridge_x, half_w, ridge_elevation)
            for corner_y, dy_sign in ((0.0, -1.0), (width, 1.0)):
                tail_x = x_end + dx_sign * wing.overhang
                tail_y = corner_y + dy_sign * wing.overhang
                tail_z = wing.eave_elevation - pitch_ratio * wing.overhang
                tail_pt = W(tail_x, tail_y, tail_z)
                counters["HIP_RAFTER"] += 1
                members.append(FramingMember("HIP_RAFTER", ridge_end_pt, tail_pt, hip_size, up,
                                              f"{wing.tag}-HIP{counters['HIP_RAFTER']:03d}"))

        # jack rafters: in each hipped end triangle, parallel to common
        # rafters. Meaningless for a true pyramid (no field zone to speak
        # of -- see the has_ridge_run note above), so skip there too.
        for x_end, dx_sign in ((0.0, 1.0), (length, -1.0)) if has_ridge_run else ():
            d = wing.rafter_spacing
            while d < half_w:
                x_station = x_end + dx_sign * d
                for corner_y, toward in ((0.0, 1.0), (width, -1.0)):
                    hip_y = corner_y + toward * d  # true-hip (45 deg) relation, see module docstring
                    hip_z = wing.eave_elevation + pitch_ratio * d
                    top_pt = W(x_station, hip_y, hip_z)
                    bottom_pt = W(x_station, corner_y, wing.eave_elevation)  # no overhang on jacks, see LIMITATIONS
                    if _dist(top_pt, bottom_pt) >= MIN_JACK_RAFTER_LENGTH:
                        counters["JACK_RAFTER"] += 1
                        members.append(FramingMember("JACK_RAFTER", bottom_pt, top_pt, wing.rafter_size, up,
                                                      f"{wing.tag}-JK{counters['JACK_RAFTER']:03d}"))
                d += wing.rafter_spacing

    return members


def generate_ceiling_joists(wing: RoofWing) -> List[FramingMember]:
    """Flat ceiling joists tying the two eave walls together, under the
    full roof (both the field zone and, for hip roofs, the hipped ends)."""
    length, width, rotation, origin = _normalized_wing_axes(wing)
    floor = FloorSpec(
        origin=origin, run=length, span=width, rotation=rotation, elevation=wing.eave_elevation,
        joist_size=wing.ceiling_joist_size, spacing=wing.ceiling_joist_spacing, rim=True,
        tag=f"{wing.tag}-CJ",
    )
    members = generate_floor_framing(floor)
    return [
        FramingMember("CEILING_JOIST" if m.role == "JOIST" else m.role, m.start, m.end, m.size, m.x_hint, m.label)
        for m in members
    ]


def _range_inclusive(x0: float, x1: float, step: float) -> List[float]:
    if x1 - x0 < 1e-9:
        return [x0]
    n = int(round((x1 - x0) / step))
    n = max(n, 1)
    actual_step = (x1 - x0) / n
    return [x0 + i * actual_step for i in range(n + 1)]


def frame_wing(wing: RoofWing) -> List[FramingMember]:
    """Convenience: rafters + ridge + ceiling joists for one wing."""
    return generate_roof_framing(wing) + generate_ceiling_joists(wing)


def frame_building(walls: Sequence[WallSpec], floors: Sequence[FloorSpec], wings: Sequence[RoofWing]) -> List[FramingMember]:
    """Convenience: frame every wall, floor, and roof wing and concatenate.
    Multi-wing valleys are NOT mitred -- see module LIMITATIONS."""
    out: List[FramingMember] = []
    for w in walls:
        out += generate_wall_framing(w)
    for fl in floors:
        out += generate_floor_framing(fl)
    for wing in wings:
        out += frame_wing(wing)
    return out


# ===========================================================================
# 7. IFC EMISSION
# ===========================================================================


def _pyfloats(seq: Sequence[float]) -> Tuple[float, ...]:
    return tuple(float(v) for v in seq)


def _add_member_box_geometry(f: ifcopenshell.file, body_context, element, member: FramingMember) -> None:
    """Give `element` a straight prismatic body rep + placement matching
    `member` (start->end centerline, LUMBER_SIZES_M[member.size] cross
    section, oriented per member.x_hint). Verified against
    ifcopenshell.geom world-space tessellation — see
    test_member_geom.py / claude/status-framing-v0.10.md.

    Every call site's x_hint points along the member's WIDE face normal
    (wall_normal for in-wall studs/plates -- the dimension that sets the
    wall's actual built thickness; `up` for anything framed "on edge" --
    joists/rafters/headers/sills, where the deep face should be roughly
    vertical). So x_hint resolves to local X, and local X gets `width`;
    local Y (the perpendicular thin/spacing direction) gets `thickness`.
    Verified empirically in tests/test_framing.py
    test_emit_geometry_tessellates_to_expected_bbox -- got this backwards
    on the first pass (see claude/status-framing-v0.10.md "Gotchas").
    """
    thickness, width = LUMBER_SIZES_M[member.size]
    start, end = member.start, member.end
    z = _sub(end, start)
    length = _norm(z)
    if length < 1e-6:
        raise ValueError(f"degenerate member {member.label}: start==end")
    z = _scale(z, 1.0 / length)

    hint = member.x_hint
    x = _sub(hint, _scale(z, _dot(hint, z)))
    if _norm(x) < 1e-6:
        fallback = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
        x = _sub(fallback, _scale(z, _dot(fallback, z)))
    x = _normalize(x)

    profile = f.createIfcRectangleProfileDef(
        "AREA", None,
        f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0.0, 0.0))),
        width, thickness,
    )
    solid = f.createIfcExtrudedAreaSolid(
        profile,
        f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0))),
        f.createIfcDirection((0.0, 0.0, 1.0)),
        length,
    )
    shape_rep = f.createIfcShapeRepresentation(body_context, "Body", "SweptSolid", [solid])
    element.Representation = f.createIfcProductDefinitionShape(None, None, [shape_rep])
    element.ObjectPlacement = f.createIfcLocalPlacement(
        None,
        f.createIfcAxis2Placement3D(
            f.createIfcCartesianPoint(_pyfloats(start)),
            f.createIfcDirection(_pyfloats(z)),
            f.createIfcDirection(_pyfloats(x)),
        ),
    )


def emit_members_to_ifc(
    f: ifcopenshell.file, body_context, storey, members: Iterable[FramingMember]
) -> List:
    """Create one IfcMember/IfcBeam per FramingMember, contained in
    `storey`, tagged with the same BIMForge_Parameters JSON pset
    convention every other bimforge element uses (status-m2.md)."""
    created = []
    for m in members:
        el = ifcopenshell.api.root.create_entity(
            f, ifc_class=m.ifc_class, predefined_type=m.predefined_type, name=m.label
        )
        _add_member_box_geometry(f, body_context, el, m)
        ifcopenshell.api.spatial.assign_container(f, relating_structure=storey, products=[el])
        pset = ifcopenshell.api.pset.add_pset(f, product=el, name="BIMForge_Parameters")
        data = json.dumps({
            "role": m.role, "size": m.size, "length_m": round(m.length, 4),
            "start": [round(c, 4) for c in m.start], "end": [round(c, 4) for c in m.end],
        })
        ifcopenshell.api.pset.edit_pset(f, pset=pset, properties={"Data": data})
        created.append(el)
    return created


# ===========================================================================
# 8. LUMBER TAKEOFF
# ===========================================================================


@dataclass
class TakeoffLine:
    size: str
    stock_length_m: float
    quantity: int
    total_length_m: float
    board_feet: float


def compute_takeoff(members: Sequence[FramingMember]) -> List[TakeoffLine]:
    """Group members by (size, stock length each one rounds up to). Board
    feet uses NOMINAL size (e.g. a '2x8' counts as 2x8 for board-foot
    purposes even though its actual dressed size is 38x184mm) -- standard
    lumber-trade convention."""
    buckets = {}
    for m in members:
        stock = next((s for s in STOCK_LENGTHS_M if s >= m.length - 1e-6), None)
        if stock is None:
            stock = math.ceil(m.length / STOCK_LENGTHS_M[-1]) * STOCK_LENGTHS_M[-1]
        key = (m.size, stock)
        buckets[key] = buckets.get(key, 0) + 1

    lines = []
    for (size, stock), qty in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        t_in, w_in = nominal_inches(size)
        length_ft = stock / 0.3048
        bf_each = (t_in * w_in * length_ft) / 12.0
        lines.append(TakeoffLine(size, stock, qty, round(stock * qty, 3), round(bf_each * qty, 2)))
    return lines


def write_takeoff_csv(path: str, members: Sequence[FramingMember]) -> List[TakeoffLine]:
    lines = compute_takeoff(members)
    with open(path, "w") as fh:
        fh.write("size,stock_length_m,stock_length_ft,quantity,total_length_m,board_feet\n")
        for l in lines:
            fh.write(f"{l.size},{l.stock_length_m:.3f},{l.stock_length_m/0.3048:.1f},{l.quantity},"
                      f"{l.total_length_m:.2f},{l.board_feet:.1f}\n")
        total_bf = sum(l.board_feet for l in lines)
        total_pieces = sum(l.quantity for l in lines)
        fh.write(f"TOTAL,,,{total_pieces},,{total_bf:.1f}\n")
    return lines
