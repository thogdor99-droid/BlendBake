from pathlib import Path
from contextlib import contextmanager
from typing import NamedTuple
import hashlib
import os
import re
import tempfile

import bpy
import gpu
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from gpu_extras.batch import batch_for_shader
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatVectorProperty, FloatProperty, IntProperty, PointerProperty, StringProperty

NAME = "BlendBake"
TAG = "blendbake_role"
_draw_handle = None
_cage_cache = {}
_projection_cache = {}


def redraw_views(self=None, context=None):
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def sync_group(settings):
    if not settings.bound_low or settings.bound_low != settings.low_target:
        return
    group = next((g for g in settings.groups if g.low_target == settings.bound_low), None)
    if group:
        copy_pair(group, settings.low_target, [slot.mesh for slot in settings.high_sources], settings.extrusion)


def sync_slot(self, context):
    if self.path_from_id().startswith("blendbake.high_sources["):
        close_review(self.id_data)
        sync_group(self.id_data.blendbake)


def change_low(self, context):
    if self.bound_low != self.low_target:
        self.bound_low = None
    if self.review.objects and self.low_target != self.review.objects[0].obj:
        close_review(self.id_data)
    if self.low_target != self.distance_low:
        self.distance_low = self.low_target
        saved = next((g for g in self.groups if g.low_target and g.low_target == self.low_target), None)
        if saved:
            self.extrusion = saved.extrusion
        self.check_distance = bool(self.low_target and not saved)


def sync_distance(self, context):
    self.check_distance = False
    if self.bound_low and self.bound_low == self.low_target:
        for group in self.groups:
            if group.low_target == self.bound_low:
                group.extrusion = self.extrusion
    redraw_views()


class BB_State(bpy.types.PropertyGroup):
    obj: PointerProperty(type=bpy.types.Object)
    hidden: BoolProperty()
    selected: BoolProperty()


class BB_Review(bpy.types.PropertyGroup):
    objects: CollectionProperty(type=BB_State)
    layer: StringProperty()
    previous: PointerProperty(type=bpy.types.Object)
    cage: BoolProperty()
    errors: BoolProperty()
    area: StringProperty(options={'SKIP_SAVE'})
    shading: StringProperty(options={'SKIP_SAVE'})
    signature: StringProperty(options={'SKIP_SAVE'})


def change_workflow(self, context):
    close_review(self.id_data)


def restore_solo(scene):
    s = scene.blendbake
    layer = scene.view_layers.get(s.solo_layer)
    if layer and s.solo:
        for item in s.solo:
            obj = item.obj
            if obj and layer.objects.get(obj.name) == obj:
                obj.hide_set(item.hidden, view_layer=layer)
                obj.select_set(item.selected, view_layer=layer)
        if not s.previous or layer.objects.get(s.previous.name) == s.previous:
            layer.objects.active = s.previous
    s.solo.clear()
    s.previous = None
    s.solo_layer = ""


class BB_OT_manage(bpy.types.Operator):
    bl_idname = "blendbake.manage"
    bl_label = "Manage Bake Meshes"
    bl_options = {'UNDO', 'INTERNAL'}
    action: EnumProperty(items=[('SOLO', "Solo Group", "Isolate this pair or restore visibility"),
        ('ALL', "Select All", "Select low and highs"), ('SELECT', "Select", "Select this mesh"),
        ('EYE', "Visibility", "Toggle this mesh"), ('NEW', "New Group", "Start a new working list")])
    index: IntProperty(default=-1, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        s = context.scene.blendbake
        layer = context.view_layer
        if self.action in {'NEW', 'SOLO'}:
            close_review(context.scene)
        if self.action == 'NEW':
            if s.solo:
                restore_solo(context.scene)
            s.bound_low = None
            s.low_target = None
            s.high_sources.clear()
            s.use_source_list = False
            return {'FINISHED'}
        if self.action == 'SOLO' and s.solo:
            restore_solo(context.scene)
            return {'FINISHED'}
        low, highs = targets(context)
        if not low:
            return {'CANCELLED'}
        objects = {low, *highs}
        if self.action == 'SOLO':
            if s.workflow == 'NAME':
                objects = next(({*ls, *hs} for _, ls, hs in name_groups(s,context).values() if low in ls), objects)
            elif not s.low_target:
                s.low_target = low
            if s.workflow == 'MANUAL' and not s.high_sources:
                for obj in highs:
                    s.high_sources.add().mesh = obj
            s.solo_layer = layer.name
            s.previous = layer.objects.active
            for obj in list(layer.objects):
                item = s.solo.add()
                item.obj, item.hidden, item.selected = obj, obj.hide_get(), obj.select_get()
                if obj.type == 'MESH':
                    obj.hide_set(obj not in objects)
            return {'FINISHED'}
        if self.action in {'SELECT','EYE'}:
            if self.index >= len(s.high_sources):
                return {'CANCELLED'}
            obj = low if self.index < 0 else s.high_sources[self.index].mesh
            if obj not in objects:
                return {'CANCELLED'}
            if self.action == 'EYE':
                obj.hide_set(not obj.hide_get())
                return {'FINISHED'}
            objects = {obj}
        for obj in list(layer.objects):
            if obj in objects:
                obj.hide_set(False)
            obj.select_set(obj in objects)
        layer.objects.active = low if low in objects else next(iter(objects))
        return {'FINISHED'}


def mesh_buttons(row, obj, index):
    if obj and bpy.context.view_layer.objects.get(obj.name) == obj:
        for action, icon in [('SELECT', 'RESTRICT_SELECT_OFF'), ('EYE', 'HIDE_ON' if obj.hide_get() else 'HIDE_OFF')]:
            op = row.operator("blendbake.manage", text="", icon=icon)
            op.action, op.index = action, index


class BB_HighSource(bpy.types.PropertyGroup):
    mesh: PointerProperty(name="High-poly", type=bpy.types.Object, update=sync_slot,
                          poll=lambda self, obj: obj.type == 'MESH')


class BB_Group(bpy.types.PropertyGroup):
    low_target: PointerProperty(type=bpy.types.Object)
    high_sources: CollectionProperty(type=BB_HighSource)
    extrusion: FloatProperty(min=0)


class BB_Member(bpy.types.PropertyGroup):
    mesh: PointerProperty(type=bpy.types.Object)
    is_low: BoolProperty()
    branch: StringProperty()
    branch_id: StringProperty()
    ambiguous: BoolProperty()


class BB_Settings(bpy.types.PropertyGroup):
    review: PointerProperty(type=BB_Review)
    distance_low: PointerProperty(type=bpy.types.Object)
    check_distance: BoolProperty()
    workflow: EnumProperty(items=[('MANUAL','Manual','Use a hand-picked low and high list'),
        ('NAME','Bake by Name','Project only from matching high meshes')], update=change_workflow)
    scope: EnumProperty(name="Scope", items=[('SELECTED','Selected','Keep matched objects and add newly selected matches'),
        ('COLLECTION','Collection','Include child collections'),('SCENE','Scene','All meshes in the view layer')],
        update=change_workflow)
    name_collection: PointerProperty(type=bpy.types.Collection, name="Collection", update=change_workflow)
    matching: EnumProperty(name="Matching", items=[
        ('AUTO', 'Auto', 'Match by collection and name, including sibling Low and High folders'),
        ('NAME', 'Name Only', 'Combine the same base name across all collections in scope')],
        default='AUTO', update=change_workflow)
    low_suffix: StringProperty(name="Low", default="_low")
    high_suffix: StringProperty(name="High", default="_high")
    auto_sync: BoolProperty(name="Auto Sync", default=True)
    matched: CollectionProperty(type=BB_Member)
    focus: PointerProperty(type=bpy.types.Object, update=change_workflow)
    output_mode: EnumProperty(name="Output", items=[
        ('MATERIAL','By Material','One normal image per material across matching groups'),
        ('GROUP','By Group','One image per name group'),
        ('OBJECT','By Object','One image per low'),
        ('SINGLE','Single Texture','All groups in one UV tile')])
    atlas_name: StringProperty(name="Texture", default="Atlas")
    check_overlap: BoolProperty(name="Check UV Overlap", default=True,
        description="Block overlapping UV interiors sampled on a 512 grid. Disable for intentional stacking")
    skip_invalid: BoolProperty(name="Skip Invalid Groups", default=False)
    fit_each: BoolProperty(name="Auto Fit Each Low", default=False)
    assign_maps: BoolProperty(name="Auto Assign Normal", default=True)
    show_matches: BoolProperty(name="Show Meshes", default=False)
    match_scope: StringProperty()
    match_config: StringProperty()
    aa: EnumProperty(name="Anti-Aliasing", items=[
        ("OFF", "Off", "One center ray per pixel"),
        ("2", "2x", "Two subpixel samples"),
        ("4", "4x", "Four rotated samples"),
        ("8", "8x", "Eight samples for fine detail"),
        ("ADAPTIVE", "Adaptive", "Resample normal, hit and UV edges with eight rays")], default="OFF")
    draft_size: EnumProperty(name="Draft", items=[("512","512","Fast draft"),("1024","1K","Detailed draft")], default="512")
    radius: FloatProperty(name="Brush Radius", default=0.5, min=0.000001, precision=5)
    strength: FloatProperty(name="Brush Step", default=0.01, min=0.000001, precision=5)
    solo: CollectionProperty(type=BB_State)
    solo_layer: StringProperty()
    previous: PointerProperty(type=bpy.types.Object)
    bound_low: PointerProperty(type=bpy.types.Object)
    groups: CollectionProperty(type=BB_Group)
    source_collection: PointerProperty(name="Collection", type=bpy.types.Collection)
    high_sources: CollectionProperty(type=BB_HighSource)
    show_collection: BoolProperty(name="Add from Collection", options={'SKIP_SAVE'})
    show_fit: BoolProperty(name="Advanced Fit", options={'SKIP_SAVE'})
    show_sources: BoolProperty(default=True)
    use_source_list: BoolProperty(default=False)
    cage_style: EnumProperty(name="Cage Style", items=[
        ('WIRE', "Wire", "Draw the cage edges"),
        ('SURFACE', "Surface", "Tint the visible cage surface to reveal protruding geometry")],
        default='WIRE', update=redraw_views)
    highlight_outside: BoolProperty(name="Highlight Outside Cage", default=False, update=redraw_views,
        description="Show protruding parts of visible high-poly meshes in red using the nearest cage surface")
    transparency: FloatProperty(name="Transparency", subtype='PERCENTAGE', min=0, max=100,
                                default=60, update=redraw_views)
    size: EnumProperty(name="Resolution", items=[("2048", "2K", "2048 square"), ("4096", "4K", "4096 square")], default="2048")
    bake_device: EnumProperty(name="Bake Device", items=[
        ("SCENE", "Scene", "Use the current Cycles device"),
        ("CPU", "CPU", "Bake using the CPU"),
        ("GPU", "GPU", "Bake using an available Cycles GPU"),
        ("FAST", "Fast", "Multithreaded geometric normal projection on Windows x64. Falls back to Scene for unsupported meshes")], default="FAST")
    low_target: PointerProperty(name="Low-poly", type=bpy.types.Object, update=change_low,
                                poll=lambda self, obj: obj.type == "MESH",
                                description="Optional fixed bake target. Select the high-poly sources in the viewport or Outliner")
    flip_x: BoolProperty(name="X")
    flip_y: BoolProperty(name="Y")
    flip_z: BoolProperty(name="Z")
    output_dir: StringProperty(name='PNG Folder', subtype='DIR_PATH', description='Leave empty to pack the map only')
    extrusion: FloatProperty(name="Cage Extrusion", subtype="DISTANCE", default=0.01, min=0.0, precision=5, update=sync_distance)
    fit_minimum: FloatProperty(name="Minimum Fit", subtype='PERCENTAGE', default=1.5, min=0, max=100,
        description="Minimum Auto Fit extrusion as a percentage of the low-poly mesh's largest local dimension")
    preview_cage: BoolProperty(name="Preview Cage", default=False, options={'SKIP_SAVE'},
                               description="Show the extrusion around the low-poly mesh in the viewport",
                               update=redraw_views)
    preview_bake_errors: BoolProperty(name="Preview Bake Errors", default=False, options={'SKIP_SAVE'},
        description="Sample the bake projection on the low-poly mesh. Red marks misses and orange marks back-face hits",
        update=redraw_views)


# Blender exposes the active object but does not order selected_objects by click.
# Remember the first mesh separately for each view layer.
_first_mesh = {}
_selection_owner = object()


def selected_meshes(context):
    # The Outliner and sidebar can expose different context.selected_objects.
    layer = context.view_layer
    return [obj for obj in layer.objects if obj.type == 'MESH' and obj.select_get(view_layer=layer)]


def selection_pair(context, selected):
    """Resolve the new selection independently of the current bake targets."""
    layer = context.view_layer
    key = (context.scene.session_uid, layer.as_pointer())
    active = layer.objects.active
    if not selected or active not in selected:
        _first_mesh.pop(key, None)
        return None, []
    if len(selected) == 1:
        _first_mesh[key] = selected[0].session_uid
        return selected[0], []
    first = _first_mesh.get(key)
    low = next((obj for obj in selected if obj.session_uid == first), None)
    if low is None and len(selected) == 2:
        low = next(obj for obj in selected if obj != active)
        _first_mesh[key] = low.session_uid
    if low is None:
        _first_mesh.pop(key, None)
        return None, []
    return low, [obj for obj in selected if obj != low]


def targets(context, selected=None):
    layer = context.view_layer
    if not layer or context.mode != "OBJECT":
        return None, []
    settings = getattr(context.scene, 'blendbake', None)
    # Hiding selected highs clears Blender's selection. Keep an unpinned
    # working pair usable until the review ends, without saving new slots.
    if settings and settings.review.objects:
        low, *highs = (item.obj for item in settings.review.objects)
        if low and layer.objects.get(low.name) == low:
            return low, [o for o in highs if o and layer.objects.get(o.name) == o]
        return None, []
    if settings and settings.workflow == "NAME":
        return name_target(settings, context)
    pinned = settings.low_target if settings else None
    if pinned and layer.objects.get(pinned.name) != pinned:
        return None, []
    if settings and (settings.high_sources or (pinned and settings.use_source_list)):
        if not pinned:
            return None, []
        return pinned, list(dict.fromkeys(item.mesh for item in settings.high_sources
                           if item.mesh and item.mesh != pinned and layer.objects.get(item.mesh.name) == item.mesh))
    if selected is None:
        selected = selected_meshes(context)
    if pinned:
        return pinned, [obj for obj in selected if obj != pinned]
    return selection_pair(context, selected)


def observe_selection():
    context = bpy.context
    if getattr(context, "window", None) and getattr(context, "view_layer", None) and context.mode == 'OBJECT':
        selection_pair(context, selected_meshes(context))


def subscribe_selection():
    bpy.msgbus.subscribe_rna(key=(bpy.types.LayerObjects, "active"),
                             owner=_selection_owner, args=(), notify=observe_selection)


@persistent
def reset_selection(_):
    _mesh_revisions.clear()
    _slot_cache.clear()
    _first_mesh.clear()
    _cage_cache.clear()
    _projection_cache.clear()
    subscribe_selection()


CAGE = "blendbake_adaptive"
BASE = "blendbake_fit"
STAMP = "blendbake_topology"


def topology(mesh):
    loops = np.empty(len(mesh.loops), dtype=np.int32)
    counts = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loops)
    mesh.polygons.foreach_get("loop_total", counts)
    return hashlib.blake2s(loops.tobytes() + counts.tobytes()).hexdigest()


def vertex_frame(mesh):
    points = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    normals = np.empty_like(points)
    mesh.vertices.foreach_get("co", points.ravel())
    mesh.vertices.foreach_get("normal", normals.ravel())
    return points, normals


def offsets(low, mesh):
    if CAGE not in low:
        return None
    if len(low[CAGE]) != len(mesh.vertices) or low.get(STAMP) != topology(mesh):
        raise ValueError(f"{low.name}: topology changed. Reset or refit Adaptive Cage")
    return np.asarray(low[CAGE], dtype=np.float32).copy()


def cage_vertices(low, mesh):
    values = offsets(low, mesh)
    if values is None:
        return None
    points, normals = vertex_frame(mesh)
    return points + values[:, None] * normals


def write_cage(low, values):
    low[CAGE] = values.astype(np.float32).tolist()
    mark_review_edit(low.data)
    _projection_cache.clear()
    _cage_cache.clear()
    redraw_views()


