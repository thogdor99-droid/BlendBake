"""Run the installed ZIP in a disposable Blender 5.0 profile."""
import importlib
import json
import os
from pathlib import Path
import random
import time

import bpy

ctx = bpy.context
root = Path(os.environ['BLENDER_USER_RESOURCES'])
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert root in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(
    filepath=os.environ['BB_ZIP'], repo=repo.module, enable_on_install=True) == {'FINISHED'}
m = importlib.import_module('bl_ext.user_default.blendbake')
op = bpy.ops.blendbake
results = []
start = time.perf_counter()


def check(case, value, expected=True):
    results.append(dict(case=case, build=bpy.app.version_string, observed=value, expected=expected,
                        passed=value == expected, elapsed=time.perf_counter() - start))
    (root / 'results.json').write_text(json.dumps(results, indent=2))
    assert value == expected, results[-1]


def select(*objects):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objects:
        obj.select_set(True)
    ctx.view_layer.objects.active = objects[-1] if objects else None
    # Background execution has no UI event loop to deliver the active-object notification.
    m.observe_selection()


def pair(s):
    return s.low_target, {slot.mesh for slot in s.high_sources}, len(s.high_sources)


def plane(name, side=0):
    bpy.ops.mesh.primitive_plane_add()
    obj = ctx.object
    obj.name = name
    if side:
        for v in obj.data.vertices:
            v.co.x = .5 * (v.co.x + side)
            v.co.z = .2 - .3 * side * (v.co.x - .5 * side)
        obj.data.update()
    return obj


