import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from bimforge.ifc import framing as fr
from demo_frame_house import build_members
from render_preview import member_box_corners, box_faces
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

HERE = os.path.dirname(os.path.abspath(__file__))
members = build_members()
roof_members = [m for m in members if m.role in {"RIDGE", "RAFTER", "HIP_RAFTER", "JACK_RAFTER"}
                or (m.role == "STUD" and "PED" in m.label)]

fig = plt.figure(figsize=(14, 10), dpi=140)
ax = fig.add_subplot(111, projection="3d")
role_color_roof = {"RIDGE": "#5a3210", "RAFTER": "#c99356", "HIP_RAFTER": "#7a3b12",
                    "JACK_RAFTER": "#e0ad6b", "STUD": "#3d6b7a"}
faces, colors, all_pts = [], [], []
for m in roof_members:
    c = member_box_corners(m)
    if c is None:
        continue
    all_pts.append(c)
    color = role_color_roof.get(m.role, "#999999")
    for face in box_faces(c):
        faces.append(face)
        colors.append(color)

coll = Poly3DCollection(faces, facecolor=colors, edgecolor="#00000033", linewidths=0.2)
ax.add_collection3d(coll)
pts = np.vstack(all_pts)
mins, maxs = pts.min(axis=0), pts.max(axis=0)
center = (mins + maxs) / 2
r = (maxs - mins).max() / 2 * 1.05
ax.set_xlim(center[0]-r, center[0]+r); ax.set_ylim(center[1]-r, center[1]+r); ax.set_zlim(max(0,center[2]-r), center[2]+r)
ax.set_box_aspect((1, 1, 1))
ax.view_init(elev=30, azim=-40)
ax.set_axis_off()
ax.set_title("Roof structure only -- hip main volume + gable wing", fontsize=12, family="monospace")
handles = [plt.Rectangle((0,0),1,1,color=c) for c in ["#5a3210","#c99356","#7a3b12","#e0ad6b","#3d6b7a"]]
ax.legend(handles, ["Ridge board","Common rafters","Hip rafters","Jack rafters","Gable pediment studs"],
          loc="upper left", fontsize=9, framealpha=0.9)
fig.tight_layout()
out = os.path.join(HERE, "roof_framing_preview.png")
fig.savefig(out, facecolor="white")
print("wrote", out, len(roof_members), "members")
