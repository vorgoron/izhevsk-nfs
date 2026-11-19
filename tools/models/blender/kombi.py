"""Build the editable Kombi cabin against the donor's section (kombi.mjs --base).
Run in a fresh background Blender. Export the selected rear mesh to rear.gltf
after manual edits, then run node tools/models/kombi.mjs to pack both LODs.
"""
import json
from pathlib import Path

import bpy
from mathutils import Vector

directory = Path(__file__).resolve().parents[3] / '3d-models/kombi'
bpy.ops.wm.read_factory_settings(use_empty=True)
sections = json.loads((directory / 'section.json').read_text())
section = sections['side']
# Keep seam corners, glass boundaries and the transverse crown of the donor roof.
profile = [(section[i]['x'], section[i]['y']) for i in range(len(section))
           if i % 5 == 0 or i in (3, 4, 5, 71, 72, 73) or i == len(section) - 1]
# Join the upper door frame to the actual cut edge of the roof.
profile = [(x,h) for x,h in profile if h < 1.338]
profile.append((.61407, 1.3388))
profile.insert(0, (profile[0][0] - .006, .92))
materials = {}

def material(name, color):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1)
    materials[name] = mat
    return name

paint = material('paint:#ffffff', (.16, .43, .71))
glass = material('detail:#26333f', (.055, .085, .11))
seal = material('detail:#171a1b', (.015, .018, .019))
trim = material('detail:#b8bdc0', (.64, .67, .69))
vertices, faces, roles = [], [], []

def face(points, role, outward):
    pts = [Vector(p) for p in points]
    normal = (pts[1] - pts[0]).cross(pts[2] - pts[0])
    if normal.dot(Vector(outward)) < 0:
        pts.reverse()
    start = len(vertices)
    vertices.extend(pts)
    faces.append(tuple(range(start, start + len(pts))))
    roles.append(role)

# Distances from the centre towards the tail, at sill and roof respectively.
# Door frame leans forward at its foot; the quarter light tapers towards the hatch.
stations = [(.36, .36), (.91, .80), (.922, .812), (.967, .857),
            (.979, .869), (1.59, 1.065), (1.604, 1.079), (1.75, 1.16)]
bands = [glass, trim, paint, trim, glass, seal, paint]

def clamp(v):
    return max(0, min(1, v))

def side(x, h, station, sign):
    bottom, top = stations[station]
    t = clamp((h - .955) / (.442))
    dist = bottom + (top - bottom) * t
    rear = clamp((dist - .36) / 1.39)
    return (sign * x * (1 - .036 * rear), dist, h - .031 * rear * t)

# Sweep every segment cut from the donor, including the underside of its
# folded rain gutters. Use the original coordinates on each side of the car.
for segment in sections['roof']:
    a, b = sorted((segment['a'], segment['b']), key=lambda pt: pt[0])
    for j in range(len(bands)):
        points = [side(*a, j, 1), side(*b, j, 1),
                  side(*b, j+1, 1), side(*a, j+1, 1)]
        nx, height = segment['normal']
        face(points, paint, (nx, 0, height))