def smart_fit(mesh, geometry, minimum):
    points, normals = vertex_frame(mesh)
    faces = mesh_triangles(mesh, "vertices")
    if not len(faces) or not geometry or any(not len(t) for _, t in geometry):
        raise ValueError("Every mesh needs faces")
    scale = float(np.ptp(points, axis=0).max())
    margin = max(scale * 0.0001, 1e-7)
    distances = np.full(len(points), max(scale * minimum / 100, margin), dtype=np.float32)
    samples = []
    budget = max(100, 50000 // len(geometry))
    for vertices, triangles in geometry:
        samples.append(vertices[::max(1, (len(vertices)+budget-1)//budget)])
        subset = triangles[::max(1, (len(triangles)+budget-1)//budget)]
        samples.append(vertices[subset].mean(axis=1))
        # Sparse high meshes need interior samples too.
        steps = min(12, int((budget / len(subset)) ** .5))
        if steps >= 3:
            weights = np.array([(i,j,steps-i-j) for i in range(steps+1)
                                for j in range(steps+1-i) if max(i,j,steps-i-j)<steps]) / steps
            samples.append((weights @ vertices[subset]).reshape(-1,3))
    samples = [Vector(p) for p in np.concatenate(samples)]
    # Expand only triangles with outside samples. Keep the best tested pass.
    best = None
    for step in range(6):
        tree, eps = cage_tree(points + distances[:, None] * normals, faces)
        increments = np.zeros_like(distances)
        misses = 0
        for sample in samples:
            nearest, normal, index, _ = tree.find_nearest(sample)
            if nearest is None:
                raise ValueError("Degenerate low mesh")
            depth = normal.dot(sample - nearest)
            if depth <= eps:
                continue
            misses += 1
            ids = faces[index]
            rate = max(0.25, float(np.mean(normals[ids] @ np.asarray(normal))))
            increments[ids] = np.maximum(increments[ids], (depth + margin) / rate)
        if best is None or misses < best[0]:
            best = misses, distances.copy()
        if not misses:
            break
        distances += increments
    return best[1], best[0], len(samples)


def unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-20)


def corner_vectors(mesh):
    normals = np.empty((len(mesh.loops), 3), dtype=np.float32)
    mesh.corner_normals.foreach_get("vector", normals.ravel())
    return normals


def texel_blocks(uv, size):
    a, b, c = uv * size - .5
    u, v = b - a, c - a
    det = u[0] * v[1] - u[1] * v[0]
    if abs(det) < 1e-10:
        return
    x0, y0 = np.maximum(np.ceil(np.minimum.reduce([a,b,c])).astype(int), 0)
    x1, y1 = np.minimum(np.floor(np.maximum.reduce([a,b,c])).astype(int)+1, size)
    if x1 <= x0:
        return
    rows = max(1, 65536 // (x1-x0))
    for start in range(y0, y1, rows):
        y, x = np.ogrid[start:min(start+rows,y1), x0:x1]
        s = ((x-a[0])*v[1] - (y-a[1])*v[0])/det
        t = ((y-a[1])*u[0] - (x-a[0])*u[1])/det
        iy, ix = np.nonzero((s>=-1e-7) & (t>=-1e-7) & (s+t<=1.0000001))
        if len(ix):
            yield (iy+start, ix+x0), np.column_stack((1-s[iy,ix]-t[iy,ix], s[iy,ix], t[iy,ix]))


def pad_islands(pixels, mask, amount):
    # Propagate only the island border. Do not cover missed rays inside UVs.
    inner = mask.copy()
    inner[1:] &= mask[:-1]
    inner[:-1] &= mask[1:]
    inner[:,1:] &= mask[:,:-1]
    inner[:,:-1] &= mask[:,1:]
    y, x = np.nonzero(mask & ~inner)
    for _ in range(amount):
        if not len(y):
            break
        yy, xx = [], []
        for dy, dx in ((1,0),(-1,0),(0,1),(0,-1)):
            i = np.clip(y+dy,0,len(mask)-1)
            j = np.clip(x+dx,0,len(mask)-1)
            valid = ~mask[i,j]
            i, j = i[valid], j[valid]
            pixels[i,j] = pixels[y[valid],x[valid]]
            mask[i,j] = True
            yy.append(i)
            xx.append(j)
        y, x = np.concatenate(yy), np.concatenate(xx)


def uv_charts(mesh, uv, loops):
    # Label triangles joined by a complete edge in both mesh and UV space.
    vertex = np.empty(len(mesh.loops), np.int32)
    mesh.loops.foreach_get("vertex_index", vertex)
    keys = np.column_stack((vertex, uv.view(np.int32)))
    ids = np.unique(keys, axis=0, return_inverse=True)[1].reshape(-1)[loops]
    edges = np.stack((ids, np.roll(ids,-1,axis=1)), axis=2).reshape(-1,2)
    edges.sort(axis=1)
    order = np.lexsort((edges[:,1], edges[:,0]))
    same = (edges[order[1:]] == edges[order[:-1]]).all(axis=1)
    left, right = order[1:][same]//3, order[:-1][same]//3
    labels = np.arange(len(loops), dtype=np.int32)
    while len(left):
        a, b = labels[left], labels[right]
        different = a != b
        if not different.any():
            break
        np.minimum.at(labels, np.maximum(a,b), np.minimum(a,b))
        while True:
            shorter = labels[labels]
            if np.array_equal(shorter, labels):
                break
            labels = shorter
        left, right = left[different], right[different]
    return labels


def fast_project(mesh, uv, points, cage, fallback, tangent, bitangent, normal,
                 loops, xyz, faces, high, image, flips, extrusion, samples=1, canvas=None):
    import ctypes as ct
    import sys
    if sys.platform != "win32" or ct.sizeof(ct.c_void_p) != 8:
        return False
    import _ctypes
    size = image.size[0]
    if not (0 < size <= 8192 and size == image.size[1] and len(loops) and len(faces)):
        return False
    if cage is None:
        p, direction, _ = cage_components(mesh)
        origins = p
    else:
        ids = np.empty(len(mesh.loops), dtype=np.int32)
        mesh.loops.foreach_get("vertex_index", ids)
        p, origins, direction = points[ids], cage[ids], fallback[ids]
        extrusion = -1
    corners = np.ascontiguousarray(np.column_stack((uv,p,origins,direction,tangent,bitangent,normal)), np.float32)
    xyz = np.ascontiguousarray(xyz, np.float32)
    high = np.ascontiguousarray(high, np.float32)
    loops = np.ascontiguousarray(loops, np.int32)
    faces = np.ascontiguousarray(faces, np.int32)
    if (corners.shape != (len(mesh.loops),20) or high.shape != (len(faces),3,3)
            or xyz.shape != (len(xyz),3) or faces.shape[1:] != (3,) or loops.shape[1:] != (3,)
            or loops.min()<0 or loops.max()>=len(corners) or faces.min()<0 or faces.max()>=len(xyz)
            or not all(np.isfinite(a).all() for a in (corners,xyz,high,extrusion))):
        raise ValueError("Invalid projection mesh")
    epsilon = max(1e-8, float(np.ptp(xyz,axis=0).max())*1e-6)
    factor = np.where(flips,-.5,.5).astype(np.float32)
    pixels = np.empty((size,size,4),dtype=np.float32)
    pixels[:] = (.5,.5,0 if flips[2] else 1,1)
    covered = np.zeros((size,size),dtype=np.uint8)
    charts = uv_charts(mesh, uv, loops) if samples != 1 else None
    try:
        backend = ct.CDLL(str(Path(bpy.app.binary_path).parent / "blender.shared" / "embree4.dll"))
        try:
            lib = ct.CDLL(str(Path(__file__).with_name("bbfast.dll")))
            try:
                lib.project_aa.argtypes = [ct.c_void_p]*9 + [ct.c_int]*4 + [ct.c_float]*2 + [ct.c_int, ct.c_void_p]
                arrays = (corners,loops,xyz,faces,high,pixels,covered,factor)
                ok = lib.project_aa(backend._handle, *(a.ctypes.data for a in arrays),
                                 size,len(loops),len(xyz),len(faces),extrusion,epsilon,samples,
                                 charts.ctypes.data if charts is not None else None)
            finally:
                _ctypes.FreeLibrary(lib._handle)
        finally:
            _ctypes.FreeLibrary(backend._handle)
    except (OSError, AttributeError) as error:
        print("BlendBake acceleration unavailable", error)
        return False
    if not ok:
        return False
    if not covered.any():
        raise ValueError("No UV pixels inside the 0-1 tile")
    if canvas is not None:
        output, mask = canvas
        valid = covered != 0
        np.copyto(output, pixels, where=valid[:,:,None])
        mask |= valid
        return True
    if not covered.all():
        pad_islands(pixels,covered.astype(bool),size//128)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    return True


def adaptive_bake(context, low, sources, image, uv_name, flips, extrusion=0, samples=1, slots=None, canvas=None):
    # Cast directly from interpolated cage positions, preserving the low tangent frame.
    graph = context.evaluated_depsgraph_get()
    target = low.evaluated_get(graph)
    mesh = target.data
    cage = cage_vertices(low, mesh)
    points, fallback = vertex_frame(mesh)
    verts = mesh_triangles(mesh, "vertices")
    loops = mesh_triangles(mesh, "loops")
    uv = np.empty((len(mesh.loops),2), dtype=np.float32)
    layer = mesh.uv_layers.get(uv_name)
    if not layer:
        raise ValueError("Missing evaluated UV layer")
    layer.data.foreach_get("uv", uv.ravel())
    mesh.calc_tangents(uvmap=uv_name)
    tangent = np.empty((len(mesh.loops),3), dtype=np.float32)
    sign = np.empty(len(mesh.loops), dtype=np.float32)
    mesh.loops.foreach_get("tangent", tangent.ravel())
    mesh.loops.foreach_get("bitangent_sign", sign)
    normal = corner_vectors(mesh)
    bitangent = np.cross(normal,tangent)*sign[:,None]
    inverse = target.matrix_world.inverted()
    positions, triangles, normals = [], [], []
    offset = 0
    for src in sources:
        obj = src.evaluated_get(graph)
        transform = inverse @ obj.matrix_world
        xyz = mesh_points(obj.data, transform)
        positions.append(xyz)
        triangles.append(mesh_triangles(obj.data, "vertices")+offset)
        offset += len(xyz)
        n = unit(corner_vectors(obj.data) @ np.asarray(transform.to_3x3().inverted()))
        normals.append(n[mesh_triangles(obj.data, "loops")].astype(np.float32))
    xyz, faces, high = map(np.concatenate, (positions,triangles,normals))
    if slots is not None:
        keep = slot_triangles(mesh, slots)
        loops, verts = loops[keep], verts[keep]
    if fast_project(mesh, uv, points, cage, fallback, tangent, bitangent, normal,
                    loops, xyz, faces, high, image, flips, extrusion, samples, canvas):
        return True
    if canvas is not None:
        return False
    if samples != 1:
        raise ValueError('AA requires the Windows x64 Fast library. Set AA to Off to use fallback baking')
    if cage is None:
        return False
    tree, epsilon = cage_tree(xyz, faces)
    cast = tree.ray_cast
    size = image.size[0]
    pixels = np.empty((size,size,4),dtype=np.float32)
    pixels[:] = (.5,.5,0 if flips[2] else 1,1)
    covered = np.zeros((size,size),dtype=bool)
    factor = np.where(flips,-.5,.5)
    for vi, li in zip(verts, loops):
        for indices, weights in texel_blocks(uv[li],size):
            covered[indices] = True
            origin = weights @ cage[vi]
            direction = weights @ points[vi] - origin
            zero = np.linalg.norm(direction,axis=1)<1e-12
            if zero.any():
                direction[zero] = -weights[zero] @ fallback[vi]
            direction = unit(direction)
            origin -= direction*epsilon
            def ray_hits():
                for o,d in zip(origin.tolist(), direction.tolist()):
                    _,_,index,distance = cast(o,d)
                    yield (-1,0.) if index is None else (index,distance)
            hits = np.fromiter(ray_hits(), dtype=[("id","i4"),("distance","f4")], count=len(origin))
            ok = hits["id"] >= 0
            if not ok.any():
                continue
            ids = hits["id"][ok]
            loc = origin[ok] + direction[ok]*hits["distance"][ok,None]
            a,b,c = xyz[faces[ids]].transpose(1,0,2)
            u,v,w = b-a,c-a,loc-a
            cross = np.cross(u,v)
            def dot(x,y):
                return np.einsum("ij,ij->i",x,y)
            coeff = cross / np.maximum(dot(cross,cross)[:,None],1e-32)
            s,t = dot(np.cross(w,v),coeff),dot(np.cross(u,w),coeff)
            n = unit(np.einsum("ij,ijk->ik",np.column_stack((1-s-t,s,t)),high[ids]))
            basis = np.stack([weights[ok] @ axis[li] for axis in (tangent,bitangent,normal)],axis=2)
            try:
                local = np.linalg.solve(basis,n[:,:,None])[:,:,0]
            except np.linalg.LinAlgError:
                local = np.einsum("ijk,ik->ij", np.linalg.pinv(basis), n)
            pixels[indices[0][ok],indices[1][ok],:3] = .5 + unit(local)*factor
    if not covered.any():
        raise ValueError("No UV pixels inside the 0-1 tile")
    pad_islands(pixels,covered,size//128)
    image.pixels.foreach_set(pixels.ravel())
    image.update()


def smooth_values(mesh, values):
    edges = np.empty((len(mesh.edges), 2), dtype=np.int32)
    mesh.edges.foreach_get("vertices", edges.ravel())
    indices = edges.ravel()
    sums = np.bincount(indices, weights=values[edges[:, ::-1].ravel()], minlength=len(values))
    return (sums + values) / (np.bincount(indices, minlength=len(values)) + 1)


def brush_dab(mesh, points, values, baseline, hit, radius, strength, mode):
    weights = np.maximum(0, 1 - np.linalg.norm(points - np.asarray(hit), axis=1) / radius)
    if mode == 'RESET':
        return np.where(weights > 0, baseline, values)
    if mode == 'SMOOTH':
        return values + weights * (smooth_values(mesh, values) - values)
    return np.maximum(0, values + weights * strength * (-1 if mode == 'PULL' else 1))


class BB_OT_adaptive(bpy.types.Operator):
    bl_idname = "blendbake.adaptive"
    bl_label = "Adaptive Cage"
    bl_options = {'UNDO', 'INTERNAL'}
    action: EnumProperty(items=[('FIT', "Smart Auto Fit", "Fit a separate distance at each low vertex"),
        ('CREATE', "Create", "Start at Cage Extrusion"), ('RESET', "Reset", "Discard adaptive offsets and use uniform extrusion"),
        ('SMOOTH', "Smooth", "Average adjacent vertex offsets"), ('RESTORE', "Restore", "Restore the last fit")])

    def execute(self, context):
        low, sources = targets(context)
        s = context.scene.blendbake
        if not low or not low.is_editable:
            return {'CANCELLED'}
        if self.action == 'RESET':
            for key in (CAGE, BASE, STAMP):
                if key in low:
                    del low[key]
            _projection_cache.clear()
            _cage_cache.clear()
            redraw_views()
            return {'FINISHED'}
        hidden = [o for o in [low, *sources] if o.hide_get()]
        try:
            for o in hidden:
                o.hide_set(False)
            graph = context.evaluated_depsgraph_get()
            target = low.evaluated_get(graph)
            mesh = target.data
            if not mesh.polygons or abs(target.matrix_world.determinant()) == 0:
                raise ValueError("Low needs faces and nonzero scale")
            if self.action == 'FIT':
                if s.high_sources:
                    checked_pair(context, s)
                inverse = target.matrix_world.inverted()
                geometry = [(mesh_points(o.data, inverse @ o.matrix_world), mesh_triangles(o.data, "vertices"))
                            for o in (src.evaluated_get(graph) for src in sources)]
                values, outside, count = smart_fit(mesh, geometry, s.fit_minimum)
                self.report({'WARNING'} if outside else {'INFO'}, f"{outside} of {count} samples outside cage")
                s.highlight_outside = True
            elif self.action == 'CREATE':
                values = np.full(len(mesh.vertices), s.extrusion)
            else:
                values = offsets(low, mesh)
                if values is None:
                    return {'CANCELLED'}
                values = smooth_values(mesh, values) if self.action == 'SMOOTH' else np.asarray(low[BASE])
            stamp = topology(mesh)
            if self.action in {'CREATE', 'FIT'}:
                low[STAMP] = stamp
                low[BASE] = values.tolist()
            write_cage(low, values)
            s.preview_cage = True
            return {'FINISHED'}
        except ValueError as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        finally:
            for o in hidden:
                o.hide_set(True)


class BB_OT_brush(bpy.types.Operator):
    bl_idname = "blendbake.cage_brush"
    bl_label = "Cage Brush"
    bl_options = {'UNDO', 'BLOCKING'}

    def invoke(self, context, event):
        low, _ = targets(context)
        if not low or not low.visible_get() or not low.is_editable or CAGE not in low:
            self.report({'WARNING'}, "Show the low mesh and create an adaptive cage first")
            return {'CANCELLED'}
        region = next(r for r in context.area.regions if r.type == 'WINDOW')
        self.region = region
        self.low = low
        mesh = low.evaluated_get(context.evaluated_depsgraph_get()).data
        try:
            self.original = offsets(low, mesh)
            self.inverse = low.matrix_world.inverted()
        except ValueError as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        self.points, _ = vertex_frame(mesh)
        self.tree, _ = cage_tree(self.points, mesh_triangles(mesh, "vertices"))
        self.painting = False
        self.old_preview = context.scene.blendbake.preview_cage
        context.scene.blendbake.preview_cage = True
        context.area.header_text_set("LMB push | Ctrl pull | Shift smooth | Alt reset | Enter apply | Esc cancel")
        context.window.cursor_modal_set('PAINT_BRUSH')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def finish(self, context, cancel):
        context.window.cursor_modal_restore()
        if context.area:
            context.area.header_text_set(None)
        if cancel:
            write_cage(self.low, self.original)
            context.scene.blendbake.preview_cage = self.old_preview
        return {'CANCELLED'} if cancel else {'FINISHED'}

    def cancel(self, context):
        self.finish(context, True)

    def modal(self, context, event):
        from bpy_extras import view3d_utils as view
        if event.type in {'ESC', 'RIGHTMOUSE'}:
            return self.finish(context, True)
        if event.type in {'RET', 'NUMPAD_ENTER'}:
            return self.finish(context, False)
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE':
            self.painting = event.value == 'PRESS'
        if self.painting and event.type in {'LEFTMOUSE', 'MOUSEMOVE'}:
            region = self.region
            rv = context.space_data.region_3d
            xy = event.mouse_x - region.x, event.mouse_y - region.y
            origin = self.inverse @ view.region_2d_to_origin_3d(region, rv, xy)
            direction = self.inverse.to_3x3() @ view.region_2d_to_vector_3d(region, rv, xy)
            hit = self.tree.ray_cast(origin, direction)[0]
            if hit is not None:
                s = context.scene.blendbake
                mode = 'RESET' if event.alt else 'SMOOTH' if event.shift else 'PULL' if event.ctrl else 'PUSH'
                mesh = self.low.evaluated_get(context.evaluated_depsgraph_get()).data
                values = brush_dab(mesh, self.points, np.asarray(self.low[CAGE]), np.asarray(self.low[BASE]),
                                   hit, s.radius, s.strength, mode)
                write_cage(self.low, values)
        return {'RUNNING_MODAL'}


def cage_components(mesh):
    vertices = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    normals = np.empty_like(vertices)
    mesh.vertices.foreach_get("co", vertices.ravel())
    mesh.vertices.foreach_get("normal", normals.ravel())
    corners = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", corners)
    counts = np.empty(len(mesh.polygons), dtype=np.int32)
    smooth = np.empty(len(counts), dtype=np.bool_)
    flat_normals = np.empty((len(counts), 3), dtype=np.float32)
    mesh.polygons.foreach_get("loop_total", counts)
    mesh.polygons.foreach_get("use_smooth", smooth)
    mesh.polygons.foreach_get("normal", flat_normals.ravel())
    directions = np.repeat(flat_normals, counts, axis=0)
    smooth_corners = np.repeat(smooth, counts)
    directions[smooth_corners] = normals[corners[smooth_corners]]
    starts = np.arange(len(corners), dtype=np.int32)
    ends = starts + 1
    last = counts.cumsum() - 1
    ends[last] -= counts
    return vertices[corners], directions, np.column_stack((starts, ends))


def cage_lines(mesh, distance):
    positions, directions, edges = cage_components(mesh)
    return positions + distance * directions, edges


def mesh_triangles(mesh, indices):
    mesh.calc_loop_triangles()
    triangles = np.empty((len(mesh.loop_triangles), 3), dtype=np.int32)
    mesh.loop_triangles.foreach_get(indices, triangles.ravel())
    return triangles


def cage_tree(positions, triangles):
    tree = BVHTree.FromPolygons(positions, triangles, all_triangles=True)
    tolerance = max(1e-8, float(np.ptp(positions, axis=0).max()) * 1e-6)
    return tree, tolerance


def mesh_points(mesh, transform):
    points = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    mesh.vertices.foreach_get("co", points.ravel())
    matrix = np.asarray(transform)
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def cage_offset(tree, point):
    nearest, normal, _, _ = tree.find_nearest(point)
    return normal.dot(point - nearest) if nearest is not None else 0.0


def fit_cage(mesh, sources, current, minimum_percent):
    positions, directions, _ = cage_components(mesh)
    triangles = mesh_triangles(mesh, "loops")
    surface_points = [points[tris] for points, tris in sources if len(tris)]
    if not len(triangles) or not surface_points:
        return None
    faces = np.concatenate(surface_points)
    samples = np.unique(np.concatenate((faces.reshape(-1, 3),
                                        faces.mean(axis=1),
                                        ((faces + np.roll(faces, 1, axis=1)) * 0.5).reshape(-1, 3))), axis=0)
    probes = tuple(map(Vector, samples[np.linspace(0, len(samples) - 1, min(512, len(samples)), dtype=int)]))
    full_samples = None

    def outside_count(distance, points):
        tree, tolerance = cage_tree(positions + distance * directions, triangles)
        return sum(cage_offset(tree, point) > tolerance for point in points)

    def verify(distance):
        nonlocal full_samples
        if full_samples is None:
            full_samples = tuple(map(Vector, samples))
        tree, tolerance = cage_tree(positions + distance * directions, triangles)
        return all(cage_offset(tree, point) <= tolerance for point in full_samples)

    def covers(distance):
        return not outside_count(distance, probes) and verify(distance)

    scale = max(float(np.ptp(positions, axis=0).max()), 1e-6)
    minimum = float(np.float32(scale * minimum_percent / 100))
    precision = scale / 65536

    def refine(lower, upper):
        while upper - lower > precision:
            middle = float(np.float32((lower + upper) / 2))
            if covers(middle):
                upper = middle
            else:
                lower = middle
        return upper, 0, len(samples)

    count = outside_count(minimum, probes)
    if not count and verify(minimum):
        return minimum, 0, len(samples)

    # Coverage can be nonmonotonic. Scan upward with fine steps near the
    # low-poly, then revisit the most promising intervals at a finer spacing.
    lower = minimum
    step = scale / 512
    limit = max(minimum + scale * 16, current)
    candidates = [(count, minimum, step)]
    while lower < limit:
        upper = float(np.float32(min(lower + step, limit)))
        if upper <= lower:
            break
        count = outside_count(upper, probes)
        if not count and verify(upper):
            return refine(lower, upper)
        candidates.append((count, upper, step))
        lower = upper
        step *= 1.25

    distances = {minimum, max(minimum, current)}
    for _, center, width in sorted(candidates)[:3]:
        for distance in np.linspace(max(minimum, center - width), min(limit, center + width * 1.25), 9):
            distance = float(np.float32(distance))
            distances.add(distance)

    # Rank the small set of finalists with denser samples and count the
    # remaining points on the best candidate and current setting only.
    detail = tuple(map(Vector, samples[np.linspace(0, len(samples) - 1, min(8192, len(samples)), dtype=int)]))
    ranked = sorted((outside_count(distance, detail), distance) for distance in distances)
    for count, distance in sorted(ranked, key=lambda entry: entry[1]):
        if not count and verify(distance):
            lower = max((other for other in distances if other < distance), default=minimum)
            return refine(lower, distance)
    if full_samples is None:
        full_samples = tuple(map(Vector, samples))
    finalists = {ranked[0][1], max(minimum, current)}
    count, distance = min((outside_count(distance, full_samples), distance) for distance in finalists)
    return distance, count, len(samples)


def outside_geometry(mesh, transform, cage, tolerance):
    # Sample the signed offset on the evaluated high mesh. Clip mixed triangles
    # at the zero crossing so the overlay follows the intersection within a face.
    points = mesh_points(mesh, transform)
    distances = np.fromiter((cage_offset(cage, point) - tolerance for point in points),
                            dtype=np.float64, count=len(points))
    triangles = mesh_triangles(mesh, "vertices")
    outside = distances[triangles] > 0
    complete = triangles[outside.all(axis=1)]
    clipped = []
    for triangle in triangles[outside.any(axis=1) & ~outside.all(axis=1)]:
        polygon = []
        previous = triangle[-1]
        for current in triangle:
            a, b = distances[previous], distances[current]
            if (a > 0) != (b > 0):
                polygon.append(points[previous] + (a / (a - b)) * (points[current] - points[previous]))
            if b > 0:
                polygon.append(points[current])
            previous = current
        for j in range(1, len(polygon) - 1):
            clipped.extend((polygon[0], polygon[j], polygon[j + 1]))
    return np.concatenate((points[complete].reshape(-1, 3), np.asarray(clipped).reshape(-1, 3))).astype(np.float32)


_mesh_revisions = {}


def mark_review_edit(mesh):
    if mesh.session_uid in _mesh_revisions:
        _mesh_revisions[mesh.session_uid] += 1


@persistent
def invalidate_cage(scene, depsgraph):
    if _mesh_revisions:
        # The Set Material preview modifier also tags its input mesh when
        # only a shader parameter changes. High meshes still count as edits.
        review = scene.blendbake.review
        low = review.objects[0].obj if review.objects else None
        shading_only = low and any(
            isinstance(u.id, (bpy.types.Material, bpy.types.NodeTree)) and u.id.original.get(TAG) == "normal_preview"
            for u in depsgraph.updates)
        for update in depsgraph.updates:
            if update.is_updated_geometry and isinstance(update.id, bpy.types.Mesh):
                if shading_only and update.is_updated_shading and update.id.original == low.data:
                    continue
                mark_review_edit(update.id.original)
    if _slot_cache and any(u.is_updated_geometry for u in depsgraph.updates):
        _slot_cache.clear()
    if (_cage_cache or _projection_cache) and any(u.is_updated_geometry for u in depsgraph.updates):
        _cage_cache.clear()
        _projection_cache.clear()


def projection_samples(mesh, matrix, cage=None):
    positions, normals, _ = cage_components(mesh)
    triangles = mesh_triangles(mesh, "loops")
    # Sample more densely on low-poly meshes. Dense meshes already have small triangles.
    steps = 4 if len(triangles) <= 4000 else 2 if len(triangles) <= 16000 else 1
    tiles = []
    for i in range(steps):
        for j in range(steps - i):
            tiles.append(((i, j), (i + 1, j), (i, j + 1)))
            if i + j + 1 < steps:
                tiles.append(((i + 1, j), (i + 1, j + 1), (i, j + 1)))
    uv = np.asarray(tiles, dtype=np.float32) / steps
    weights = np.concatenate((1 - uv.sum(axis=2, keepdims=True), uv), axis=2)
    centers = weights.mean(axis=1)
    points = (centers @ positions[triangles]).reshape(-1, 3)
    directions = (centers @ normals[triangles]).reshape(-1, 3)
    lengths = np.linalg.norm(directions, axis=1, keepdims=True)
    np.divide(directions, lengths, out=directions, where=lengths > 0)
    # Blender transforms the projection direction as a normal. The BVH is in
    # target-local space, so transform it back there after the normal transform.
    inverse = np.asarray(matrix.inverted_safe().to_3x3())
    local_rays = -(directions @ inverse @ inverse.T)
    if cage is not None:
        vertices = mesh_triangles(mesh, "vertices")
        directions = (centers @ cage[vertices]).reshape(-1, 3) - points
        local_rays = -directions
    return points, directions, local_rays, positions[triangles], weights


def projection_tree(sources):
    vertices, faces = [], []
    offset = 0
    for mesh, matrix in sources:
        triangles = mesh_triangles(mesh, "vertices")
        if not len(triangles):
            continue
        points = mesh_points(mesh, matrix)
        if matrix.is_negative:
            triangles = triangles[:, ::-1]
        faces.append(triangles + offset)
        vertices.append(points)
        offset += len(points)
    if faces:
        return BVHTree.FromPolygons(np.concatenate(vertices), np.concatenate(faces), all_triangles=True)
    return None


def projection_warnings(samples, tree, extrusion):
    points, directions, rays, triangles, weights = samples
    origins = points + directions * extrusion
    faces = np.zeros(len(points), dtype=np.uint8)
    if tree is None:
        faces.fill(1)
    else:
        cast = tree.ray_cast
        for index, (origin, ray) in enumerate(zip(origins, rays)):
            _, normal, hit, _ = cast(origin, ray)
            if hit is None:
                faces[index] = 1
            elif normal.dot(ray) > 0:
                faces[index] = 2
    warnings = []
    for kind in (1, 2):
        triangle_ids, tile_ids = np.divmod(np.flatnonzero(faces == kind), len(weights))
        warnings.append((weights[tile_ids] @ triangles[triangle_ids]).reshape(-1, 3))
    return warnings


def draw_projection(graph, target, sources, extrusion):
    inverse = target.matrix_world.inverted_safe()
    sources = [obj.evaluated_get(graph) for obj in sources]
    transforms = [inverse @ obj.matrix_world for obj in sources]
    key = (graph.as_pointer(), target.original.session_uid,
           tuple(tuple(row) for row in target.matrix_world),
           tuple((obj.original.session_uid, tuple(tuple(row) for row in matrix))
                 for obj, matrix in zip(sources, transforms)))
    if CAGE in target.original:
        extrusion = 1.0
    if _projection_cache.get("key") != key:
        _projection_cache.clear()
        _projection_cache.update(key=key,
                                 samples=projection_samples(target.data, target.matrix_world, cage_vertices(target.original, target.data)),
                                 tree=projection_tree((obj.data, matrix) for obj, matrix in zip(sources, transforms)),
                                 shader=gpu.shader.from_builtin('UNIFORM_COLOR'))
    shader = _projection_cache["shader"]
    if _projection_cache.get("extrusion") != extrusion:
        warnings = projection_warnings(_projection_cache["samples"], _projection_cache["tree"], extrusion)
        colors = ((1, 0.01, 0.02, 0.9), (1, 0.33, 0.01, 0.9))
        _projection_cache["batches"] = [(color, batch_for_shader(shader, 'TRIS', {"pos": points}))
                                        for color, points in zip(colors, warnings) if len(points)]
        _projection_cache["extrusion"] = extrusion
    batches = _projection_cache["batches"]
    if not batches:
        return
    previous_depth = gpu.state.depth_test_get()
    previous_mask = gpu.state.depth_mask_get()
    previous_blend = gpu.state.blend_get()
    try:
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set('ALPHA')
        with gpu.matrix.push_pop(), gpu.matrix.push_pop_projection():
            # Bias only the overlay depth so the tiles sit over the mesh without z-fighting.
            projection = gpu.matrix.get_projection_matrix()
            projection[2] -= 0.00002 * projection[3]
            gpu.matrix.load_projection_matrix(projection)
            gpu.matrix.multiply_matrix(target.matrix_world)
            shader.bind()
            for color, batch in batches:
                shader.uniform_float("color", color)
                batch.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)
        gpu.state.depth_mask_set(previous_mask)
        gpu.state.depth_test_set(previous_depth)


def draw_overlays():
    context = bpy.context
    settings = context.scene.blendbake
    if not (settings.preview_cage or settings.preview_bake_errors):
        return
    if context.mode != 'OBJECT' or not context.space_data.overlay.show_overlays:
        return
    low, sources = targets(context)
    if low is None:
        low = context.view_layer.objects.active
        if not settings.preview_cage or settings.low_target or not low or low.type != 'MESH' or not low.select_get():
            return
    graph = context.evaluated_depsgraph_get()
    evaluated = low.evaluated_get(graph)
    mesh = evaluated.data
    if not mesh.polygons:
        return
    if CAGE in low and (len(low[CAGE]) != len(mesh.vertices) or low.get(STAMP) != topology(mesh)):
        return
    if settings.preview_cage:
        draw_cage(context, settings, low, sources, graph, evaluated)
    if settings.preview_bake_errors and sources and low.visible_get(view_layer=context.view_layer,
                                                                   viewport=context.space_data):
        draw_projection(graph, evaluated, sources, settings.extrusion)


def draw_cage(context, settings, low, sources, graph, evaluated):
    mesh = evaluated.data
    surface = settings.cage_style == 'SURFACE'
    visible = [obj.evaluated_get(graph) for obj in sources if settings.highlight_outside
               and obj.visible_get(view_layer=context.view_layer, viewport=context.space_data)]
    inverse = evaluated.matrix_world.inverted_safe()
    transforms = [inverse @ obj.matrix_world for obj in visible]
    source_key = tuple((obj.original.session_uid, tuple(value for row in matrix for value in row))
                       for obj, matrix in zip(visible, transforms))
    key = (graph.as_pointer(), low.session_uid, settings.extrusion, surface, source_key)
    if key not in _cage_cache:
        positions, edges = cage_lines(mesh, settings.extrusion)
        if CAGE in low:
            indices = np.empty(len(mesh.loops), dtype=np.int32)
            mesh.loops.foreach_get("vertex_index", indices)
            positions = cage_vertices(low, mesh)[indices]
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        if surface or visible:
            triangles = mesh_triangles(mesh, "loops")
        if surface:
            batch = batch_for_shader(shader, 'TRIS', {"pos": positions}, indices=triangles)
        else:
            batch = batch_for_shader(shader, 'LINES', {"pos": positions}, indices=edges)
        red_batches = []
        if visible:
            cage, tolerance = cage_tree(positions, triangles)
            for obj, matrix in zip(visible, transforms):
                outside = outside_geometry(obj.data, matrix, cage, tolerance)
                if len(outside):
                    red_batches.append(batch_for_shader(shader, 'TRIS', {"pos": outside}))
        _cage_cache.clear()
        _cage_cache[key] = shader, batch, red_batches
    shader, batch, red_batches = _cage_cache[key]
    previous_depth = gpu.state.depth_test_get()
    previous_mask = gpu.state.depth_mask_get()
    previous_blend = gpu.state.blend_get()
    try:
        gpu.state.depth_test_set('LESS_EQUAL' if surface else 'NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set('ALPHA' if surface else 'NONE')
        with gpu.matrix.push_pop():
            gpu.matrix.multiply_matrix(evaluated.matrix_world)
            shader.bind()
            alpha = 1 - settings.transparency / 100 if surface else 1
            shader.uniform_float("color", (0.04, 0.95, 0.85, alpha))
            batch.draw(shader)
            gpu.state.depth_test_set('LESS_EQUAL')
            shader.uniform_float("color", (1.0, 0.005, 0.005, 1.0))
            for red_batch in red_batches:
                red_batch.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)
        gpu.state.depth_mask_set(previous_mask)
        gpu.state.depth_test_set(previous_depth)


def managed_node(tree, role, kind):
    for node in tree.nodes:
        if node.get(TAG) == role and node.bl_idname == kind:
            return node
    node = tree.nodes.new(kind)
    node[TAG] = role
    return node


def attach_normal(mat, image, uv, flips):
    tree = mat.node_tree
    shaders = [n for n in tree.nodes if n.type.startswith("BSDF_") and n.inputs.get("Normal")]
    if not shaders:
        raise ValueError(f"{mat.name}: a top-level BSDF with a Normal input is required")
    anchor = shaders[0].location
    normal = managed_node(tree, "normal", "ShaderNodeNormalMap")
    normal.location = (anchor.x - 210, anchor.y - 150)
    normal.uv_map = uv
    texture = managed_node(tree, "image", "ShaderNodeTexImage")
    texture.location = (anchor.x - 710, normal.location.y)
    coords = managed_node(tree, "uv", "ShaderNodeUVMap")
    coords.uv_map = uv
    coords.location = (texture.location.x - 200, texture.location.y)
    tree.links.new(coords.outputs["UV"], texture.inputs["Vector"])
    source = texture.outputs["Color"]
    # Blender previews tangent normals in +X, +Y, +Z convention.
    correction = next((n for n in tree.nodes if n.get(TAG) == "decode"), None)
    if any(flips):
        correction = managed_node(tree, "decode", "ShaderNodeVectorMath")
        correction.operation = "MULTIPLY_ADD"
        correction.label = "Decode flipped channels"
        correction.location = (anchor.x - 435, normal.location.y)
        correction.inputs[1].default_value = tuple(-1 if v else 1 for v in flips)
        correction.inputs[2].default_value = tuple(int(v) for v in flips)
        tree.links.new(source, correction.inputs[0])
        source = correction.outputs[0]
    elif correction:
        tree.nodes.remove(correction)
    tree.links.new(source, normal.inputs["Color"])
    for shader in shaders:
        tree.links.new(normal.outputs["Normal"], shader.inputs["Normal"])
    tree.nodes.active = texture
    texture.image = image


def baked_normal(obj, index=None):
    for slot in (obj.material_slots if index is None else [obj.material_slots[index]]):
        tree = slot.material.node_tree if slot.material else None
        if tree:
            texture = next((node for node in tree.nodes if node.get(TAG) == "image"
                            and node.type == 'TEX_IMAGE' and node.image), None)
            if texture:
                uv = next((node.uv_map for node in tree.nodes if node.get(TAG) == "uv"
                           and node.type == 'UVMAP'), "")
                # Use the baked convention even if the next bake settings have changed.
                decode = next((n for n in tree.nodes if n.get(TAG) == "decode"
                               and n.type == 'VECT_MATH' and n.operation == 'MULTIPLY_ADD'), None)
                flips = tuple(v < 0 for v in decode.inputs[1].default_value) if decode else (False,) * 3
                if not uv:
                    uv = next((layer.name for layer in obj.data.uv_layers if layer.active_render), "")
                return texture.image, uv, flips
    return None, "", (False,) * 3


def baked_texture(obj):
    return baked_normal(obj)[:2]


def normal_preview(obj):
    return next((modifier for modifier in obj.modifiers if modifier.type == 'NODES'
                 and modifier.node_group and modifier.node_group.get(TAG) == "normal_preview"), None)


def preview_materials(modifier):
    return [node.inputs["Material"].default_value for node in modifier.node_group.nodes
            if node.bl_idname == 'GeometryNodeSetMaterial' and node.inputs["Material"].default_value]


def slot_maps(low):
    result = {}
    for index in used_slots(low.data):
        if index < len(low.material_slots):
            data = baked_normal(low, index)
            if data[0]:
                result[index] = data
    return result


def split_preview(modifier, maps):
    if len(set(maps.values())) < 2:
        return
    group = modifier.node_group
    group["bb_split"] = True
    source = group.nodes["Set Material"]
    previous = None
    for index, (image, uv, flips) in maps.items():
        node = source
        if previous:
            node = group.nodes.new('GeometryNodeSetMaterial')
            node.inputs["Material"].default_value = preview_shader(modifier).copy()
            group.links.new(previous.outputs["Geometry"], node.inputs["Geometry"])
        # Test the incoming face material index before replacing that slot.
        mat_index = group.nodes.new("GeometryNodeInputMaterialIndex")
        equal = group.nodes.new("FunctionNodeCompare")
        equal.data_type = 'INT'
        equal.operation = 'EQUAL'
        a, b = [i for i in equal.inputs if i.enabled and i.type == 'INT'][:2]
        b.default_value = index
        group.links.new(mat_index.outputs[0], a)
        group.links.new(equal.outputs[0], node.inputs["Selection"])
        mat = node.inputs["Material"].default_value
        if preview_mode(modifier) == 'SHADED':
            attach_normal(mat, image, uv, flips)
        else:
            mat.node_tree.nodes["Image Texture"].image = image
            mat.node_tree.nodes["UV Map"].uv_map = uv
        previous = node
    output = next(n for n in group.nodes if n.type == 'GROUP_OUTPUT')
    group.links.new(previous.outputs["Geometry"], output.inputs["Geometry"])
    apply_shading(modifier.id_data.blendbake_shading, modifier)


def preview_shader(modifier):
    return modifier.node_group.nodes["Set Material"].inputs["Material"].default_value


def preview_mode(modifier):
    return modifier.node_group.get("preview_mode", "RGB") if modifier else None


def apply_shading(style, modifier):
    if preview_mode(modifier) != 'SHADED':
        return
    for material in preview_materials(modifier):
        shade_material(style, material)


def shade_material(style, material):
    nodes = material.node_tree.nodes
    shader = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    normal = next((n for n in nodes if n.get(TAG) == "normal"), None)
    if shader and normal:
        shader.inputs["Base Color"].default_value = (*style.tint, 1.0)
        shader.inputs["Metallic"].default_value = style.metallic
        shader.inputs["Roughness"].default_value = style.roughness
        normal.inputs["Strength"].default_value = style.strength if style.enabled else 0.0


def refresh_shading(style, context):
    apply_shading(style, normal_preview(style.id_data))


class BB_Shading(bpy.types.PropertyGroup):
    enabled: BoolProperty(name="Use Normal Map", default=True, update=refresh_shading,
                          description="Compare the same preview material with and without baked normals")
    strength: FloatProperty(name="Normal Strength", min=0, max=5, soft_max=2, default=1, update=refresh_shading)
    roughness: FloatProperty(name="Roughness", min=0, max=1, default=.36, update=refresh_shading)
    metallic: FloatProperty(name="Metallic", min=0, max=1, default=0, update=refresh_shading)
    tint: FloatVectorProperty(name="Color", subtype='COLOR', size=3, min=0, max=1,
                              default=(.42, .42, .42), update=refresh_shading)


class BB_OT_finish(bpy.types.Operator):
    bl_idname = "blendbake.preview_finish"
    bl_label = "Set Preview Material"
    bl_options = {'UNDO'}
    finish: EnumProperty(items=[
        ('CLAY', "Clay", "Warm matte clay for broad changes in the surface"),
        ('GLOSS', "Gloss", "Glossy plastic for fine details and seams"),
        ('METAL', "Metal", "Reflective metal for checking highlights"),
        ('RESET', "Reset", "Restore the default shader and normal strength")])

    def execute(self, context):
        low, _ = targets(context)
        if not low or not low.is_editable or preview_mode(normal_preview(low)) != 'SHADED':
            return {'CANCELLED'}
        style = low.blendbake_shading
        if self.finish == 'RESET':
            for key in ("tint", "roughness", "metallic", "enabled", "strength"):
                style.property_unset(key)
            refresh_shading(style, context)
        else:
            style.tint, style.roughness, style.metallic = {
                'CLAY': ((.55, .35, .23), .72, 0),
                'GLOSS': ((.11, .19, .28), .18, 0),
                'METAL': ((.65, .68, .72), .24, 1),
            }[self.finish]
        return {'FINISHED'}


def draw_shading(layout, low, context):
    style = low.blendbake_shading
    box = layout.box()
    row = box.row(align=True)
    for key, label in (('CLAY','Clay'), ('GLOSS','Gloss'), ('METAL','Metal')):
        row.operator("blendbake.preview_finish", text=label).finish = key
    row.operator("blendbake.preview_finish", text="", icon='LOOP_BACK').finish = 'RESET'
    box.prop(style, "enabled", toggle=True, icon='NORMALS_FACE')
    row = box.row()
    row.enabled = style.enabled
    row.prop(style, "strength", slider=True)
    row = box.row(align=True)
    row.prop(style, "tint", text="")
    row.prop(style, "metallic", slider=True)
    box.prop(style, "roughness", slider=True)
    light = context.space_data.shading
    if light.type == 'MATERIAL' and not light.use_scene_world:
        box.label(text="Viewport Lighting", icon='LIGHT')
        box.prop(light, "studiolight_rotate_z", text="Rotation", slider=True)
        box.prop(light, "studiolight_intensity", text="Intensity", slider=True)


def update_normal_preview(modifier, image, uv, flips):
    material = preview_shader(modifier)
    if preview_mode(modifier) == 'SHADED':
        attach_normal(material, image, uv, flips)
        apply_shading(modifier.id_data.blendbake_shading, modifier)
    else:
        nodes = material.node_tree.nodes
        nodes["Image Texture"].image = image
        nodes["UV Map"].uv_map = uv


def add_normal_preview(obj, image, uv, flips, mode):
    name = "BlendBake Normal Preview"
    material = bpy.data.materials.new(name)
    material[TAG] = "normal_preview"
    group = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    group[TAG] = "normal_preview"
    modifier = None
    try:
        material.use_nodes = True
        tree = material.node_tree
        tree.nodes.clear()
        group["preview_mode"] = mode
        output = tree.nodes.new('ShaderNodeOutputMaterial')
        output.location = (300, 0)
        if mode == 'SHADED':
            shader = tree.nodes.new('ShaderNodeBsdfPrincipled')
        else:
            coords = tree.nodes.new('ShaderNodeUVMap')
            texture = tree.nodes.new('ShaderNodeTexImage')
            shader = tree.nodes.new('ShaderNodeEmission')
            coords.location = (-600, 0)
            texture.location = (-400, 0)
            tree.links.new(coords.outputs["UV"], texture.inputs["Vector"])
            tree.links.new(texture.outputs["Color"], shader.inputs["Color"])
        tree.links.new(shader.outputs[0], output.inputs["Surface"])

        group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        incoming = group.nodes.new('NodeGroupInput')
        outgoing = group.nodes.new('NodeGroupOutput')
        assign = group.nodes.new('GeometryNodeSetMaterial')
        incoming.location = (-220, 0)
        outgoing.location = (220, 0)
        assign.inputs["Material"].default_value = material
        group.links.new(incoming.outputs["Geometry"], assign.inputs["Geometry"])
        group.links.new(assign.outputs["Geometry"], outgoing.inputs["Geometry"])

        modifier = obj.modifiers.new(name, 'NODES')
        modifier.show_render = False
        modifier.show_in_editmode = False
        modifier.node_group = group
        update_normal_preview(modifier, image, uv, flips)
        return modifier
    except Exception:
        if modifier:
            obj.modifiers.remove(modifier)
        bpy.data.node_groups.remove(group)
        bpy.data.materials.remove(material)
        raise


def remove_normal_preview(obj, modifier):
    group = modifier.node_group
    materials = preview_materials(modifier)
    owned = [group.get(k) for k in ("bb_image","bb_draft")] if temporary_preview(modifier) else []
    owned.extend(group[k] for k in group.keys() if k.startswith("bb_mask_"))
    obj.modifiers.remove(modifier)
    if not group.users:
        bpy.data.node_groups.remove(group)
    for material in set(materials):
        if not material.users:
            bpy.data.materials.remove(material)
    for image in set(owned):
        if image and not image.users:
            bpy.data.images.remove(image)


def png_path(folder, object_name):
    if folder.startswith("//") and not bpy.data.filepath:
        raise ValueError("Save the blend file or select an absolute PNG folder")
    directory = Path(bpy.path.abspath(folder)).expanduser().resolve()
    return directory / (bpy.path.clean_name(object_name) + "_Normal.png")


def export_png(image, folder, object_name):
    destination = png_path(folder, object_name)
    directory = destination.parent
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".blendbake-", suffix=".png", delete=False) as temp:
        pending = Path(temp.name)
    try:
        image.file_format = "PNG"
        image.filepath_raw = str(pending)
        image.save()
        image.pack()
        os.replace(pending, destination)
        image.filepath_raw = str(destination)
        for packed in image.packed_files:
            packed.filepath = str(destination)
    finally:
        pending.unlink(missing_ok=True)
    return destination


@contextmanager
def bake_device(context, mode):
    cycles = context.scene.cycles
    previous = cycles.device
    preferences = context.preferences.addons["cycles"].preferences
    backend = preferences.compute_device_type
    changed = []
    try:
        if mode == "GPU":
            for kind in dict.fromkeys((backend, "OPTIX", "CUDA", "HIP", "METAL", "ONEAPI")):
                if kind == "NONE":
                    continue
                try:
                    preferences.compute_device_type = kind
                except TypeError:
                    continue
                devices = preferences.get_devices_for_type(kind)
                available = [d for d in devices if d.type == kind]
                if available:
                    enabled = [d for d in available if d.use] or available[:1]
                    for device in devices:
                        use = device in enabled
                        if device.use != use:
                            changed.append((device, device.use))
                            device.use = use
                    break
            else:
                raise ValueError("No compatible Cycles GPU found. Select CPU or Scene.")
        if mode != "SCENE":
            cycles.device = mode
        yield
    finally:
        cycles.device = previous
        for device, use in changed:
            device.use = use
        if preferences.compute_device_type != backend:
            preferences.compute_device_type = backend


def validate_meshes(low, sources):
    uv = low.data.uv_layers.active
    if not uv:
        raise ValueError("Unwrap the low-poly mesh and select its UV map first")
    if not low.is_editable or not low.data.is_editable:
        raise ValueError("The low-poly object and mesh must be editable")
    for obj in (low, *sources):
        if not obj.data.polygons:
            raise ValueError(f"{obj.name} has no faces")
        if obj.hide_render:
            raise ValueError(f"Enable render visibility on {obj.name}")
    for slot in low.material_slots:
        mat = slot.material
        if mat and mat.node_tree and not any(n.type.startswith("BSDF_") and n.inputs.get("Normal")
                                            for n in mat.node_tree.nodes):
            raise ValueError(f"{mat.name}: a top-level BSDF with a Normal input is required")


def bake(context, low, sources, settings, extrusion, draft=False):
    previous_active = context.view_layer.objects.active
    uv = low.data.uv_layers.active
    scene = context.scene
    old_engine = scene.render.engine
    saved_bake = {}
    size = int(settings.draft_size if draft else settings.size)
    flips = (settings.flip_x, settings.flip_y, settings.flip_z)
    image = bpy.data.images.new(low.name + "_Normal", width=size, height=size, alpha=False, is_data=True)
    originals = [slot.material for slot in low.material_slots]
    prepared = {}
    created = []
    target_mat = bpy.data.materials.new('BlendBake Temporary Target')
    old_images = {n.image for m in originals if m and m.node_tree for n in m.node_tree.nodes if n.get(TAG) == "image" and n.type == "TEX_IMAGE" and n.image}
    old_mesh = low.data
    copied_mesh = None
    keep_draft = False
    committed = False
    slots_touched = False
    preview = normal_preview(low)
    preview_visible = preview.show_viewport if preview else False
    try:
        if preview_visible:
            preview.show_viewport = False
        shared = {slot.material for obj in bpy.data.objects if obj != low
                  for slot in obj.material_slots if slot.material in originals}
        for original in (() if draft else dict.fromkeys(originals or [None])):
            mat = original
            if original is None:
                mat = bpy.data.materials.new(low.name + " Material")
                created.append(mat)
            elif original in shared or not original.is_editable:
                mat = original.copy()
                created.append(mat)
            mat.use_nodes = True
            if not any(n.type.startswith("BSDF_") and n.inputs.get("Normal") for n in mat.node_tree.nodes):
                raise ValueError(f"{mat.name}: a top-level BSDF with a Normal input is required")
            prepared[original] = mat
        target_mat.use_nodes = True
        nodes = target_mat.node_tree.nodes
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = image
        nodes.active = tex
        if old_mesh.users > 1:
            copied_mesh = old_mesh.copy()
            low.data = copied_mesh
        slots_touched = True
        if originals:
            for slot, original in zip(low.material_slots, originals):
                slot.material = target_mat
        else:
            low.data.materials.append(target_mat)
        context.view_layer.objects.active = low
        scene.render.engine = "CYCLES"
        props = scene.render.bake
        overrides = dict(use_selected_to_active=True, use_cage=False, cage_extrusion=extrusion,
                         max_ray_distance=0.0, normal_space="TANGENT", target="IMAGE_TEXTURES",
                         use_clear=True, margin=size//128)
        for channel, axis, flip in zip("rgb", "XYZ", flips):
            overrides["normal_" + channel] = ("NEG_" if flip else "POS_") + axis
        for key, value in overrides.items():
            saved_bake[key] = getattr(props, key)
            setattr(props, key, value)
        meshes = [low, *sources]
        adaptive = CAGE in low
        fast = settings.bake_device == 'FAST'
        scale = low.matrix_world.to_scale()
        projected = False
        if adaptive or (fast and all(abs(abs(k)-1)<1e-5 for k in scale)):
            samples = {"OFF":1, "ADAPTIVE":0, "2":2, "4":4, "8":8}[settings.aa]
            projected = adaptive_bake(context, low, sources, image, uv.name, flips, extrusion, samples)
        elif fast and settings.aa != "OFF":
            raise ValueError("Apply scale to the low mesh for Fast AA or turn AA off")
        if not adaptive and not projected:
            with context.temp_override(object=low, active_object=low, selected_objects=meshes,
                                       selected_editable_objects=meshes), bake_device(context, "SCENE" if fast else settings.bake_device):
                result = bpy.ops.object.bake(type="NORMAL", uv_layer=uv.name, save_mode="INTERNAL")
            if "FINISHED" not in result:
                raise RuntimeError("Cycles did not finish the bake")
        if draft:
            image.name = low.name + "_Draft"
            image.pack()
            keep_draft = True
            return image, None
        destination = None
        if settings.output_dir:
            destination = export_png(image, settings.output_dir, low.name)
        else:
            image.pack()
        for mat in prepared.values():
            attach_normal(mat, image, uv.name, flips)
        for slot, original in zip(low.material_slots, originals or [None]):
            slot.material = prepared[original]
        committed = True
    finally:
        context.view_layer.objects.active = previous_active
        for key, value in saved_bake.items():
            setattr(scene.render.bake, key, value)
        scene.render.engine = old_engine
        if not committed:
            if slots_touched:
                if originals:
                    for slot, original in zip(low.material_slots, originals):
                        slot.material = original
                else:
                    low.data.materials.clear()
            if copied_mesh:
                low.data = old_mesh
                bpy.data.meshes.remove(copied_mesh)
            for mat in created:
                bpy.data.materials.remove(mat)
            if not keep_draft:
                bpy.data.images.remove(image)
        bpy.data.materials.remove(target_mat)
        if preview_visible:
            preview.show_viewport = True
    if temporary_preview(preview) or (preview and preview.node_group.get("bb_split")):
        remove_normal_preview(low,preview)
    elif preview:
        update_normal_preview(preview, image, uv.name, flips)
    for previous in old_images:
        if not previous.users:
            bpy.data.images.remove(previous)
    return image, destination


class BB_OT_set_pair(bpy.types.Operator):
    bl_idname = "blendbake.set_pair"
    bl_label = "Set Pair"
    bl_description = ("Select the low first, then Shift-select one or more highs. "
                      "Replace the working pair without changing saved groups or starting a bake")
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and context.scene.blendbake.workflow == 'MANUAL'

    def execute(self, context):
        low, highs = selection_pair(context, selected_meshes(context))
        if not low or not highs:
            self.report({'WARNING'}, "Select the low alone first, then Shift-select one or more high meshes")
            return {'CANCELLED'}

        settings = context.scene.blendbake
        # Detach before writing slots, even when reusing the saved group's low.
        close_review(context.scene, keep_selection=True)
        settings.bound_low = None
        copy_pair(settings, low, highs, None)
        settings.use_source_list = True
        settings.show_sources = len(highs) <= 10
        redraw_views()
        hint = "  /  Check extrusion or use Auto Fit" if settings.check_distance and CAGE not in low else ""
        self.report({'INFO'}, f"Low: {low.name}  /  High: {len(highs)}{hint}")
        return {'FINISHED'}


class BB_OT_set_low(bpy.types.Operator):
    bl_idname = "blendbake.set_low"
    bl_label = "Set Low"
    bl_description = "Use the active mesh as the low-poly target"
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH' and obj.select_get()

    def execute(self, context):
        settings = context.scene.blendbake
        close_review(context.scene, keep_selection=True)
        if settings.low_target != context.active_object:
            settings.bound_low = None
        settings.low_target = context.active_object
        settings.use_source_list = True
        for index in reversed(range(len(settings.high_sources))):
            if settings.high_sources[index].mesh == settings.low_target:
                settings.high_sources.remove(index)
        redraw_views()
        return {'FINISHED'}


def append_high_meshes(operator, context, collection=False):
    settings = context.scene.blendbake
    layer = context.view_layer
    low = settings.low_target
    if not low and not collection and not settings.high_sources:
        low, _ = targets(context)
    if not low or layer.objects.get(low.name) != low:
        operator.report({'WARNING'}, "Select your low mesh and press Set Low before adding highs")
        return {'CANCELLED'}

    if collection:
        if not settings.source_collection:
            operator.report({'WARNING'}, "Choose a collection first")
            return {'CANCELLED'}
        objects = (obj for obj in settings.source_collection.all_objects
                   if layer.objects.get(obj.name) == obj)
    else:
        objects = selected_meshes(context)
    existing = {item.mesh for item in settings.high_sources}
    candidates = [obj for obj in objects if obj.type == 'MESH' and obj != low]
    new = [obj for obj in candidates if obj not in existing]
    if not new:
        if candidates:
            message = "These meshes are already in the High List"
        elif collection:
            message = "No high meshes in this collection and view layer"
        else:
            message = "Select high meshes in Object Mode. Pin your low with Set Low first"
        operator.report({'WARNING'}, message)
        redraw_views()
        return {'CANCELLED'}

    close_review(context.scene, keep_selection=True)
    settings.low_target = low
    settings.use_source_list = True
    bound = settings.bound_low
    settings.bound_low = None
    empty = [i for i in reversed(range(len(settings.high_sources))) if not settings.high_sources[i].mesh]
    for obj in new:
        slot = settings.high_sources[empty.pop()] if empty else settings.high_sources.add()
        slot.mesh = obj
    settings.show_sources = len(settings.high_sources) <= 10
    settings.bound_low = bound
    sync_group(settings)
    total = len(existing - {None}) + len(new)
    operator.report({'INFO'}, f"{low.name}: added {len(new)} to High List ({total} total)")
    redraw_views()
    return {'FINISHED'}


class BB_OT_add_selected_high(bpy.types.Operator):
    bl_idname = "blendbake.add_selected_high"
    bl_label = "Add Selected High"
    bl_description = "Append selected meshes to the high list, skipping the low and duplicates"
    bl_options = {'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        return append_high_meshes(self, context)


class BB_OT_source_slot(bpy.types.Operator):
    bl_idname = "blendbake.source_slot"
    bl_label = "Edit High-poly Sources"
    bl_options = {'UNDO', 'INTERNAL'}
    index: IntProperty(default=-1, options={'SKIP_SAVE'})
    manual: BoolProperty(default=False, options={'SKIP_SAVE'})
    collection: BoolProperty(default=False, options={'SKIP_SAVE'})
    clear: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        settings = context.scene.blendbake
        if self.clear or self.manual or 0 <= self.index < len(settings.high_sources):
            close_review(context.scene)
        if self.clear:
            settings.high_sources.clear()
            settings.use_source_list = True
        elif self.manual:
            # Capture the low before inserting the first empty list item.
            if not settings.low_target:
                low, _ = targets(context)
                if not low:
                    self.report({'WARNING'}, "Select a low mesh and press Set Low first")
                    return {'CANCELLED'}
                settings.low_target = low
            settings.use_source_list = True
            settings.show_sources = True
            settings.high_sources.add()
        elif 0 <= self.index < len(settings.high_sources):
            settings.high_sources.remove(self.index)
            settings.use_source_list = True
        elif self.index == -1:
            return append_high_meshes(self, context, self.collection)
        else:
            return {'CANCELLED'}
        sync_group(settings)
        redraw_views()
        return {'FINISHED'}


class BB_OT_visibility(bpy.types.Operator):
    bl_idname = "blendbake.visibility"
    bl_label = "Toggle Viewport Visibility"
    bl_options = {'UNDO', 'INTERNAL'}
    role: EnumProperty(items=[('LOW', "Low", ""), ('HIGH', "High", "")])

    def execute(self, context):
        low, sources = targets(context)
        objects = ([low] if low else []) if self.role == 'LOW' else sources
        if not objects:
            return {'CANCELLED'}
        settings = context.scene.blendbake
        # Hiding can clear selection. Keep the bake pair addressable for Show and Bake.
        if settings.workflow == 'MANUAL' and not settings.low_target:
            settings.low_target = low
        if settings.workflow == 'MANUAL' and not settings.high_sources:
            for obj in sources:
                settings.high_sources.add().mesh = obj
        hide = not all(obj.hide_get() for obj in objects)
        for obj in objects:
            obj.hide_set(hide)
        return {'FINISHED'}


class BB_OT_auto_fit_cage(bpy.types.Operator):
    bl_idname = "blendbake.auto_fit_cage"
    bl_label = "Auto Fit Cage"
    bl_description = "Find the smallest tested extrusion that covers the high-poly samples or reduce the amount outside"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        low, sources = targets(context)
        if not low or not sources:
            self.report({'ERROR'}, "Set a low-poly target and at least one high-poly source")
            return {'CANCELLED'}

        layer = context.view_layer
        settings = context.scene.blendbake
        # The bake and fit both use evaluated meshes, including hidden sources.
        hidden = [obj for obj in (low, *sources) if obj.hide_get(view_layer=layer)]
        try:
            for obj in hidden:
                obj.hide_set(False, view_layer=layer)
            graph = context.evaluated_depsgraph_get()
            target = low.evaluated_get(graph)
            inverse = target.matrix_world.inverted_safe()
            geometry = []
            for source in sources:
                evaluated = source.evaluated_get(graph)
                geometry.append((mesh_points(evaluated.data, inverse @ evaluated.matrix_world),
                                 mesh_triangles(evaluated.data, "vertices")))
            result = fit_cage(target.data, geometry, settings.extrusion, settings.fit_minimum)
        finally:
            for obj in hidden:
                obj.hide_set(True, view_layer=layer)

        if result is None:
            self.report({'WARNING'}, "Auto Fit requires faces on the low-poly target and high-poly sources")
            return {'CANCELLED'}

        distance, outside, total = result
        settings.extrusion = distance
        settings.preview_cage = True
        settings.highlight_outside = True
        if outside:
            self.report({'WARNING'}, f"Cage Extrusion {distance:.6g}: {outside:,} of {total:,} samples still outside")
        else:
            self.report({'INFO'}, f"Cage Extrusion fitted to {distance:.6g}")
        return {'FINISHED'}


class BB_OT_normal_preview(bpy.types.Operator):
    bl_idname = "blendbake.normal_preview"
    bl_label = "Preview Baked Normal"
    bl_description = "Toggle a temporary viewport shader on the low mesh. Click the active mode again to restore its materials"
    bl_options = {"UNDO"}
    mode: EnumProperty(items=[
        ('SHADED', "Shaded", "Inspect the baked tangent normals on a neutral lit material"),
        ('RGB', "RGB", "Display the raw normal texture without lighting")],
        default='RGB', options={'SKIP_SAVE'})

    def execute(self, context):
        low, _ = targets(context)
        if not low or not low.is_editable:
            self.report({'WARNING'}, "Select an editable low-poly mesh")
            return {'CANCELLED'}
        modifier = normal_preview(low)
        if not temporary_preview(modifier) and preview_mode(modifier) == self.mode:
            remove_normal_preview(low, modifier)
        else:
            image, uv, flips = baked_normal(low)
            if not image:
                self.report({'WARNING'}, "Bake a normal map for this low-poly mesh first")
                return {'CANCELLED'}
            new = add_normal_preview(low, image, uv, flips, self.mode)
            try:
                split_preview(new, slot_maps(low))
            except Exception:
                remove_normal_preview(low, new)
                raise
            if modifier:
                remove_normal_preview(low, modifier)
                close_review(context.scene, keep_shading=True)
            if context.area and context.area.type == 'VIEW_3D':
                shading = context.space_data.shading
                if shading.type in {'SOLID', 'WIREFRAME'}:
                    shading.type = 'MATERIAL'
        redraw_views()
        return {'FINISHED'}


def copy_pair(target, low, sources, extrusion):
    target.low_target = low
    if extrusion is not None:
        target.extrusion = extrusion
    target.high_sources.clear()
    for obj in sources:
        target.high_sources.add().mesh = obj


def save_group(settings, low, sources, match=False):
    group = next((g for g in settings.groups if g.low_target == low), None)
    distance = group.extrusion if match and group else settings.extrusion
    if group is None:
        group = settings.groups.add()
    copy_pair(group, low, sources, distance)
    return group


def checked_pair(context, pair):
    low = pair.low_target
    sources = [slot.mesh for slot in pair.high_sources]
    if not low or not sources or any(not obj for obj in sources):
        raise ValueError("Missing low or high mesh. Repair the list or remove the group")
    for obj in (low, *sources):
        if obj.type != 'MESH' or context.view_layer.objects.get(obj.name) != obj:
            raise ValueError(f"{obj.name} is not a mesh in this view layer")
    if low in sources or len(set(sources)) != len(sources):
        raise ValueError(f"{low.name}: remove duplicate meshes from High")
    return low, sources, pair.extrusion


def match_selected(context):
    buckets = {}
    for obj in sorted(context.selected_objects, key=lambda obj: obj.name):
        if obj.type != 'MESH':
            continue
        match = re.fullmatch(r"(.+)_(low|high)(?:[._-]\d+)?", obj.name, re.I)
        if match:
            key, role = match.groups()
            buckets.setdefault(key.casefold(), {'low': [], 'high': []})[role.lower()].append(obj)
    valid = [(b['low'][0], b['high']) for b in buckets.values()
             if len(b['low']) == 1 and b['high']]
    return valid, len(buckets) - len(valid)


class BB_OT_group(bpy.types.Operator):
    bl_idname = "blendbake.group"
    bl_label = "Bake Groups"
    bl_options = {'UNDO', 'INTERNAL'}
    action: EnumProperty(items=[
        ('MATCH', "Match Selected by Name", "Select part_low, part_high, part_high_01 etc. Updates matching groups and loads the first"),
        ('SAVE', "Save / Update Group", "Store the current low, highs and cage extrusion for batch baking"),
        ('LOAD', "Load Group", "Replace the current list and cage extrusion with this saved group"),
        ('REMOVE', "Remove Group", "Remove this group without deleting objects")])
    index: IntProperty(default=-1)

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        settings = context.scene.blendbake
        try:
            if self.action == 'SAVE':
                low, sources = targets(context)
                if settings.high_sources:
                    low, sources, _ = checked_pair(context, settings)
                if not low or not sources:
                    raise ValueError("Choose a low and at least one high mesh")
                settings.bound_low = None
                save_group(settings, low, sources)
                copy_pair(settings, low, sources, settings.extrusion)
                settings.bound_low = low
                settings.use_source_list = True
                self.report({'INFO'}, f"Saved {low.name} with {len(sources)} highs")
                return {'FINISHED'}
            if self.action == 'MATCH':
                pairs, skipped = match_selected(context)
                if not pairs:
                    raise ValueError("Select one part_low and one or more part_high meshes per name")
                groups = [save_group(settings, low, highs, True) for low, highs in pairs]
                group = groups[0]
                self.report({'WARNING'} if skipped else {'INFO'},
                            f"Matched {len(groups)} groups, skipped {skipped} incomplete or ambiguous names")
            elif not 0 <= self.index < len(settings.groups):
                raise ValueError("Group no longer exists")
            elif self.action == 'REMOVE':
                if settings.groups[self.index].low_target == settings.bound_low:
                    settings.bound_low = None
                settings.groups.remove(self.index)
                return {'FINISHED'}
            else:
                group = settings.groups[self.index]
            if group.low_target and not group.high_sources:
                pair = group.low_target, [], group.extrusion
            else:
                pair = checked_pair(context, group)
            close_review(context.scene)
            if settings.solo:
                restore_solo(context.scene)
            settings.bound_low = None
            copy_pair(settings, *pair)
            settings.bound_low = settings.low_target
            settings.show_sources = len(settings.high_sources) <= 10
            settings.use_source_list = True
            redraw_views()
            return {'FINISHED'}
        except ValueError as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}


def bake_jobs(context, settings, batch):
    if not batch and settings.workflow == 'NAME':
        ensure_matches(context, settings)
    if not batch and settings.review.objects:
        low, sources = targets(context)
        if not low or len(sources) != len(settings.review.objects) - 1:
            raise ValueError("Missing review mesh. Close Review and check the pair")
    if batch:
        jobs = [checked_pair(context, group) for group in settings.groups]
    elif settings.workflow == "MANUAL" and settings.high_sources:
        jobs = [checked_pair(context, settings)]
    else:
        low, sources = targets(context)
        jobs = [(low, sources, settings.extrusion)] if low and sources else []
    if not jobs:
        raise ValueError("Choose a low and high or save a bake group first")
    filenames = set()
    for low, sources, _ in jobs:
        try:
            validate_meshes(low, sources)
            if CAGE in low:
                offsets(low, low.evaluated_get(context.evaluated_depsgraph_get()).data)
        except ValueError as error:
            raise ValueError(str(error) if str(error).startswith(low.name + ":") else f"{low.name}: {error}") from error
        for obj in (low, *sources):
            if obj.hide_viewport or (not obj.hide_get() and not obj.visible_get()):
                raise ValueError(f"Enable viewport visibility for {obj.name} and its collection")
        if settings.workflow == 'MANUAL' and CAGE not in low and settings.bake_device == 'FAST' and settings.aa != 'OFF':
            if any(abs(abs(k)-1) >= 1e-5 for k in low.matrix_world.to_scale()):
                raise ValueError(f"{low.name}: apply scale for Fast AA or turn AA off")
        filename = bpy.path.clean_name(low.name).casefold()
        if settings.output_dir and filename in filenames:
            raise ValueError(f"Duplicate PNG name for {low.name}. Rename one low mesh")
        filenames.add(filename)
    return jobs


def inspect_map(context, low, sources, extrusion, image, uv_name, flips, slot=None):
    # Sample the baked texture and independently reproject the current geometry.
    graph = context.evaluated_depsgraph_get()
    target = low.evaluated_get(graph)
    mesh = target.data
    layer = mesh.uv_layers.get(uv_name)
    if not layer:
        raise ValueError("The UV map used for this bake is missing")
    width, height = image.size
    if min(width, height) < 1 or image.channels != 4:
        raise ValueError("Load the baked normal image first")
    size = min(512, width, height)
    raw = np.empty((height,width,4),dtype=np.float32)
    image.pixels.foreach_get(raw.ravel())
    xs = ((np.arange(size)+.5)*width/size).astype(int)
    ys = ((np.arange(size)+.5)*height/size).astype(int)
    decoded = (2*raw[ys[:,None],xs,:3]-1)*np.where(flips,-1,1)
    del raw
    length = np.linalg.norm(decoded,axis=2)
    invalid = (~np.isfinite(length)) | (np.abs(length-1)>.1) | (decoded[:,:,2]<-.01)
    uv = np.empty((len(mesh.loops),2),dtype=np.float32)
    layer.data.foreach_get("uv",uv.ravel())
    inverse = target.matrix_world.inverted()
    tree = projection_tree((src.data, inverse @ src.matrix_world)
                           for src in (o.evaluated_get(graph) for o in sources))
    if tree is None:
        raise ValueError("High meshes have no evaluated faces")
    points, normals, _ = cage_components(mesh)
    cage = cage_vertices(low,mesh)
    verts = mesh_triangles(mesh,"vertices")
    loops = mesh_triangles(mesh,"loops")
    if slot is not None:
        keep = slot_triangles(mesh, [slot])
        verts, loops = verts[keep], loops[keep]
    transform = np.asarray(inverse.to_3x3())
    codes = np.zeros((size,size),dtype=np.uint8)
    cast = tree.ray_cast
    def classify(origin, ray):
        _, normal, index, _ = cast(origin,ray)
        if index is None:
            return 2
        return 3 if normal.dot(ray)>0 else 1
    for vi,li in zip(verts,loops):
        for indices,weights in texel_blocks(uv[li],size):
            base = weights @ points[li]
            direction = unit(weights @ normals[li])
            if cage is None:
                origins = base + direction*extrusion
                rays = -direction @ transform @ transform.T
            else:
                origins = weights @ cage[vi]
                rays = base-origins
                flat = np.linalg.norm(rays,axis=1)<1e-12
                rays[flat] = -direction[flat]
            flags = np.fromiter((classify(o,r) for o,r in zip(origins.tolist(),rays.tolist())),
                                dtype=np.uint8,count=len(base))
            codes[indices] = np.maximum(codes[indices],flags)
    codes[(codes==1) & invalid] = 4
    counts = np.bincount(codes.ravel(),minlength=5)
    if not counts[1:].sum():
        raise ValueError("No samples inside the 0-1 UV tile")
    palette = np.array([(0,0,0,1),(.08,.13,.14,1),(1,.005,.005,1),(1,.3,.005,1),(.8,0,1,1)],dtype=np.float32)
    pixels = palette[codes]
    pad_islands(pixels,codes!=0,4)
    mask = bpy.data.images.new("BlendBake Check",width=size,height=size,alpha=False,is_data=True)
    try:
        mask.pixels.foreach_set(pixels.ravel())
        mask.update()
        mask.pack()
    except Exception:
        bpy.data.images.remove(mask)
        raise
    return mask, counts[1:].tolist()


def temporary_preview(modifier):
    return modifier and modifier.node_group.get("bb_temporary", False)


def review_key(s, low, sources):
    """Keep mesh scans out of panel redraws."""
    uv = low.data.uv_layers.active
    objects = [(obj.session_uid, obj.data.session_uid, _mesh_revisions.get(obj.data.session_uid),
                tuple(v for row in obj.matrix_world for v in row)) for obj in (low, *sources)]
    return repr((objects, uv.name if uv else None, CAGE in low, s.extrusion,
                 s.fit_each if s.workflow == 'NAME' else False, s.fit_minimum,
                 s.bake_device, s.aa, s.flip_x, s.flip_y, s.flip_z, s.draft_size))


def flush_preview_changes(layer, low):
    # Blender tags the original mesh when adding/removing the preview modifier.
    # Consume those updates without counting them as edits to the draft input.
    uid = low.data.session_uid
    revision = _mesh_revisions.get(uid)
    layer.update()
    if revision is not None:
        _mesh_revisions[uid] = revision


def show_review(context, low, sources, fresh):
    s = context.scene.blendbake
    state = s.review
    layer = context.view_layer
    if not state.objects:
        state.layer = layer.name
        state.previous = layer.objects.active
        state.cage, state.errors = s.preview_cage, s.preview_bake_errors
        for obj in (low, *sources):
            item = state.objects.add()
            item.obj, item.hidden, item.selected = obj, obj.hide_get(), obj.select_get()
    low.hide_set(False)
    for obj in sources:
        obj.hide_set(True)
    if state.previous in sources:
        layer.objects.active = low
    s.preview_cage = s.preview_bake_errors = False
    if context.area and context.area.type == 'VIEW_3D':
        shading = context.space_data.shading
        if shading.type in {'SOLID', 'WIREFRAME'}:
            state.area, state.shading = str(context.area.as_pointer()), shading.type
            shading.type = 'MATERIAL'
    flush_preview_changes(layer, low)
    if fresh:
        for obj in (low, *sources):
            _mesh_revisions.setdefault(obj.data.session_uid, 0)
        state.signature = review_key(s, low, sources)
    redraw_views()


def close_review(scene, keep_selection=False, keep_shading=False):
    s = scene.blendbake
    state = s.review
    if not state.objects:
        return
    low = state.objects[0].obj
    modifier = normal_preview(low) if low and low.type == 'MESH' else None
    if temporary_preview(modifier) and low.is_editable:
        remove_normal_preview(low, modifier)
    layer = scene.view_layers.get(state.layer)
    if layer:
        restore_selection = not keep_selection and layer.objects.active in (low, state.previous, None)
        for item in state.objects:
            obj = item.obj
            if obj and layer.objects.get(obj.name) == obj:
                obj.hide_set(item.hidden, view_layer=layer)
                if restore_selection:
                    obj.select_set(item.selected, view_layer=layer)
        if restore_selection and (not state.previous or layer.objects.get(state.previous.name) == state.previous):
            layer.objects.active = state.previous
        if restore_selection and low and s.workflow == 'MANUAL' and not s.low_target:
            _first_mesh[scene.session_uid, layer.as_pointer()] = low.session_uid
    if state.area and state.shading and not keep_shading:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D' and str(area.as_pointer()) == state.area:
                    shading = area.spaces.active.shading
                    if shading.type == 'MATERIAL':
                        shading.type = state.shading
    s.preview_cage, s.preview_bake_errors = state.cage, state.errors
    state.objects.clear()
    state.previous = None
    state.area = state.shading = state.signature = ""
    if not any(other.blendbake.review.objects for other in bpy.data.scenes):
        _mesh_revisions.clear()
    redraw_views()


class BB_OT_review(bpy.types.Operator):
    bl_idname = "blendbake.review"
    bl_label = "Review Bake"
    bl_options = {'UNDO', 'INTERNAL'}
    action: EnumProperty(items=[
        ('DRAFT', "Quick Bake", "Bake a temporary shaded normal without exporting or changing the final material"),
        ('CHECK', "Check Bake", "Sample the baked texture and check rays against the current high meshes"),
        ('BACK', "Back to Draft", "Redisplay the checked draft without rebaking"),
        ('CLOSE', "Close", "Remove the temporary preview")])

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        settings = context.scene.blendbake
        low, _ = targets(context)
        previous = normal_preview(low) if low else None
        if self.action == 'CLOSE':
            if settings.review.objects:
                close_review(context.scene)
                return {'FINISHED'}
            if not temporary_preview(previous):
                return {'CANCELLED'}
            remove_normal_preview(low,previous)
            redraw_views()
            return {'FINISHED'}
        if self.action == 'BACK':
            if not temporary_preview(previous) or not previous.node_group.get("bb_draft"):
                return {'CANCELLED'}
            old = previous.node_group
            image = old["bb_draft"]
            new = add_normal_preview(low,image,old["bb_uv"],tuple(old["bb_flips"]),'SHADED')
            group = new.node_group
            group["bb_temporary"] = True
            group["bb_image"] = image
            group["bb_uv"] = old["bb_uv"]
            group["bb_flips"] = list(old["bb_flips"])
            remove_normal_preview(low,previous)
            flush_preview_changes(context.view_layer, low)
            redraw_views()
            return {'FINISHED'}
        image = None
        masks = {}
        hidden = []
        modifier = None
        from_draft = temporary_preview(previous) and preview_mode(previous) == 'SHADED'
        try:
            low, sources, extrusion = bake_jobs(context,settings,False)[0]
            hidden = [o for o in (low,*sources) if o.hide_get()]
            for obj in hidden:
                obj.hide_set(False)
            if settings.workflow == 'NAME' and settings.fit_each:
                extrusion, _ = name_distance(context.evaluated_depsgraph_get(),settings,low,sources)
            if self.action == 'DRAFT':
                image, _ = bake(context,low,sources,settings,extrusion,draft=True)
                uv = low.data.uv_layers.active.name
                flips = (settings.flip_x,settings.flip_y,settings.flip_z)
                mode = 'SHADED'
            else:
                if from_draft:
                    group = previous.node_group
                    source,uv,flips = group["bb_image"],group["bb_uv"],tuple(group["bb_flips"])
                else:
                    source,uv,flips = baked_normal(low)
                if not source:
                    raise ValueError("Quick Bake or bake a final map first")
                maps = {} if temporary_preview(previous) else slot_maps(low)
                if len(set(maps.values())) > 1:
                    counts = [0] * 4
                    for index, data in maps.items():
                        mask, stats = inspect_map(context,low,sources,extrusion,*data,slot=index)
                        masks[index] = (mask,data[1],data[2])
                        counts = [a+b for a,b in zip(counts, stats)]
                    image,uv,flips = next(iter(masks.values()))
                else:
                    image, counts = inspect_map(context,low,sources,extrusion,source,uv,flips)
                mode = 'RGB'
            modifier = add_normal_preview(low,image,uv,flips,mode)
            group = modifier.node_group
            group["bb_temporary"] = True
            group["bb_image"] = image
            if masks:
                for index, data in masks.items():
                    group[f"bb_mask_{index}"] = data[0]
                split_preview(modifier, masks)
            group["bb_uv"] = uv
            group["bb_flips"] = list(map(int,flips))
            if self.action == 'CHECK':
                if from_draft:
                    group["bb_draft"] = source
                group["bb_counts"] = counts
                self.report({'INFO'}, f"{counts[1]} misses, {counts[2]} back faces, {counts[3]} suspect normals")
            if previous:
                remove_normal_preview(low,previous)
        except Exception as error:
            if modifier:
                remove_normal_preview(low, modifier)
            else:
                for failed in {image, *(data[0] for data in masks.values())}:
                    if failed and not failed.users:
                        bpy.data.images.remove(failed)
            self.report({'WARNING'},str(error))
            return {'CANCELLED'}
        finally:
            for obj in hidden:
                obj.hide_set(True)
        show_review(context, low, sources, self.action == 'DRAFT' or not from_draft)
        return {'FINISHED'}


class UVOverlap(ValueError):
    pass


def check_manual(context, settings, jobs, overlap=True):
    """Check all outputs before creating any files or changing final materials."""
    overwritten, stacked = [], []
    for low, sources, _ in jobs:
        if settings.output_dir:
            path = png_path(settings.output_dir, low.name)
            if path.parent.exists() and not path.parent.is_dir():
                raise ValueError(f"PNG folder is a file: {path.parent}")
            if path.is_dir():
                raise ValueError(f"PNG path is a folder: {path}")
            if path.exists():
                overwritten.append(path.name)
        hidden = [o for o in (low, *sources) if o.hide_get()]
        try:
            for obj in hidden:
                obj.hide_set(False)
            # All slots share a single output in Manual. The preview's
            # material override does not affect the UV coordinates.
            graph = context.evaluated_depsgraph_get()
            for obj in (low, *sources):
                if not obj.visible_get():
                    raise ValueError(f"Enable viewport visibility on {obj.name} and its collection")
                if not obj.evaluated_get(graph).data.polygons:
                    raise ValueError(f"{obj.name} has no evaluated faces")
            check_set_uv(graph, low.name, {low: (sources, None, low.name)}, overlap)
        except UVOverlap:
            stacked.append(low.name)
        finally:
            for obj in hidden:
                obj.hide_set(True)
    warnings = []
    if stacked:
        warnings.append("UV overlap: " + stacked[0] + (f" (+{len(stacked)-1})" if len(stacked)>1 else ""))
    if overwritten:
        warnings.append("Replace " + (overwritten[0] if len(overwritten) == 1 else f"{len(overwritten)} PNG files"))
    return warnings


class BB_OT_bake(bpy.types.Operator):
    bl_idname = "blendbake.bake"
    bl_label = "Bake Normal Map"
    bl_options = {"UNDO"}
    batch: BoolProperty(default=False, options={'SKIP_SAVE'})
    check_only: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        if properties.check_only:
            return "Check meshes, evaluated UVs, overlap and PNG paths without baking"
        return "Check UVs and bake normals. Confirm overlapping UVs or existing PNG files before proceeding"

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def invoke(self, context, event):
        if self.check_only:
            return self.execute(context)
        settings = context.scene.blendbake
        try:
            jobs = bake_jobs(context, settings, self.batch)
            warnings = check_manual(context, settings, jobs)
        except (ValueError, OSError, RuntimeError) as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        if warnings:
            return context.window_manager.invoke_confirm(
                self, event, title="Review before baking", message="\n".join(warnings),
                icon='WARNING', confirm_text="Bake Anyway")
        return self.run_jobs(context, settings, jobs)

    def execute(self, context):
        settings = context.scene.blendbake
        try:
            jobs = bake_jobs(context, settings, self.batch)
            warnings = check_manual(context, settings, jobs, overlap=self.check_only)
        except (ValueError, OSError, RuntimeError) as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        if self.check_only:
            if warnings:
                self.report({'WARNING'}, " / ".join(warnings))
            else:
                self.report({'INFO'}, f"Checked {len(jobs)} low(s). No UV or output issues detected")
            return {'FINISHED'}
        return self.run_jobs(context, settings, jobs)

    def run_jobs(self, context, settings, jobs):
        completed = 0
        try:
            for low, sources, extrusion in jobs:
                hidden = [obj for obj in (low, *sources) if obj.hide_get()]
                try:
                    for obj in hidden:
                        obj.hide_set(False)
                    image, destination = bake(context, low, sources, settings, extrusion)
                    completed += 1
                finally:
                    for obj in hidden:
                        obj.hide_set(True)
                if settings.review.objects and settings.review.objects[0].obj == low:
                    close_review(context.scene)
        except Exception as error:
            if completed:
                self.report({'WARNING'}, f"Stopped at {low.name} after {completed} groups: {error}")
                return {'FINISHED'}
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        message = f"Saved {destination}" if destination else f"Baked {image.name} onto {low.name}"
        self.report({"INFO"}, f"Baked {completed} groups" if self.batch else message)
        return {"FINISHED"}



class BranchKey(NamedTuple):
    path: str
    base: str
    branch: str
    ambiguous: bool


_role_folder = re.compile(r"(?:(.+?)[ _.-]+)?(low(?:[ _-]?poly)?|high(?:[ _-]?poly)?|lp|hp)(?:\.\d{3,})?", re.I)


def branch_owners(context, s, matches):
    """Walk the active layer once, retaining distinct paths for linked objects."""
    owners = {obj: {} for obj in matches}
    labels, folders = {}, {}
    root = context.view_layer.layer_collection

    def visit(node, parents, included):
        if node.exclude:
            return
        col = node.collection
        path = parents + (col.name_full,) if node != root else ()
        included = included or col == s.name_collection
        if included:
            role = _role_folder.fullmatch(col.name) if path else None
            if role:
                prefix, suffix = role.groups()
                # Preserve named pairs like Car_A_Low / Car_A_High independently.
                branch_path = (parents, prefix.casefold() if prefix else "")
                parent = parents[-1] if parents and parents != ("Collection",) else ""
                label = "_".join(part for part in (parent, prefix) if part)
                folder_low = suffix.lower().startswith("l")
            else:
                branch_path = (path, "")
                label = path[-1] if path else ""
                folder_low = None
            if branch_path == (("Collection",), ""):
                label = ""
            identity = repr(branch_path)
            labels.setdefault(identity, label)
            for obj in col.objects:
                if obj in matches:
                    base, is_low = matches[obj]
                    role_key = (identity, base.casefold(), is_low)
                    folders.setdefault(role_key, set()).add(col)
                    conflict = folder_low is not None and is_low != folder_low
                    owners[obj][identity] = (role_key, conflict)
        for child in node.children:
            visit(child, path, included)

    visit(root, (), s.scope != 'COLLECTION')
    unqualified = {}
    for obj, paths in owners.items():
        for path, (role_key, conflict) in paths.items():
            # Two sibling Low folders with duplicate base names cannot be paired safely.
            paths[path] = (labels[path], conflict or len(paths) > 1 or len(folders[role_key]) > 1)
            if not labels[path]:
                unqualified.setdefault(matches[obj][0].casefold(), set()).add(path)
    # Direct scene links and the default Collection usually keep their original filenames.
    for obj, paths in owners.items():
        if len(unqualified.get(matches[obj][0].casefold(), ())) > 1:
            for path, (label, conflict) in paths.items():
                if not label:
                    paths[path] = ("Scene" if path == repr(((), "")) else "Collection", conflict)
    return owners


def scan_names(context, s, extend=False, frozen=False):
    low, high = s.low_suffix.strip(), s.high_suffix.strip()
    if not low or not high or low.casefold() == high.casefold():
        raise ValueError("Choose two different non-empty suffixes")
    pattern = re.compile(r"(.+?)(" + re.escape(low) + "|" + re.escape(high) + r")(?:[._-]\d+)*$", re.I)
    layer = context.view_layer.objects
    if s.scope == 'COLLECTION' and not s.name_collection:
        raise ValueError("Choose a collection")
    if frozen:
        pool = [item.mesh for item in s.matched if item.mesh]
    elif s.scope == 'SCENE':
        pool = layer
    elif s.scope == 'COLLECTION':
        pool = s.name_collection.all_objects
    else:
        pool = list(context.selected_objects)
        if extend and s.match_scope == 'SELECTED':
            pool += [item.mesh for item in s.matched if item.mesh]
    objects = sorted({o for o in pool if o.type == 'MESH' and layer.get(o.name) == o},
                     key=lambda o: o.name.casefold())
    matches = {}
    for obj in objects:
        match = pattern.fullmatch(obj.name)
        if match:
            base, suffix = match.groups()
            matches[obj] = (base, suffix.casefold() == low.casefold())
    owners = None
    if s.matching == 'AUTO' and matches:
        owners = branch_owners(context, s, matches)
    for obj in objects:
        base, is_low = matches.get(obj, ("", False))
        if not base or owners is None:
            yield obj, base, is_low, "", "", False
            continue
        for identity, (label, ambiguous) in owners[obj].items():
            yield obj, base, is_low, label, identity, ambiguous


def match_config(s):
    collection = s.name_collection.name_full if s.scope == 'COLLECTION' and s.name_collection else ""
    return repr((s.scope, collection, s.matching, s.low_suffix, s.high_suffix))


def match_rows(s):
    return [(i.mesh, i.name, i.is_low, i.branch, i.branch_id, i.ambiguous) for i in s.matched]


def ensure_matches(context, s):
    if s.auto_sync and not s.solo:
        sync_names(context)
    elif s.match_config != match_config(s) or list(scan_names(context, s, frozen=True)) != match_rows(s):
        raise ValueError("Names or collections changed. Refresh Match by Name")


def sync_names(context, extend=True):
    s = context.scene.blendbake
    rows = list(scan_names(context, s, extend))
    if rows != match_rows(s):
        s.matched.clear()
        for obj, base, is_low, label, identity, ambiguous in rows:
            item = s.matched.add()
            item.mesh, item.name, item.is_low = obj, base, is_low
            item.branch, item.branch_id, item.ambiguous = label, identity, ambiguous
        if s.workflow == 'NAME' and s.review.objects:
            low, *sources = (item.obj for item in s.review.objects)
            current = next((highs for key, (_, lows, highs) in name_groups(s, context).items()
                            if low in lows and not group_issue(key, lows, highs)), None)
            if current is None or set(current) != set(sources):
                close_review(context.scene)
        redraw_views()
    if s.match_scope != s.scope:
        s.match_scope = s.scope
    if s.match_config != match_config(s):
        s.match_config = match_config(s)


def auto_names():
    context = bpy.context
    if context.scene and context.view_layer and context.mode == 'OBJECT':
        s = context.scene.blendbake
        if s.workflow == 'NAME' and s.auto_sync and not s.solo and context.scene.is_editable:
            try:
                sync_names(context)
            except (ValueError, RuntimeError):
                pass
    return .65


def name_groups(s, context):
    groups = {}
    layer = context.view_layer.objects
    blocked = {(m.branch_id, m.name.casefold()) for m in s.matched if m.ambiguous}
    for item in s.matched:
        obj = item.mesh
        if not item.name or not obj or obj.type != 'MESH' or layer.get(obj.name) != obj:
            continue
        base = item.name.casefold()
        ambiguous = (item.branch_id, base) in blocked
        key = BranchKey(item.branch_id, base, item.branch, ambiguous)
        if not item.branch and not ambiguous:
            key = base
        label = f"{item.branch}_{item.name}" if item.branch else item.name
        group = groups.setdefault(key, (label, [], []))
        group[1 if item.is_low else 2].append(obj)
    return groups


def group_issue(key, lows, highs):
    if isinstance(key, BranchKey) and key.ambiguous:
        return "Ambiguous collection"
    return "Missing low" if not lows else "Missing high" if not highs else ""


def name_target(s, context):
    groups = name_groups(s, context)
    for candidate in (s.focus, context.view_layer.objects.active):
        if not candidate:
            continue
        for key, (_, lows, highs) in groups.items():
            if candidate in lows:
                return candidate, [] if group_issue(key, lows, highs) else highs
            if candidate in highs and not group_issue(key, lows, highs):
                return lows[0], highs
    for key, (_, lows, highs) in groups.items():
        if not group_issue(key, lows, highs):
            return lows[0], highs
    return None, []


_slot_cache = {}


def used_slots(mesh, cached=False):
    if cached and mesh.session_uid in _slot_cache:
        return _slot_cache[mesh.session_uid]
    indices = np.empty(len(mesh.polygons), np.int32)
    mesh.polygons.foreach_get("material_index", indices)
    slots = np.unique(indices).tolist()
    if cached:
        _slot_cache[mesh.session_uid] = slots
    return slots


def output_parts(s, key, base, lows, cached):
    for low in lows:
        for index in used_slots(low.data, cached=cached):
            if s.output_mode == 'MATERIAL':
                mat = low.material_slots[index].material if index < len(low.material_slots) else None
                yield mat or ('new', key), mat.name if mat else base + "_Material", low, index
            elif s.output_mode == 'OBJECT':
                yield low, low.name, low, index
            elif s.output_mode == 'GROUP':
                yield key, base, low, index
            else:
                label = s.atlas_name.strip() or "Atlas"
                yield label, label, low, index


def texture_sets(s, groups, checked=False, target=None):
    # Each part retains its own projection sources, even when materials are shared.
    sets = {}
    skipped = []
    blocked, paths = {}, {}
    wanted = None
    if target is not None:
        for group, (base, lows, highs) in groups.items():
            if target in lows:
                reason = group_issue(group, lows, highs)
                if reason:
                    raise ValueError(f"{base}: {reason}")
                wanted = {key for key, *_ in output_parts(s, group, base, lows, False)}
                break
        if not wanted:
            raise ValueError("Select a valid bake group")
    for group, (base, lows, highs) in groups.items():
        parts = list(output_parts(s, group, base, lows, not checked))
        reason = group_issue(group, lows, highs)
        if checked and not reason:
            for key, label, _, _ in parts:
                filename = bpy.path.clean_name(label).casefold()
                if paths.setdefault(filename, key) != key:
                    raise ValueError(f"Duplicate output name: {label}")
        if wanted is not None:
            parts = [part for part in parts if part[0] in wanted]
            if not parts:
                continue
        if checked and not reason:
            try:
                for low in lows:
                    validate_meshes(low, highs)
                    for obj in (low,*highs):
                        if obj.hide_viewport or (not obj.hide_get() and not obj.visible_get()):
                            raise ValueError(f"Enable viewport visibility on {obj.name}")
                    if not low.material_slots and any(used_slots(low.data)):
                        raise ValueError(f"Invalid material index on {low.name}")
                    if any(abs(abs(k)-1) > 1e-5 for k in low.matrix_world.to_scale()):
                        raise ValueError(f"Apply scale on {low.name}")
            except ValueError as error:
                reason = str(error)
        if reason:
            skipped.append(f"{base}: {reason}")
            for key, *_ in parts:
                blocked[key] = skipped[-1]
            continue
        for key, label, low, index in parts:
            entry = sets.setdefault(key, (label, {}))
            entry[1].setdefault(low, (highs, [], base))[1].append(index)
    if checked and skipped and (not s.skip_invalid or not sets or target is not None):
        raise ValueError(skipped[0])
    if checked:
        for key in sets.keys() & blocked.keys():
            raise ValueError(f"Cannot overwrite a shared map with an incomplete group. {blocked[key]}")
    return sets, skipped


def set_size(s, key):
    if isinstance(key, bpy.types.Material) and key.blendbake_size != 'DEFAULT':
        return int(key.blendbake_size)
    return int(s.size)


def slot_triangles(mesh, indices):
    ids = np.empty(len(mesh.loop_triangles), dtype=np.int32)
    mesh.loop_triangles.foreach_get("material_index", ids)
    return np.isin(ids, indices)


def uv_overlap(coords, occupied):
    """Sample triangle interiors in bounded batches, excluding shared edges."""
    size = len(occupied)
    if not len(coords):
        return False
    pixels = coords.astype(np.float64) * size - .5
    lo = np.maximum(0, np.ceil(pixels.min(axis=1)).astype(np.int32))
    hi = np.minimum(size - 1, np.floor(pixels.max(axis=1)).astype(np.int32))
    width, height = np.maximum(0, hi - lo + 1).T
    a = pixels[:, 0]
    u, v = pixels[:, 1] - a, pixels[:, 2] - a
    det = u[:, 0]*v[:, 1] - u[:, 1]*v[:, 0]
    count = width * height
    count[np.abs(det) < 1e-10] = 0
    ends = np.cumsum(count, dtype=np.int64)
    # Map each candidate texel back to its triangle and local grid position.
    for start in range(0, int(ends[-1]), 131072):
        offset = np.arange(start, min(start + 131072, ends[-1]), dtype=np.int64)
        i = np.searchsorted(ends, offset, side='right')
        offset -= ends[i] - count[i]
        x = lo[i, 0] + offset % width[i]
        y = lo[i, 1] + offset // width[i]
        dx, dy = x - a[i, 0], y - a[i, 1]
        s = (dx*v[i, 1] - dy*v[i, 0]) / det[i]
        t = (dy*u[i, 0] - dx*u[i, 1]) / det[i]
        inside = (s > 1e-6) & (t > 1e-6) & (s + t < 1 - 1e-6)
        # add.at counts collisions even within the same batch.
        np.add.at(occupied, (y[inside], x[inside]), 1)
        if occupied.max() > 1:
            return True
    return False


def check_set_uv(graph, label, parts, overlap):
    size = 512
    occupied = np.zeros((size, size), np.uint32) if overlap else None
    for low, (_, slots, _) in parts.items():
        mesh = low.evaluated_get(graph).data
        if slots is not None:
            counts = np.empty(len(mesh.polygons), np.int32)
            mesh.polygons.foreach_get("loop_total", counts)
            if np.any(counts > 4):
                raise ValueError(f"{low.name}: triangulate low-poly N-gons for tangent space or add a Triangulate modifier")
        layer = mesh.uv_layers.get(low.data.uv_layers.active.name)
        if not layer:
            raise ValueError(f"{low.name}: missing evaluated UV")
        uv = np.empty((len(mesh.loops), 2), np.float32)
        layer.data.foreach_get("uv", uv.ravel())
        triangles = mesh_triangles(mesh, "loops")
        if slots is not None:
            triangles = triangles[slot_triangles(mesh, slots)]
        if not len(triangles):
            raise ValueError(f"{low.name}: no evaluated faces for {label}")
        coords = uv[triangles]
        if not np.isfinite(coords).all() or coords.min() < -1e-5 or coords.max() > 1.00001:
            raise ValueError(f"{low.name}: UVs must be within 0-1")
        edges = coords[:,1:] - coords[:,:1]
        area = edges[:,0,0]*edges[:,1,1] - edges[:,0,1]*edges[:,1,0]
        if not np.any(np.abs(area) > 1e-14):
            raise ValueError(f"{low.name}: degenerate UVs for {label}")
        if overlap:
            for start in range(0, len(coords), 16384):
                if uv_overlap(coords[start:start + 16384], occupied):
                    raise UVOverlap(f"{label}: UV overlap on {low.name}. Repack or disable Check UV Overlap for stacked UVs")


def name_distance(graph, s, low, highs):
    if CAGE in low:
        offsets(low, low.evaluated_get(graph).data)
    if not s.fit_each or CAGE in low:
        return s.extrusion, 0
    target = low.evaluated_get(graph)
    inverse = target.matrix_world.inverted_safe()
    geometry = []
    for src in highs:
        obj = src.evaluated_get(graph)
        geometry.append((mesh_points(obj.data, inverse @ obj.matrix_world), mesh_triangles(obj.data, "vertices")))
    result = fit_cage(target.data, geometry, s.extrusion, s.fit_minimum)
    if result is None:
        raise ValueError(f"{low.name}: cannot fit cage")
    return result[:2]


def render_set(context, s, key, label, parts, distances, flips):
    size = set_size(s, key)
    image = bpy.data.images.new(label + "_Normal", width=size, height=size, alpha=False, is_data=True)
    try:
        pixels = np.empty((size,size,4), dtype=np.float32)
        pixels[:] = (.5,.5,0 if flips[2] else 1,1)
        covered = np.zeros((size,size), bool)
        samples = {"OFF":1, "ADAPTIVE":0, "2":2, "4":4, "8":8}[s.aa]
        for low, (highs, slots, _) in parts.items():
            if not adaptive_bake(context, low, highs, image, low.data.uv_layers.active.name,
                                 flips, distances[low], samples, slots, (pixels, covered)):
                raise ValueError("Bake by Name requires the Fast library on Windows x64")
        pad_islands(pixels, covered, size//128)
        image.pixels.foreach_set(pixels.ravel())
        image.update()
        if s.output_dir:
            export_png(image, s.output_dir, label)
        else:
            image.pack()
        return image
    except Exception:
        bpy.data.images.remove(image)
        raise


def assign_sets(sets, images, flips):
    # Plan all slot changes before modifying any shared mesh or material.
    jobs, users, old_images = {}, {}, set()
    for key, (_, parts) in sets.items():
        # Empty UV Map node names resolve each mesh's active render UV.
        use_render_uv = (len({o.data.uv_layers.active.name for o in parts}) > 1 and
                         all(o.data.uv_layers.active.active_render for o in parts))
        for low, (_, slots, base) in parts.items():
            for i in slots:
                original = low.material_slots[i].material if i < len(low.material_slots) else None
                uv = "" if use_render_uv else low.data.uv_layers.active.name
                token = (original or base, key, uv)
                jobs[low, i] = token
                if original:
                    users.setdefault(original, set()).add(token)
    external = {slot.material for obj in bpy.data.objects for i, slot in enumerate(obj.material_slots)
                if (obj,i) not in jobs and slot.material in users}
    prepared = {}
    for token in dict.fromkeys(jobs.values()):
        original, key, uv = token
        if isinstance(original, str):
            mat = bpy.data.materials.new(original + "_Material")
        elif original in external or len(users[original]) > 1 or not original.is_editable:
            mat = original.copy()
        else:
            mat = original
        mat.use_nodes = True
        old_images.update(n.image for n in mat.node_tree.nodes if n.get(TAG) == "image" and n.image)
        attach_normal(mat, images[key], uv, flips)
        prepared[token] = mat
    for (low, i), token in jobs.items():
        if low.data.users > 1 and (not low.material_slots or low.material_slots[i].material != prepared[token]):
            low.data = low.data.copy()
        if not low.material_slots:
            low.data.materials.append(prepared[token])
        else:
            low.material_slots[i].material = prepared[token]
    for image in old_images:
        if not image.users and image.get("bb_named"):
            bpy.data.images.remove(image)


def projection_stamp(graph, obj, is_low, cache):
    """Fingerprint the evaluated inputs actually consumed by the Fast projector."""
    key = (obj, is_low)
    if key in cache:
        return cache[key]
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.data
    digest = hashlib.blake2b(digest_size=24)
    digest.update(obj.name_full.encode())
    digest.update(np.ascontiguousarray(evaluated.matrix_world, dtype=np.float32))
    digest.update(np.array([len(mesh.vertices), len(mesh.loops), len(mesh.polygons)], np.int64))
    points = np.empty((len(mesh.vertices), 3), np.float32)
    mesh.vertices.foreach_get("co", points.ravel())
    digest.update(points)
    digest.update(mesh_triangles(mesh, 'vertices'))
    digest.update(mesh_triangles(mesh, 'loops'))
    digest.update(corner_vectors(mesh))
    if is_low:
        mesh.vertices.foreach_get("normal", points.ravel())
        digest.update(points)
        name = obj.data.uv_layers.active.name
        uv = mesh.uv_layers.get(name)
        if not uv:
            raise ValueError(f"{obj.name}: missing evaluated UV layer")
        coords = np.empty((len(mesh.loops), 2), np.float32)
        uv.data.foreach_get("uv", coords.ravel())
        digest.update(coords)
        indices = np.empty(len(mesh.loop_triangles), np.int32)
        mesh.loop_triangles.foreach_get("material_index", indices)
        digest.update(indices)
        if CAGE in obj:
            digest.update(offsets(obj, mesh))
        digest.update(name.encode())
    cache[key] = digest.digest()
    return cache[key]


def set_stamp(graph, s, key, label, parts, cache):
    settings = (s.output_mode, label, set_size(s, key), s.aa, s.flip_x, s.flip_y, s.flip_z,
                s.extrusion, s.fit_each, s.fit_minimum, s.assign_maps, s.check_overlap)
    digest = hashlib.blake2b(repr(settings).encode(), digest_size=24)
    for low, (highs, slots, branch) in parts.items():
        digest.update(repr((branch, slots, len(highs))).encode())
        digest.update(projection_stamp(graph, low, True, cache))
        for high in highs:
            digest.update(projection_stamp(graph, high, False, cache))
    return digest.hexdigest()


def file_stamp(s, label):
    if not s.output_dir:
        return "packed"
    path = png_path(s.output_dir, label)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ""
    return repr((str(path), stat.st_size, stat.st_mtime_ns))


def current_output(s, label, parts, images):
    if not images:
        return False
    disk = file_stamp(s, label)
    if not disk:
        return False
    available = {im for im in images if im.packed_file and im.get("bb_file") == disk}
    if not available:
        return False
    if s.assign_maps:
        for low, (_, slots, _) in parts.items():
            for index in slots:
                if index >= len(low.material_slots):
                    return False
                image, uv, flips = baked_normal(low, index)
                if (image not in available or uv != low.data.uv_layers.active.name or
                        flips != (s.flip_x, s.flip_y, s.flip_z)):
                    return False
    return True


def bake_named(context, s, check_only=False, target=None, changed_only=False):
    ensure_matches(context, s)
    groups = name_groups(s, context)
    sets, skipped = texture_sets(s, groups, True, target)
    if not sets:
        raise ValueError("Match low and high objects by name first")
    lows = {low for _, parts in sets.values() for low in parts}
    objects = lows | {obj for _, parts in sets.values() for high, _, _ in parts.values() for obj in high}
    hidden = [obj for obj in objects if obj.hide_get()]
    previews = {low:normal_preview(low) for low in lows if normal_preview(low)}
    visible = [p for p in previews.values() if p.show_viewport]
    distances, images = {}, {}
    outside = 0
    wm = context.window_manager
    wm.progress_begin(0, len(sets))
    try:
        for obj in hidden:
            obj.hide_set(False)
        for modifier in visible:
            modifier.show_viewport = False
        graph = context.evaluated_depsgraph_get()
        for obj in objects:
            if not obj.visible_get():
                raise ValueError(f"Enable viewport visibility on {obj.name} and its collection")
        if not check_only:
            cache = {}
            stamps = {k: set_stamp(graph, s, k, label, parts, cache)
                      for k, (label, parts) in sets.items()}
            if changed_only:
                previous = {}
                for image in bpy.data.images:
                    if image.get("bb_input"):
                        previous.setdefault(image["bb_input"], []).append(image)
                sets = {k: entry for k, entry in sets.items()
                        if not current_output(s, *entry, previous.get(stamps[k]))}
                if not sets:
                    return 0, len(skipped), 0
                lows = {low for _, parts in sets.values() for low in parts}
        for label, parts in sets.values():
            check_set_uv(graph, label, parts, s.check_overlap)
            for low, (highs, _, _) in parts.items():
                if low not in distances:
                    distances[low], count = name_distance(graph, s, low, highs)
                    outside += count
        if not check_only:
            flips = s.flip_x, s.flip_y, s.flip_z
            for key, (label, parts) in sets.items():
                images[key] = render_set(context, s, key, label, parts, distances, flips)
                images[key]["bb_named"] = True
                wm.progress_update(len(images))
            if s.assign_maps:
                assign_sets(sets, images, flips)
            else:
                for image in images.values():
                    image.use_fake_user = True
            for key, image in images.items():
                image["bb_input"] = stamps[key]
                image["bb_file"] = file_stamp(s, sets[key][0])
    except Exception:
        for image in images.values():
            if not image.users:
                bpy.data.images.remove(image)
        raise
    finally:
        for modifier in visible:
            modifier.show_viewport = True
        for obj in hidden:
            obj.hide_set(True)
        wm.progress_end()
    if not check_only and s.assign_maps:
        for low, modifier in previews.items():
            if low in lows:
                remove_normal_preview(low, modifier)
    if not check_only and s.review.objects and s.review.objects[0].obj in lows:
        close_review(context.scene)
    return len(sets), len(skipped), outside


class BB_OT_named(bpy.types.Operator):
    bl_idname = "blendbake.named"
    bl_label = "Bake by Name"
    bl_options = {'UNDO'}
    action: EnumProperty(items=[('MATCH','Match by Name','Refresh from scope'),('CHECK','Check Sets','Check groups and UVs'),
        ('BAKE','Bake All','Bake all texture sets using Fast projection'),('FOCUS','Inspect','Show this low in Cage and Preview'),
        ('GROUP','Bake Group','Bake the inspected group, including all parts of any shared output'),
        ('CHANGED','Rebake Changed','Rebuild missing maps and outputs affected by mesh, UV, cage or bake setting changes'),
        ('SELECT','Select','Select the meshes in this group')])
    index: IntProperty(default=0)
    mesh_uid: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return bpy.ops.blendbake.named.get_rna_type().properties['action'].enum_items[properties.action].description

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        s = context.scene.blendbake
        try:
            if self.action == 'MATCH':
                close_review(context.scene)
                sync_names(context, False)
                s.focus = None
            elif self.action in {'FOCUS', 'SELECT', 'GROUP'}:
                if self.mesh_uid:
                    low = next((m.mesh for m in s.matched if m.mesh and
                                str(m.mesh.session_uid) == self.mesh_uid), None)
                elif self.action == 'GROUP' and not self.properties.is_property_set('index'):
                    low = name_target(s, context)[0]
                else:
                    low = s.matched[self.index].mesh
                if not low:
                    raise ValueError("Choose a matched low first")
                if self.action == 'GROUP':
                    count, _, outside = bake_named(context, s, target=low)
                    self.report({'WARNING' if outside else 'INFO'},
                                f"Baked {count} maps for {low.name}, {outside} outside samples")
                    return {'FINISHED'}
                ensure_matches(context, s)
                members = next(({*ls, *hs} for k, (_,ls,hs) in name_groups(s, context).items()
                                if low in ls and not group_issue(k, ls, hs)), None)
                if not members:
                    raise ValueError("Group changed. Check the matched meshes")
                s.focus = low
                if self.action == 'SELECT':
                    for obj in context.view_layer.objects:
                        if obj in members:
                            obj.hide_set(False)
                        obj.select_set(obj in members)
                    context.view_layer.objects.active = low
            else:
                count, skipped, outside = bake_named(context, s, self.action == 'CHECK',
                                                     changed_only=self.action == 'CHANGED')
                if not count and self.action == 'CHANGED':
                    self.report({'WARNING' if skipped else 'INFO'}, f"No maps changed, {skipped} groups skipped")
                    return {'FINISHED'}
                verb = "Checked" if self.action == 'CHECK' else "Baked"
                self.report({'WARNING' if skipped or outside else 'INFO'},
                            f"{verb} {count} maps, {skipped} groups skipped, {outside} outside samples")
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class BB_PT_panel(bpy.types.Panel):
    bl_label = NAME
    bl_idname = "BB_PT_blendbake"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = NAME

    def draw(self, context):
        layout = self.layout
        settings = context.scene.blendbake
        compact = context.region.width < 350 * context.preferences.system.ui_scale

        def section(key, label, icon, closed=False):
            header, body = layout.panel("BB_PT_" + key, default_closed=closed)
            header.label(text=label, icon=icon)
            return body

        body = section("meshes", "Meshes", 'OUTLINER_OB_MESH')
        selected = selected_meshes(context) if body and settings.workflow == 'MANUAL' and context.mode == 'OBJECT' else None
        low, sources = targets(context, selected)
        adaptive = bool(low and CAGE in low)
        ready = bool(low and sources)
        review = normal_preview(low) if low else None
        if body:
            body.row(align=True).prop(settings, "workflow", expand=True)
            if settings.workflow == 'NAME':
                self.draw_names(body, context, settings, low, sources)
            else:
                self.draw_meshes(body, context, settings, low, sources, compact, selected)
        if settings.solo:
            layout.operator("blendbake.manage", text="Exit Solo", depress=True).action = 'SOLO'

        body = section("cage", "Adaptive Cage" if adaptive else "Cage", 'MOD_WIREFRAME')
        if body:
            if settings.workflow == 'NAME':
                body.prop(settings, "fit_each")
            self.draw_cage(body, settings, low, adaptive, ready)

        body = section("bake", "Bake", 'RENDER_STILL')
        if body:
            if settings.workflow == 'NAME':
                self.draw_sets(body, context, settings, ready)
            else:
                self.draw_bake(body, settings, adaptive, ready, compact)

        body = section("preview", "Normal Preview", 'MATERIAL')
        if body:
            self.draw_preview(body, context, low, sources, review)

        if settings.workflow == "NAME":
            return
        count = len(settings.groups)
        body = section("groups", f"Bake Groups ({count})", 'OUTLINER_COLLECTION', True)
        if body:
            self.draw_groups(body, settings)

    @staticmethod
    def draw_names(body, context, s, low, sources):
        body.prop(s, "scope")
        if not s.low_suffix.strip() or not s.high_suffix.strip() or s.low_suffix.strip().casefold() == s.high_suffix.strip().casefold():
            body.label(text="Set two different suffixes", icon='ERROR')
        if s.scope == 'COLLECTION':
            body.prop(s, "name_collection", text="")
        body.prop(s, "matching")
        row = body.row(align=True)
        row.prop(s, "low_suffix")
        row.prop(s, "high_suffix")
        row = body.row(align=True)
        row.prop(s, "auto_sync", toggle=True)
        row.operator("blendbake.named", text="Match by Name", icon='FILE_REFRESH').action = 'MATCH'
        if s.match_config != match_config(s) and s.matched:
            body.label(text="Refresh Match by Name", icon='INFO')
            return
        groups = name_groups(s, context)
        ignored = sum(not item.name for item in s.matched)
        if ignored:
            body.label(text=f"{ignored} unmatched", icon='INFO')
        if not groups:
            body.label(text="Match meshes by suffix", icon='INFO')
            return
        body.prop(s, "show_matches", text=f"Groups ({len(groups)})", emboss=False,
                  icon='TRIA_DOWN' if s.show_matches else 'TRIA_RIGHT')
        for key, (base, lows, highs) in groups.items():
            row = body.row(align=True)
            issue = group_issue(key, lows, highs)
            if not issue and any(not o.data.uv_layers.active for o in lows):
                issue = "Missing UV"
            if isinstance(key, BranchKey) and key.branch:
                base = key.branch + " / " + base[len(key.branch)+1:]
            if issue:
                row.label(text=f"{issue} · {base}", icon='ERROR')
            else:
                button = row.operator("blendbake.named", text=f"{base}   {len(lows)}L  {len(highs)}H",
                                      depress=low in lows)
                button.mesh_uid, button.action = str(lows[0].session_uid), 'FOCUS'
                button = row.operator("blendbake.named", text="", icon='RESTRICT_SELECT_OFF')
                button.mesh_uid, button.action = str(lows[0].session_uid), 'SELECT'
            if s.show_matches:
                for obj in lows:
                    if issue:
                        body.label(text=obj.name, icon='MESH_DATA')
                        continue
                    button = body.operator("blendbake.named", text=obj.name, icon='MESH_DATA', depress=obj==low)
                    button.mesh_uid, button.action = str(obj.session_uid), 'FOCUS'
                for obj in highs:
                    body.label(text=obj.name, icon='MOD_SUBSURF')
        if low:
            body.label(text=f"Inspect: {low.name}")
            row = body.row(align=True)
            for role, items in (('LOW',[low]),('HIGH',sources)):
                hide = any(not obj.hide_get() for obj in items)
                row.operator("blendbake.visibility", text=("Hide " if hide else "Show ")+role.title()).role = role
            if not s.solo:
                body.operator("blendbake.manage", text="Solo Group").action = 'SOLO'

    @staticmethod
    def draw_sets(body, context, s, ready):
        body.prop(s, "output_mode")
        if s.output_mode == 'SINGLE':
            body.prop(s, "atlas_name")
        groups = name_groups(s, context) if s.match_config == match_config(s) else {}
        sets, skipped = texture_sets(s, groups)
        body.row(align=True).prop(s, "size", expand=True)
        col = body.column(align=True)
        for key, (label, parts) in sets.items():
            row = col.row(align=True)
            row.label(text=f"{label} ({len(parts)})", icon='IMAGE_DATA')
            if isinstance(key, bpy.types.Material):
                row.prop(key, "blendbake_size", text="")
        body.prop(s, "aa", text="Fast AA")
        if s.bake_device != 'FAST':
            body.label(text="Name batches use Fast", icon='INFO')
        row = body.row(align=True)
        row.label(text="Flip")
        for key in ("flip_x","flip_y","flip_z"):
            row.prop(s, key, toggle=True)
        body.prop(s, "output_dir", text="PNG")
        col = body.column(align=True)
        col.prop(s, "check_overlap")
        col.prop(s, "skip_invalid")
        col.prop(s, "assign_maps")
        row = body.row(align=True)
        row.operator("blendbake.named", text="Check Sets").action = 'CHECK'
        draft = row.row()
        draft.enabled = ready
        draft.operator("blendbake.review", text="Quick Bake").action = 'DRAFT'
        low = name_target(s, context)[0]
        focused = next((ls for _, ls, _ in groups.values() if low in ls), [])
        if any(set(parts).intersection(focused) and set(parts).difference(focused)
               for _, parts in sets.values()):
            body.label(text="Bake Group includes shared maps", icon='INFO')
        row = body.row(align=True)
        group = row.row(align=True)
        group.enabled = bool(ready and focused)
        button = group.operator("blendbake.named", text="Bake Group")
        button.action = 'GROUP'
        if low:
            button.mesh_uid = str(low.session_uid)
        changed = row.row(align=True)
        changed.enabled = bool(sets)
        changed.operator("blendbake.named", text="Rebake Changed").action = 'CHANGED'
        row = body.row()
        row.enabled = bool(sets)
        row.scale_y = 1.4
        label = "Bake All Valid" if s.skip_invalid else "Bake All"
        label += " (1 map)" if len(sets) == 1 else f" ({len(sets)} maps)"
        row.operator("blendbake.named", text=label, icon='RENDER_STILL').action = 'BAKE'

    @staticmethod
    def draw_meshes(layout, context, settings, low, sources, compact, selected):
        candidate, highs = selection_pair(context, selected) if selected is not None else (None, [])
        label = "Set Pair"
        if candidate and highs:
            limit = 12 if compact else 20
            name = candidate.name
            if len(name) > limit:
                name = name[:limit-1] + "…"
            label += f"   ({name} + {len(highs)} High)"
        row = layout.row()
        row.scale_y = 1.25
        row.operator("blendbake.set_pair", text=label, icon='LINKED')
        row = layout.row(align=True)
        row.scale_y = 1.15
        row.operator("blendbake.set_low", text="Set Low", icon='EYEDROPPER')
        row.operator("blendbake.add_selected_high", text="Add High" if compact else "Add Selected High", icon='ADD')
        row = layout.row(align=True)
        row.prop(settings, "low_target", text="Low")
        mesh_buttons(row, settings.low_target, -1)
        if settings.high_sources:
            row = layout.row(align=True)
            row.prop(settings, "show_sources", text=f"High ({len(settings.high_sources)})",
                     icon='TRIA_DOWN' if settings.show_sources else 'TRIA_RIGHT', emboss=False)
            row.operator("blendbake.source_slot", text="Clear Highs").clear = True
            if settings.show_sources:
                for index, item in enumerate(settings.high_sources):
                    row = layout.row(align=True)
                    row.prop(item, "mesh", text="")
                    mesh_buttons(row, item.mesh, index)
                    row.operator("blendbake.source_slot", text="", icon='X').index = index
        row = layout.row(align=True)
        row.operator("blendbake.source_slot", text="Slot", icon='ADD').manual = True
        row.prop(settings, "show_collection", text="Collection", toggle=True, icon='OUTLINER_COLLECTION')
        if settings.show_collection:
            layout.prop(settings, "source_collection", text="")
            layout.operator("blendbake.source_slot", text="Add Collection", icon='ADD').collection = True
        row = layout.row(align=True)
        for role, objects in (('LOW', [low] if low else []), ('HIGH', sources)):
            cell = row.row(align=True)
            cell.enabled = bool(objects)
            hidden = bool(objects) and all(obj.hide_get() for obj in objects)
            label = ("Show " if hidden else "Hide ") + role.title()
            cell.operator("blendbake.visibility", text=label, icon='HIDE_ON' if hidden else 'HIDE_OFF').role = role
        if context.mode != 'OBJECT':
            layout.label(text="Switch to Object Mode", icon='INFO')
        elif not low and (settings.low_target or settings.high_sources):
            layout.label(text="Set Low in this view layer", icon='ERROR')
        elif not low:
            layout.label(text="Select Low, then Shift-select High", icon='INFO')
        elif not low.data.uv_layers.active:
            layout.label(text="Low has no UV map", icon='ERROR')
        elif settings.high_sources and len(sources) != len(settings.high_sources):
            layout.label(text="Missing or duplicate highs", icon='ERROR')
        elif not sources:
            tip = "Select meshes and add highs" if settings.use_source_list else "Shift-select high meshes"
            layout.label(text=tip, icon='INFO')
        elif not settings.high_sources:
            layout.label(text=f"Low: {low.name}  /  High: {len(sources)}", icon='RESTRICT_SELECT_OFF')

    @staticmethod
    def draw_groups(box, settings):
        row = box.row(align=True)
        if not settings.solo:
            row.operator("blendbake.manage", text="Solo Group").action = 'SOLO'
        row.operator("blendbake.manage", text="Select All").action = 'ALL'
        box.operator("blendbake.manage", text="New Group", icon='ADD').action = 'NEW'
        if settings.bound_low and settings.bound_low == settings.low_target:
            box.label(text="Auto-update: " + settings.bound_low.name)
        box.operator("blendbake.group", text="Match Selected by Name").action = 'MATCH'
        box.operator("blendbake.group", text="Save / Update Group").action = 'SAVE'
        for index, group in enumerate(settings.groups):
            row = box.row(align=True)
            name = group.low_target.name if group.low_target else "Missing low"
            load = row.operator("blendbake.group", text=f"{name} ({len(group.high_sources)})", icon='IMPORT')
            load.action, load.index = 'LOAD', index
            remove = row.operator("blendbake.group", text="", icon='X')
            remove.action, remove.index = 'REMOVE', index
        if settings.groups:
            box.operator("blendbake.bake", text="Bake All Groups", icon='RENDER_STILL').batch = True

    @staticmethod
    def draw_cage(layout, settings, low, adaptive, ready):
        box = layout.column(align=True)
        if not adaptive:
            row = box.split(factor=0.63, align=True)
            row.prop(settings, "extrusion", text="Extrusion")
            row.operator("blendbake.auto_fit_cage", text="Auto Fit")
            if ready and settings.workflow == 'MANUAL' and settings.check_distance:
                box.label(text="Check extrusion or use Auto Fit", icon='INFO')
        row = box.row(align=True)
        row.prop(settings, "preview_cage", text="Show Cage", toggle=True, icon='MOD_WIREFRAME')
        row.prop(settings, "preview_bake_errors", text="Bake Errors", toggle=True, icon='ERROR')
        if settings.preview_bake_errors and ready:
            box.label(text="Red: Miss / Orange: Back face")
        if settings.preview_cage:
            layout.prop(settings, "highlight_outside")
            layout.prop(settings, "cage_style", expand=True)
            if settings.cage_style == 'SURFACE':
                layout.prop(settings, "transparency", slider=True)
        if not adaptive:
            layout.prop(settings, "show_fit", text="Advanced Fit", emboss=False,
                        icon='TRIA_DOWN' if settings.show_fit else 'TRIA_RIGHT')
            if not settings.show_fit:
                return
        box = layout.column(align=True)
        if not adaptive:
            box.operator("blendbake.adaptive", text="Create Adaptive Cage").action = 'CREATE'
        box.prop(settings, "fit_minimum")
        box.operator("blendbake.adaptive", text="Smart Auto Fit", icon='MOD_SHRINKWRAP').action = 'FIT'
        if adaptive:
            box.label(text=f"Adaptive Cage · {len(low[CAGE])} vertices")
            box.label(text="Auto CPU")
            box.prop(settings, "radius")
            box.prop(settings, "strength")
            box.operator("blendbake.cage_brush", icon='BRUSH_DATA')
            row = box.row(align=True)
            row.operator("blendbake.adaptive", text="Smooth").action = 'SMOOTH'
            row.operator("blendbake.adaptive", text="Restore Fit").action = 'RESTORE'
            box.operator("blendbake.adaptive", text="Return to Uniform Cage").action = 'RESET'

    @staticmethod
    def draw_bake(layout, settings, adaptive, ready, compact):
        col = layout.column(align=True)
        col.row(align=True).prop(settings, "size", expand=True)
        device = col.row()
        device.enabled = not adaptive or bool(settings.groups)
        device.prop(settings, "bake_device", text="Engine")
        if settings.bake_device == 'FAST' or adaptive:
            col.prop(settings, "aa", text="AA" if compact else "Anti-Aliasing")
        row = col.row(align=True)
        row.label(text="Flip")
        for key in ("flip_x", "flip_y", "flip_z"):
            row.prop(settings, key, toggle=True)
        layout.prop(settings, "output_dir", text="PNG" if compact else "PNG Folder")
        row = layout.split(factor=.35, align=True)
        row.enabled = ready
        row.row(align=True).prop(settings, "draft_size", expand=True)
        actions = row.split(factor=.4, align=True)
        actions.operator("blendbake.bake", text="Check").check_only = True
        actions.operator("blendbake.review", text="Quick Bake").action = 'DRAFT'
        row = layout.row()
        row.enabled = ready
        row.scale_y = 1.45
        row.operator("blendbake.bake", text="Bake Normal Map", icon='RENDER_STILL')

    @staticmethod
    def draw_preview(layout, context, low, sources, review):
        box = layout.column(align=True)
        preview_row = box.row(align=True)
        preview_row.enabled = bool(low and low.is_editable)
        current = preview_mode(review) if not temporary_preview(review) else None
        for mode, label, icon in (('SHADED', 'Shaded', 'MATERIAL'), ('RGB', 'RGB Map', 'TEXTURE')):
            preview_row.operator("blendbake.normal_preview", text=label, icon=icon,
                                 depress=current == mode).mode = mode
        row = box.row(align=True)
        row.enabled = bool(low and sources)
        checking = temporary_preview(review) and preview_mode(review)=='RGB'
        if not checking:
            row.operator("blendbake.review",text="Check Bake").action = 'CHECK'
        if temporary_preview(review):
            s = context.scene.blendbake
            if s.review.objects and s.review.signature != review_key(s, low, sources):
                box.label(text="Inputs changed · Bake again", icon='ERROR')
            if checking:
                counts = review.node_group["bb_counts"]
                if review.node_group.get("bb_draft"):
                    box.operator("blendbake.review",text="Back to Draft").action = 'BACK'
                box.label(text=f"UV samples: {sum(counts):,}")
                box.label(text=f"Red / Miss: {counts[1]:,}")
                box.label(text=f"Orange / Back face: {counts[2]:,}")
                box.label(text=f"Purple / Normal: {counts[3]:,}")
            else:
                box.label(text="Draft preview / no PNG")
            if any(o.visible_get() for o in sources):
                box.operator("blendbake.visibility",text="Hide High",icon='HIDE_ON').role = 'HIGH'
            box.operator("blendbake.review",text="Close Review",icon='X').action = 'CLOSE'
        elif context.scene.blendbake.review.objects:
            box.operator("blendbake.review",text="Close Review",icon='X').action = 'CLOSE'
        if preview_mode(review) == 'SHADED':
            draw_shading(layout, low, context)


def refresh(prefs, context):
    if BB_PT_panel.is_registered:
        bpy.utils.unregister_class(BB_PT_panel)
    if prefs is None or prefs.show_panel:
        BB_PT_panel.bl_category = (prefs.category.strip() if prefs else "") or NAME
        bpy.utils.register_class(BB_PT_panel)


def uninstall_extension():
    _, repo_name, package = __package__.split(".", 2)
    repo = next(r for r in bpy.context.preferences.extensions.repos if r.module == repo_name)
    return bpy.ops.extensions.package_uninstall(repo_directory=repo.directory, pkg_id=package)


def finish_uninstall():
    uninstall_extension()


class BB_OT_uninstall(bpy.types.Operator):
    bl_idname = "preferences.blendbake_uninstall"
    bl_label = "Uninstall BlendBake"

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        # Removing this operator while Blender is still reporting it can crash 5.0.
        if not bpy.app.timers.is_registered(finish_uninstall):
            bpy.app.timers.register(finish_uninstall, first_interval=0.0)
        return {'FINISHED'}


class BB_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    show_panel: BoolProperty(name="Show sidebar Panel", default=True, update=refresh)
    category: StringProperty(name="Category", default=NAME, update=refresh)

    def draw(self, context):
        self.layout.prop(self, "show_panel")
        self.layout.prop(self, "category")
        self.layout.operator("preferences.blendbake_uninstall", text="Uninstall")


classes = (BB_Member, BB_OT_named, BB_Shading, BB_OT_finish, BB_State, BB_Review, BB_OT_adaptive, BB_OT_brush, BB_OT_manage, BB_HighSource, BB_Group, BB_Settings, BB_OT_set_pair, BB_OT_set_low, BB_OT_add_selected_high, BB_OT_source_slot, BB_OT_visibility,
           BB_OT_auto_fit_cage, BB_OT_normal_preview, BB_OT_group, BB_OT_review, BB_OT_bake, BB_OT_uninstall, BB_Preferences)


def register():
    global _draw_handle
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.blendbake_shading = PointerProperty(type=BB_Shading)
    bpy.types.Scene.blendbake = PointerProperty(type=BB_Settings)
    bpy.types.Material.blendbake_size = EnumProperty(name="Texture Size",items=[
        ('DEFAULT','Auto','Use batch resolution'), ('2048','2K','2048 square'), ('4096','4K','4096 square')])
    bpy.app.timers.register(auto_names, first_interval=.65, persistent=True)
    addon = bpy.context.preferences.addons.get(__package__)
    refresh(addon.preferences if addon else None, bpy.context)
    subscribe_selection()
    bpy.app.handlers.load_post.append(reset_selection)
    observe_selection()
    bpy.app.handlers.depsgraph_update_post.append(invalidate_cage)
    if not bpy.app.background:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(draw_overlays, (), 'WINDOW', 'POST_VIEW')


def unregister():
    global _draw_handle
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
        _draw_handle = None
    bpy.app.handlers.depsgraph_update_post.remove(invalidate_cage)
    for scene in bpy.data.scenes:
        if scene.is_editable:
            close_review(scene)
    _mesh_revisions.clear()
    _cage_cache.clear()
    _projection_cache.clear()
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and obj.is_editable:
            for modifier in list(obj.modifiers):
                if modifier.type == 'NODES' and modifier.node_group and modifier.node_group.get(TAG) == "normal_preview":
                    remove_normal_preview(obj, modifier)
    redraw_views()
    bpy.msgbus.clear_by_owner(_selection_owner)
    bpy.app.handlers.load_post.remove(reset_selection)
    _slot_cache.clear()
    _first_mesh.clear()
    if BB_PT_panel.is_registered:
        bpy.utils.unregister_class(BB_PT_panel)
    for scene in bpy.data.scenes:
        if scene.blendbake.solo:
            restore_solo(scene)
    if bpy.app.timers.is_registered(auto_names):
        bpy.app.timers.unregister(auto_names)
    if bpy.app.timers.is_registered(finish_uninstall):
        bpy.app.timers.unregister(finish_uninstall)
    del bpy.types.Material.blendbake_size
    del bpy.types.Object.blendbake_shading
    del bpy.types.Scene.blendbake
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


