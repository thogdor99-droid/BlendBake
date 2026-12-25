"""Install the packaged extension in a disposable Blender 5.0 profile."""
import importlib
import json
import os
from pathlib import Path

import bpy

ctx = bpy.context
root = Path(os.environ["BLENDER_USER_RESOURCES"])
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert root in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(
    filepath=os.environ["BB_ZIP"], repo=repo.module, enable_on_install=True) == {'FINISHED'}
m = importlib.import_module("bl_ext.user_default.blendbake")
op = bpy.ops.blendbake
s = ctx.scene.blendbake
out = root / "normal"
results = []


def check(name, condition):
    results.append({"case": name, "passed": bool(condition)})
    (root / "results.json").write_text(json.dumps(results, indent=2))
    assert condition, name


def plane(name, z):
    bpy.ops.mesh.primitive_plane_add(location=(0, 0, z))
    ctx.object.name = name
    return ctx.object


def select(low, *highs):
    bpy.ops.object.select_all(action='DESELECT')
    low.select_set(True)
    ctx.view_layer.objects.active = low
    m.observe_selection()
    for obj in highs:
        obj.select_set(True)
        ctx.view_layer.objects.active = obj
    m.observe_selection()


def pair(low, *highs):
    select(low, *highs)
    assert op.set_pair() == {'FINISHED'}


def fresh():
    ctx.view_layer.update()
    return s.review.signature == m.review_key(s, *m.targets(ctx))


def state():
    return ([(o.hide_get(), o.select_get()) for o in objects], ctx.view_layer.objects.active,
            s.preview_cage, s.preview_bake_errors)


def draft():
    assert op.review(action='DRAFT') == {'FINISHED'}


def close():
    assert op.review(action='CLOSE') == {'FINISHED'}