for sign in (-1, 1):
    for j, band in enumerate(bands):
        for (x, h), (xx, hh) in zip(profile, profile[1:]):
            mid = (h + hh) / 2
            role = paint
            if .974 < mid < 1.319:
                role = band
            elif band == glass and (.969 < mid < .975 or 1.319 <= mid < 1.327):
                role = seal
            points = [side(x, h, j, sign), side(xx, hh, j, sign),
                      side(xx, hh, j+1, sign), side(x, h, j+1, sign)]
            face(points, role, (sign, 0, 1 if mid > 1.36 else 0))

    # The backlight spans the raked end plane. Extend the crown across the
    # upper edge using a fan above the glass, leaving the pane gently crowned.
    edge = [side(x, h, -1, sign) for x, h in profile]
    fractions = [0, .84, .86, 1]

    def across(p, f):
        x, y, h = p
        return (x*f, y + .022*(1-f*f), h)

    # Close the hatch header up to the actual roof arc. The lower edge
    # follows the pane and the upper edge meets the last roof ring exactly.
    shoulder = edge[-1]
    roof_arc = sorted({tuple(p) for seg in sections['roof'] for p in (seg['a'],seg['b'])
                       if p[1] > 1.397 and sign*p[0] >= 0}, key=lambda p: abs(p[0]))
    roof_arc.insert(0, (0, roof_arc[0][1]))
    outline = [side(x,h,-1,1) for x,h in roof_arc] + [side(sign*.624,1.35477,-1,1)]
    for a,b in zip(outline,outline[1:]):
        fa = min(1,abs(a[0]/shoulder[0]))
        fb = min(1,abs(b[0]/shoulder[0]))
        face([a,b,across(shoulder,fb),across(shoulder,fa)], paint,(0,1,1))
    for a, b in zip(edge, edge[1:]):
        for f, g in zip(fractions, fractions[1:]):
            h = (a[2]+b[2])/2
            role = paint
            if .999 < h < 1.327 and g <= .86:
                role = seal if f == .84 or h < 1.021 or h > 1.31 else glass
            face([across(a,f), across(a,g), across(b,g), across(b,f)], role, (0, 1, 1))
    # Short sheet-metal lip below the hatch, rounded over at the trailing edge.
    sill = edge[1]
    for f, g in zip(fractions, fractions[1:]):
        def lip(t):
            x,y,h = across(sill,t)
            return [(x,y,h), (x*.99,1.93-.012*t,h-.022),
                    (x*.97,1.995-.014*t,.901), (x*.97,1.997-.014*t,.878)]
        if g == 1:
            rim = lip(g)
            face([*rim, (rim[0][0], rim[0][1], .91)], paint, (sign,0,0))
        for a,b,c,d in zip(lip(f),lip(f)[1:],lip(g),lip(g)[1:]):
            face([a,b,d,c],paint,(0,1,1))

mesh = bpy.data.meshes.new('Rear cabin')
mesh.from_pydata(vertices, [], faces)
rear = bpy.data.objects.new('Kombi rear cabin', mesh)
bpy.context.collection.objects.link(rear)
for mat in materials.values():
    mesh.materials.append(mat)
for poly, role in zip(mesh.polygons, roles):
    poly.material_index = mesh.materials.find(role)
bpy.context.view_layer.objects.active = rear
rear.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.remove_doubles(threshold=.00001)
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.export_scene.gltf(filepath=str(directory/'rear.gltf'), export_format='GLTF_SEPARATE',
                          use_selection=True, export_yup=True)
bpy.ops.import_scene.gltf(filepath=str(directory/'base.glb'))
for obj in list(bpy.context.scene.objects):
    if obj.name.startswith('lo-'):
        bpy.data.objects.remove(obj, do_unlink=True)
wheel = bpy.data.objects['wheel']
w = bpy.context.scene['wheels']
for i, (s, axle) in enumerate((s, axle) for s in (1,-1) for axle in ('front','rear')):
    obj = wheel if i == 0 else wheel.copy()
    if i:
        bpy.context.collection.objects.link(obj)
    obj.location = (s*w['track'], -w[axle], w['r'])
    if s < 0:
        obj.rotation_euler.z = 3.14159265
# Use the donor's vertex colours in solid view and match the rear paint.
for obj in bpy.context.scene.objects:
    if obj.name == 'paint' or obj == rear:
        obj.color = (*materials[paint].diffuse_color[:3], 1)
    if obj.type == 'MESH' and obj != rear and obj.data.color_attributes.active_color:
        attr = obj.data.color_attributes.active_color
        if obj.name == 'paint':
            for c in attr.data:
                c.color = materials[paint].diffuse_color
if not mesh.color_attributes.active_color:
    attr = mesh.color_attributes.new(name='Preview', type='FLOAT_COLOR', domain='CORNER')
    for poly in mesh.polygons:
        for loop in poly.loop_indices:
            attr.data[loop].color = mesh.materials[poly.material_index].diffuse_color
bpy.ops.object.select_all(action='DESELECT')
rear.select_set(True)
bpy.context.view_layer.objects.active = rear
for area in bpy.context.screen.areas:
    if area.type == 'VIEW_3D':
        space = area.spaces.active
        space.shading.color_type = 'VERTEX'
        space.overlay.show_overlays = False
        space.region_3d.view_rotation = Vector((-4,-5,-2)).to_track_quat('-Z','Y')
        space.region_3d.view_location = (0,0,.75)
        space.region_3d.view_distance = 6
bpy.context.preferences.filepaths.save_version = 0
bpy.ops.wm.save_as_mainfile(filepath=str(directory/'kombi.blend'))
