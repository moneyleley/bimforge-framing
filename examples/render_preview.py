"""
examples/render_preview.py — render the demo house's generated
FramingMembers as an actual 3D preview (matplotlib, not a real Blender
render -- this container doesn't have Blender itself, only the pure-Python
ifc layer + ifcopenshell. See claude/status-framing-v0.10.md). Every box
drawn here comes directly from FramingMember data, i.e. this is a picture
of what the code actually produced, not an illustration of intent.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np

from bimforge.ifc import framing as fr
from demo_frame_house import build_members

HERE = os.path.dirname(os.path.abspath(__file__))

ROLE_COLORS = {
    "STUD": "#d9b382", "KING_STUD": "#c98a3a", "TRIMMER": "#c98a3a",
    "CRIPPLE": "#e8cba3", "SILL_CRIPPLE": "#e8cba3",
    "PLATE": "#8a5a2b", "SILL": "#8a5a2b", "RIDGE": "#6b3f1d",
    "RAFTER": "#a65d2e", "HIP_RAFTER": "#7a3b12", "JACK_RAFTER": "#c47a3f",
    "JOIST": "#4a7a8c", "CEILING_JOIST": "#7fb0c2", "RIM": "#2f5866",
    "HEADER": "#b03a2e",
}


def member_box_corners(m: fr.FramingMember):
    """8 world-space corners of the member's actual prismatic volume,
    same axes convention as _add_member_box_geometry in framing.py."""
    thickness, width = fr.LUMBER_SIZES_M[m.size]
    start, end = np.array(m.start), np.array(m.end)
    z = end - start
    length = np.linalg.norm(z)
    if length < 1e-9:
        return None
    z = z / length
    hint = np.array(m.x_hint)
    x = hint - np.dot(hint, z) * z
    if np.linalg.norm(x) < 1e-6:
        fb = np.array([1.0, 0.0, 0.0]) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        x = fb - np.dot(fb, z) * z
    x = x / np.linalg.norm(x)
    y = np.cross(z, x)
    hw, hh = width / 2.0, thickness / 2.0  # local X gets `width`, local Y gets `thickness` -- matches framing.py
    corners = []
    for s in (start, end):
        for sx in (-hw, hw):
            for sy in (-hh, hh):
                corners.append(s + x * sx + y * sy)
    return np.array(corners)


def box_faces(corners):
    # corner order from member_box_corners: [s--,s-+,s+-,s++, e--,e-+,e+-,e++]
    idx = [
        [0, 1, 3, 2],  # start face
        [4, 5, 7, 6],  # end face
        [0, 1, 5, 4],
        [2, 3, 7, 6],
        [0, 2, 6, 4],
        [1, 3, 7, 5],
    ]
    return [[corners[i] for i in face] for face in idx]


def render(members, out_path, title):
    fig = plt.figure(figsize=(14, 10), dpi=140)
    ax = fig.add_subplot(111, projection="3d")

    all_pts = []
    faces, colors = [], []
    for m in members:
        c = member_box_corners(m)
        if c is None:
            continue
        all_pts.append(c)
        color = ROLE_COLORS.get(m.role, "#999999")
        for face in box_faces(c):
            faces.append(face)
            colors.append(color)

    coll = Poly3DCollection(faces, facecolor=colors, edgecolor="#00000022", linewidths=0.15)
    ax.add_collection3d(coll)

    pts = np.vstack(all_pts)
    mins, maxs = pts.min(axis=0), pts.max(axis=0)
    center = (mins + maxs) / 2
    r = (maxs - mins).max() / 2 * 1.05
    ax.set_xlim(center[0] - r, center[0] + r)
    ax.set_ylim(center[1] - r, center[1] + r)
    ax.set_zlim(max(0, center[2] - r), center[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=26, azim=-58)
    ax.set_axis_off()
    ax.set_title(title, fontsize=13, family="monospace")

    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in
               ["#8a5a2b", "#d9b382", "#b03a2e", "#a65d2e", "#7a3b12", "#4a7a8c", "#7fb0c2"]]
    labels = ["Plates/sills", "Studs", "Headers (LINTEL)", "Common rafters", "Hip rafters",
              "Floor joists", "Ceiling joists"]
    ax.legend(handles, labels, loc="upper left", fontsize=8, framealpha=0.9)

    fig.tight_layout()
    fig.savefig(out_path, facecolor="white")
    print(f"wrote {out_path}  ({len(members)} members, {len(faces)} faces)")


if __name__ == "__main__":
    members = build_members()
    render(members, os.path.join(HERE, "framing_preview.png"),
           "BIMForge framing.py -- demo house (hip main + gable wing), generated geometry")
