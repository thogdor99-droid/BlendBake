"""Install the release ZIP in an isolated Blender 5 profile. Exercise real PNG outputs."""
import bpy
import importlib
import json
import os
from pathlib import Path

ctx = bpy.context
root = Path(os.environ["BLENDER_USER_RESOURCES"])
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert root in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(filepath=os.environ["BB_ZIP"], repo=repo.module,
                                                enable_on_install=True) == {'FINISHED'}
m = importlib.import_module('bl_ext.user_default.blendbake')
op = bpy.ops.blendbake
s = ctx.scene.blendbake
results = []


def check(case, ok):
    results.append(dict(case=case, passed=bool(ok)))
    (root/'results.json').write_text(json.dumps(results, indent=2))
    assert ok, case


def blocked(case, message, fn):
    try:
        fn()
    except ValueError as exc:
        check(case, message.lower() in str(exc).lower())
    else:
        raise AssertionError(case)


def collection(name, parent=None):
    col = bpy.data.collections.new(name)
    (parent or ctx.scene.collection).children.link(col)
    return col


def plane(col, name, slope=0, x=0):
    bpy.ops.mesh.primitive_plane_add(location=(x, 0, 0))
    obj = ctx.object
    obj.name = name
    for old in list(obj.users_collection):
        old.objects.unlink(obj)
    col.objects.link(obj)
    for v in obj.data.vertices:
        v.co.z = v.co.x*slope
    obj.data.update()
    return obj


def groups():
    ctx.view_layer.update()
    m.auto_names()
    return {base:(lows, highs) for base, lows, highs in m.name_groups(s,ctx).values()}