def run():
    s = ctx.scene.blendbake
    s.output_dir = str(root / 'output')
    s.extrusion = .5
    s.size = '2048'
    old = ctx.object
    low, left, right = plane('Panel'), plane('Ridges', -1), plane('Bolts', 1)
    select()
    select(old, left)
    check('two meshes without history', op.set_pair() == {'FINISHED'} and pair(s) == (old, {left}, 1))
    assert op.group(action='SAVE') == {'FINISHED'}
    original = pair(s)
    for title, objects in [('empty', ()), ('only one mesh', (right,)), ('unordered', (old, low, right))]:
        select()
        select(*objects)
        check('refuse ' + title, op.set_pair() == {'CANCELLED'} and pair(s) == original and s.bound_low == old)
    select(old)
    select(old, right)
    ctx.view_layer.objects.active = None
    check('no active mesh', op.set_pair() == {'CANCELLED'} and pair(s) == original)
    select(old)
    select(old, right)
    check('same low, new source', op.set_pair() == {'FINISHED'} and pair(s) == (old, {right}, 1))
    s.extrusion = .6
    check('saved group detached', s.bound_low is None and pair(s.groups[0]) == original
          and s.groups[0].extrusion == .5)
    assert op.group(action='LOAD', index=0) == {'FINISHED'}
    select(low)
    select(low, left)
    select(low, left, ctx.scene.camera, right)
    check('staged selection preserves saved pair', pair(s) == original and s.bound_low == old)
    selected = set(ctx.selected_objects)
    with ctx.temp_override(selected_objects=[]):
        assert op.set_pair() == {'FINISHED'}
    current = (low, {left, right}, 2)
    check('replace pinned from view layer', pair(s) == current and pair(s.groups[0]) == original)
    check('selection and inputs preserved', set(ctx.selected_objects) == selected and ctx.object == right
          and not low.material_slots and not Path(s.output_dir).exists() and s.extrusion == .5)
    assert op.manage(action='SOLO') == {'FINISHED'}
    check('solo working pair', old.hide_get() and not any(obj.hide_get() for obj in (low, left, right)))
    assert op.manage(action='SOLO') == {'FINISHED'}
    check('restore solo', not old.hide_get() and set(ctx.selected_objects) == selected and pair(s) == current)
    select()
    assert op.visibility(role='HIGH') == {'FINISHED'}
    check('deselect and hide', left.hide_get() and right.hide_get() and pair(s) == current)
    assert op.review(action='DRAFT') == {'FINISHED'}
    assert op.review(action='CLOSE') == {'FINISHED'}
    check('draft leaves material and PNG untouched', not low.material_slots and not Path(s.output_dir).exists())
    assert op.bake() == {'FINISHED'}
    img = m.baked_texture(low)[0]
    w, h = img.size
    reds = [img.pixels[4 * (w * (h // 2) + x)] for x in (w // 4, 3 * w // 4)]
    check('opposite normals on the correct halves', [round(v, 2) for v in reds], [.36, .64])
    check('2K PNG on new low only', (w, h) == (2048, 2048) and left.hide_get() and right.hide_get()
          and [p.name for p in Path(s.output_dir).glob('*.png')] == ['Panel_Normal.png']
          and not m.baked_texture(old)[0])
    op.visibility(role='HIGH')
    select(low)
    select(low, left)
    assert op.set_pair() == {'FINISHED'}
    select(left, right)
    check('append and skip existing high', op.add_selected_high() == {'FINISHED'} and pair(s) == current)
    select(right)
    select(right, low)
    check('reverse selection', op.set_pair() == {'FINISHED'} and pair(s) == (right, {low}, 1))
    assert op.manage(action='NEW') == {'FINISHED'}
    check('new detached list', pair(s) == (None, set(), 0) and pair(s.groups[0]) == original)
    select(low)
    select(low, left, right)
    assert op.set_pair() == {'FINISHED'}
    s.workflow = 'NAME'
    check('name mode isolated', not op.set_pair.poll() and pair(s) == current)
    s.workflow = 'MANUAL'
    bpy.ops.object.mode_set(mode='EDIT')
    check('edit mode blocked', not op.set_pair.poll() and pair(s) == current)
    bpy.ops.object.mode_set(mode='OBJECT')
    no_uv = plane('No UV')
    no_uv.data.uv_layers.remove(no_uv.data.uv_layers.active)
    select(no_uv)
    select(no_uv, right)
    assert op.set_pair() == {'FINISHED'}
    try:
        m.bake_jobs(ctx, s, False)
        raise AssertionError('UV check was bypassed')
    except ValueError as error:
        check('missing UV blocked at bake', 'Unwrap' in str(error) and not no_uv.material_slots)
    bpy.data.objects.remove(no_uv, do_unlink=True)
    check('deleted low', m.targets(ctx) == (None, []))
    copies = [right.copy() for _ in range(64)]
    for obj in copies:
        ctx.collection.objects.link(obj)
    ctx.view_layer.update()
    rng = random.Random(270)
    counts = [1, 2, 9, 10, 11, 64] + [rng.randint(1, 64) for _ in range(50)]
    before = [len(db) for db in (bpy.data.meshes, bpy.data.materials, bpy.data.images)]
    for i, count in enumerate(counts):
        target = low if i % 2 else old
        sources = rng.sample(copies, count)
        select(target)
        select(target, *sources)
        assert op.set_pair() == {'FINISHED'} and pair(s) == (target, set(sources), count)
        assert s.show_sources == (count <= 10)
        assert pair(s.groups[0]) == original
    check('56 replacements, shared meshes, seed 270',
          [len(db) for db in (bpy.data.meshes, bpy.data.materials, bpy.data.images)], before)
    expected = [s.low_target.name, sorted(item.mesh.name for item in s.high_sources)]
    path = str(root / 'pair.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    s = ctx.scene.blendbake
    check('reopen', [s.low_target.name, sorted(item.mesh.name for item in s.high_sources)], expected)


try:
    run()
finally:
    assert m.uninstall_extension() == {'FINISHED'}
check('unregister', not hasattr(bpy.types.Scene, 'blendbake') and not m.BB_OT_set_pair.is_registered)
print('PASS', len(results))