def run():
    global objects, s, a, h, j
    a, b = plane('A_low', 0), plane('B_low', 0)
    h, j, k = plane('A_high', .03), plane('A_high.001', .04), plane('B_high', .02)
    objects = [a, b, h, j, k]
    s.output_dir = str(out)
    s.preview_cage = s.preview_bake_errors = True
    select(a, h, j)
    initial = state()
    draft()
    check("unpinned pair survives hidden selection", m.targets(ctx) == (a, [h, j]) and not s.low_target
          and not s.high_sources and h.hide_get() and j.hide_get() and not k.hide_get())
    check("draft hides both overlays", not s.preview_cage and not s.preview_bake_errors)
    check("initial draft current", fresh())
    assert op.preview_finish(finish='GLOSS') == {'FINISHED'}
    check("preview finish does not invalidate the draft", fresh())
    a.blendbake_shading.strength = .7
    check("preview strength does not invalidate the draft", fresh())
    check("draft only", not out.exists() and not a.material_slots)
    assert op.review(action='CHECK') == {'FINISHED'}
    assert op.review(action='BACK') == {'FINISHED'}
    check("review round trip stays current", fresh())
    close()
    check("unpinned selection and overlays restored", state() == initial and m.targets(ctx) == (a, [h, j]))
    extra = plane("Temporary", .02)
    select(a, h, extra)
    draft()
    bpy.data.objects.remove(extra, do_unlink=True)
    check("missing unpinned source blocks partial output", op.bake() == {'CANCELLED'} and not out.exists())
    close()
    pair(a, h, j)
    check("unsaved cage hint", s.check_distance)
    s.extrusion = .25
    check("manual distance hides hint", not s.check_distance)
    assert op.group(action='SAVE') == {'FINISHED'}
    pair(b, k)
    check("unsaved cage does not force a fit", s.check_distance and s.extrusion == .25)
    s.extrusion = .5
    assert op.group(action='SAVE') == {'FINISHED'}
    pair(a, h)
    check("saved distance without saved highs", s.extrusion == .25 and not s.bound_low
          and len(s.high_sources) == 1 and len(s.groups[0].high_sources) == 2)
    s.extrusion = .375
    pair(a, h, j)
    check("same low retains edit", s.extrusion == .375 and s.groups[0].extrusion == .25)
    pair(b, k)
    check("other saved distance", s.extrusion == .5)
    pair(a, h, j)
    a.hide_set(True)
    j.hide_set(True)
    ctx.view_layer.objects.active = h
    initial = state()
    draft()
    check("mixed visibility isolated", not a.hide_get() and j.hide_get() and h.hide_get())
    s.aa = '2'
    check("stale after AA", not fresh())
    s.aa = 'OFF'
    s.extrusion = .3
    check("stale after extrusion", not fresh())
    assert op.review(action='CHECK') == {'FINISHED'}
    assert op.review(action='BACK') == {'FINISHED'}
    check("Check does not refresh an old draft", not fresh())
    draft()
    check("rebake clears stale warning", fresh())
    h.location.x += .1
    check("source moved", not fresh())
    draft()
    a.data.uv_layers.active.data[0].uv.x += .01
    a.data.update()
    check("UV edit", not fresh())
    draft()
    h.data.vertices[0].co.x += .1
    h.data.update()
    check("high mesh edit", not fresh())
    close()
    check("original hidden low and high restored", state() == initial)
    check("temporary data clean", not m.normal_preview(a) and not m._mesh_revisions and
          not any("_Draft" in im.name for im in bpy.data.images))
    draft()
    pair(b, k)
    check("switch during review preserves new selection", not s.review.objects and state()[0][0][0]
          and set(ctx.selected_objects) == {b, k} and ctx.object == k and not h.hide_get()
          and j.hide_get() and not m.normal_preview(a))
    draft()
    s.low_target = a
    check("direct low edit ends review", not s.review.objects and not k.hide_get()
          and not m.normal_preview(b) and s.extrusion == .25)
    a.hide_set(False)
    j.hide_set(False)
    pair(a, h)
    draft()
    s.high_sources[0].mesh = j
    check("direct high edit ends review", not s.review.objects and not h.hide_get() and not m.normal_preview(a))
    pair(a, h, j)
    initial = state()
    draft()
    assert op.bake(check_only=True) == {'FINISHED'}
    check("check during review", not out.exists() and h.hide_get() and fresh())
    assert op.bake() == {'FINISHED'}
    png = out / "A_low_Normal.png"
    data = png.read_bytes()
    check("final bake restores view and writes 2K PNG", state() == initial and not s.review.objects and
          not m.normal_preview(a) and data[:8] == b'\x89PNG\r\n\x1a\n' and int.from_bytes(data[16:20], 'big') == 2048)
    check("overwrite warning", m.check_manual(ctx, s, m.bake_jobs(ctx, s, False)) == ["Replace " + png.name])
    assert op.bake(check_only=True) == {'FINISHED'}
    check("preflight preserves PNG", data == png.read_bytes() and state() == initial)
    a.scale.x = 1.25
    s.aa = '4'
    ctx.view_layer.update()
    check("Fast AA with unapplied scale blocked", op.bake(check_only=True) == {'CANCELLED'}
          and data == png.read_bytes())
    s.aa = 'OFF'
    a.scale.x = 1
    ctx.view_layer.update()
    layer = b.data.uv_layers.active
    layer.data[0].uv.x = -1
    b.data.update()
    check("bad UV blocks batch before writing", op.bake(batch=True) == {'CANCELLED'}
          and data == png.read_bytes() and len(list(out.iterdir())) == 1)
    for item in layer.data:
        item.uv = (0, 0)
    b.data.update()
    check("collapsed UV", op.bake(batch=True, check_only=True) == {'CANCELLED'})
    b.data.uv_layers.remove(layer)
    check("missing UV", op.bake(batch=True, check_only=True) == {'CANCELLED'})
    stacked = plane("Stacked", 0)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.duplicate()
    bpy.ops.object.mode_set(mode='OBJECT')
    pair(stacked, h)
    check("stacking warns without writing", m.check_manual(ctx, s, m.bake_jobs(ctx, s, False)) ==
          ["UV overlap: Stacked"] and op.bake(check_only=True) == {'FINISHED'} and len(list(out.iterdir())) == 1)
    s.output_dir = str(png)
    check("invalid output folder", op.bake(check_only=True) == {'CANCELLED'})
    s.output_dir = ""
    pair(a, h, j)
    assert op.manage(action='SOLO') == {'FINISHED'}
    initial = state()
    draft()
    close()
    check("solo preserved", initial == state() and k.hide_get())
    assert op.manage(action='SOLO') == {'FINISHED'}
    initial = state()
    draft()
    s.workflow = 'NAME'
    check("workflow switch restores manual view", not s.review.objects and initial == state())
    s.scope = 'SCENE'
    assert op.named(action='MATCH') == {'FINISHED'}
    s.focus = a
    draft()
    check("named draft hides only matching highs", h.hide_get() and j.hide_get() and not k.hide_get())
    s.focus = b
    check("named focus change", not s.review.objects and initial == state())
    s.focus = a
    draft()
    k.name = 'B_high.002'
    m.sync_names(ctx)
    check("unrelated name change keeps review", h.hide_get() and fresh())
    k.name = 'A_high.002'
    m.sync_names(ctx)
    check("matched high added during review", not s.review.objects and initial == state()
          and set(m.targets(ctx)[1]) == {h, j, k})
    k.name = 'B_high'
    m.sync_names(ctx)
    s.workflow = 'MANUAL'
    draft()
    check("uninstall fixture", h.hide_get() and j.hide_get() and m.normal_preview(a))


try:
    run()
finally:
    assert m.uninstall_extension() == {'FINISHED'}
check("uninstall restores view", not h.hide_get() and not j.hide_get() and not a.modifiers
      and not hasattr(bpy.types.Scene, 'blendbake') and not m._mesh_revisions)
print("PASS", len(results))