def red(low, u=.5):
    image = m.baked_normal(low)[0]
    w, h = image.size
    return image.pixels[4*(int(u*w)+w*(h//2))]


def changed():
    ctx.view_layer.update()
    return m.bake_named(ctx, s, changed_only=True)[0]


def action(kind, low):
    return op.named(action=kind, mesh_uid=str(low.session_uid)) == {'FINISHED'}


a, b = collection("Car_A"), collection("Car_B")
la = plane(a, "Bolt_low")
ha = plane(a, "Bolt_high", .3)
extra = plane(a, "Bolt_high_02", .3, 4)
lb = plane(b, "Bolt_low")
hb = plane(b, "Bolt_high", -.3)
s.workflow = 'NAME'
s.scope = 'SCENE'
s.output_mode = 'GROUP'
s.output_dir = str(root/'out')
s.extrusion = .6
check("Rebake tooltip", "missing maps" in m.BB_OT_named.description(ctx, type("Request", (), {"action":"CHANGED"})))
fa = root/'out/Car_A_Bolt_Normal.png'
fb = root/'out/Car_B_Bolt_Normal.png'
expected = {"Car_A_Bolt": ([la], [ha, extra]), "Car_B_Bolt": ([lb], [hb])}
check("Auto default, same names stay in their own branch", s.matching == 'AUTO' and groups() == expected)
ctx.view_layer.objects.active = hb
check("Active high inspects its own low", m.targets(ctx) == (lb, [hb]))
check("Select exact branch", action("SELECT", lb) and set(ctx.selected_objects) == {lb, hb})
check("Inspect first branch", action("FOCUS", la) and m.targets(ctx) == (la, [ha, extra]))
check("Solo keeps the two matching highs", op.manage(action='SOLO') == {'FINISHED'} and
      hb.hide_get() and lb.hide_get() and not extra.hide_get())
check("Solo restores visibility", op.manage(action='SOLO') == {'FINISHED'} and not hb.hide_get())
s.matching = 'NAME'
check("Legacy name-only matching", groups() == {"Bolt": ([la, lb], [ha, hb, extra])})
s.matching = 'AUTO'
check("Auto restored", groups() == expected)
check("Bake Group writes only A", action("GROUP", la) and fa.is_file() and not fb.exists()
      and red(la) < .45 and not lb.material_slots)
time_a = fa.stat().st_mtime_ns
check("First changed bake fills missing B only", changed() == 1 and fb.is_file()
      and time_a == fa.stat().st_mtime_ns)
check("Coincident surfaces give opposite normals", red(la) < .45 and red(lb) > .55)
time_b = fb.stat().st_mtime_ns
check("No writes on unchanged bake", changed() == 0 and time_a == fa.stat().st_mtime_ns
      and time_b == fb.stat().st_mtime_ns)
ha.location.z = .02
check("Changed transform updates A only", changed() == 1 and fa.stat().st_mtime_ns != time_a
      and fb.stat().st_mtime_ns == time_b)
hb.data.vertices[0].co.z += .03
hb.data.update()
check("High edit updates B only", changed() == 1 and changed() == 0)
modifier = ha.modifiers.new("Evaluated", 'TRIANGULATE')
modifier.quad_method = 'FIXED_ALTERNATE'
check("Evaluated modifier change detected", changed() == 1)
ha.modifiers.remove(modifier)
check("Removing modifier detected", changed() == 1)
for uv in la.data.uv_layers.active.data:
    uv.uv.x *= .9
la.data.update()
check("UV edit detected", changed() == 1)
la[m.CAGE] = [.5]*4
la[m.STAMP] = m.topology(la.data)
check("Adaptive cage detected", changed() == 1 and changed() == 0)
del la[m.CAGE]
del la[m.STAMP]
s.flip_y = True
check("Normal convention rebuilds both", changed() == 2 and changed() == 0)
s.aa = '2'
check("AA invalidates both maps", changed() == 2 and changed() == 0)
fb.unlink()
check("Deleted PNG regenerated", changed() == 1 and fb.is_file())
la.data.materials.clear()
check("Removed material repaired", changed() == 1 and la.active_material is not None)
check("Rebake Changed operator", op.named(action="CHANGED") == {'FINISHED'} and changed() == 0)

s.auto_sync = False
a.objects.unlink(ha)
b.objects.link(ha)
ctx.view_layer.update()
blocked("Frozen stale membership blocked", "Refresh", lambda: m.bake_named(ctx,s,True))
s.auto_sync = True
after_move = groups()
check("Moving source updates both branches", after_move["Car_A_Bolt"][1] == [extra]
      and set(after_move["Car_B_Bolt"][1]) == {ha, hb})
a.objects.link(ha)
groups()
blocked("Multi-linked source blocks ambiguous batch", "Ambiguous", lambda: m.bake_named(ctx,s,True))
check("No high accepted for ambiguous draft", not m.targets(ctx)[1])
blocked("Ambiguous group cannot bake", "Ambiguous", lambda: m.bake_named(ctx,s,target=la))
s.scope = 'COLLECTION'
s.name_collection = a
check("Explicit collection resolves multi-link", groups() == {"Car_A_Bolt":expected["Car_A_Bolt"]})
b.objects.unlink(ha)
s.scope = 'SCENE'
b.name = "Van"
check("Collection rename refreshes label", "Van_Bolt" in groups())
b.name = "Car_B"
hb.name = "Door_high"
check("Source rename never borrows A highs", groups()["Car_B_Bolt"] == ([lb], []))
blocked("Incomplete group blocked", "Missing high", lambda: m.bake_named(ctx, s, target=lb))
check("Unrelated incomplete group does not block A", m.bake_named(ctx,s,True,target=la)[0] == 1)
hb.name = "Bolt_high"
ctx.view_layer.update()
check("Draft confined to A", op.review(action="DRAFT") == {'FINISHED'} and ha.hide_get()
      and extra.hide_get() and not hb.hide_get() and not lb.hide_get())
a.objects.unlink(ha)
b.objects.link(ha)
groups()
check("Moving a high closes stale draft", not s.review.objects and not m.normal_preview(la)
      and not ha.hide_get() and not extra.hide_get())
b.objects.unlink(ha)
a.objects.link(ha)

weapon = collection("Weapon")
low_folder, high_folder = collection("Low", weapon), collection("High", weapon)
wl, wh = plane(low_folder, "Bolt_low"), plane(high_folder, "Bolt_high")
bl, bh = plane(low_folder, "Body_low"), plane(high_folder, "Body_high")
other = collection("Other")
ol, oh = plane(collection("Low",other), "Body_low"), plane(collection("High",other), "Body_high")
matched = groups()
check("Sibling role folders use only their common parent",
      matched["Weapon_Body"] == ([bl],[bh]) and matched["Weapon_Bolt"] == ([wl],[wh])
      and matched["Other_Body"] == ([ol],[oh]) and len(matched) == 5)
s.scope = 'COLLECTION'
s.name_collection = weapon
check("Nested collection scope", len(groups()) == 2)
second_low = collection("Low", weapon)
ambiguous = plane(second_low, "Body_low")
groups()
blocked("Two competing sibling Low folders", "Ambiguous", lambda: m.bake_named(ctx, s, True))
bpy.data.objects.remove(ambiguous, do_unlink=True)
ctx.view_layer.update()
check("Removing competing low restores valid groups", m.bake_named(ctx,s,True)[0] == 2)
tools = collection("Tools")
tool_l = plane(collection("Bit_LP", tools), "Nut_low")
tool_h = plane(collection("bit_HP", tools), "Nut_high")
s.name_collection = tools
check("Named LP and HP siblings ignore case", list(groups().values()) == [([tool_l], [tool_h])])
bpy.ops.mesh.primitive_cylinder_add(vertices=6)
nut = ctx.object
nut.name = "Head_low"
for col in list(nut.users_collection):
    col.objects.unlink(nut)
tools.objects.link(nut)
plane(tools, "Head_high")
groups()
blocked("Check Sets flags unsupported low n-gons before baking", "triangulate", lambda: m.bake_named(ctx,s,True))
nut.modifiers.new('Tangent triangles', 'TRIANGULATE')
ctx.view_layer.update()
check("Triangulate modifier satisfies preflight", m.bake_named(ctx,s,True)[0] == 2)
s.scope = 'SCENE'
scene_low = plane(ctx.scene.collection, "Root_low")
scene_high = plane(ctx.scene.collection, "Root_high")
default_low = plane(bpy.data.collections["Collection"], "Root_low")
default_high = plane(bpy.data.collections["Collection"], "Root_high")
matched = groups()
check("Scene root separated from default Collection", matched["Scene_Root"] == ([scene_low],[scene_high])
      and matched["Collection_Root"] == ([default_low],[default_high]))
s.scope = 'SELECTED'
bpy.ops.object.select_all(action='DESELECT')
for obj in [la,ha,extra,lb,hb]:
    obj.select_set(True)
op.named(action="MATCH")
check("Selection retains branch boundaries", groups() == expected)
s.aa = 'OFF'
s.output_mode = 'MATERIAL'
mat = bpy.data.materials.new("Metal")
mat.use_nodes = True
for low, offset in [(la,0), (lb,.5)]:
    low.data.materials[0] = mat
    for uv in low.data.uv_layers.active.data:
        uv.uv.x = offset + .5*uv.uv.x
    low.data.update()
ctx.view_layer.update()
check("Bake Group preserves shared material pixels", action("GROUP", lb) and red(la,.2) < .45
      and red(lb,.7) > .55 and m.baked_normal(la)[0] == m.baked_normal(lb)[0])
check("Shared material unchanged", changed() == 0)
ha.location.z += .01
check("Shared material rebuilt once for changed high", changed() == 1 and red(lb,.7) > .55)
s.output_mode = 'SINGLE'
check("Atlas keeps both branches", action("GROUP", la) and red(la,.2) < .45 and red(lb,.7) > .55)
hb.name = "Broken_high"
s.skip_invalid = True
blocked("Missing group cannot erase a shared texture", "shared map", lambda: m.bake_named(ctx,s,True))
hb.name = "Bolt_high"
s.output_mode = 'OBJECT'
check("By Object keeps sources separate", m.bake_named(ctx,s)[0] == 2 and red(la,.2) < .45 and red(lb,.7) > .55)
s.output_mode = 'GROUP'
s.assign_maps = False
s.output_dir = ""
check("Packed-only and no assignment", changed() == 2 and changed() == 0)
a.name, b.name = "A.B", "A B"
check("Cleaned duplicate labels tested", bpy.path.clean_name(a.name) == bpy.path.clean_name(b.name))
blocked("Conflicting filenames blocked", "Duplicate output", lambda: m.bake_named(ctx,s,True))
a.name, b.name = "Car_A", "Car_B"
s.assign_maps = True
s.output_dir = str(root/'out')
check("Bake before save", m.bake_named(ctx,s)[0] == 2)
project = str(root/'roundtrip.blend')
assert bpy.ops.wm.save_as_mainfile(filepath=project) == {'FINISHED'}
assert bpy.ops.wm.open_mainfile(filepath=project) == {'FINISHED'}
s = ctx.scene.blendbake
check("Reopen keeps fingerprints and matched branches", changed() == 0 and len(groups()) == 2)
assert m.uninstall_extension() == {'FINISHED'}
check("Clean uninstall", not hasattr(bpy.types.Scene,'blendbake') and not bpy.app.timers.is_registered(m.auto_names))
print("PASS", len(results))
