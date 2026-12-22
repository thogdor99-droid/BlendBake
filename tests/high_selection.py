import bpy, os, importlib
from pathlib import Path
ctx=bpy.context
repo=next(r for r in ctx.preferences.extensions.repos if r.module=='user_default')
assert Path(os.environ['BLENDER_USER_RESOURCES']) in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(filepath=os.environ['BB_ZIP'],repo=repo.module,enable_on_install=True)=={'FINISHED'}
m=importlib.import_module('bl_ext.user_default.blendbake')
s=ctx.scene.blendbake
op=bpy.ops.blendbake
low=ctx.object
def select(*objs):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objs:obj.select_set(True)
    ctx.view_layer.objects.active=objs[-1]
def add():
    return op.add_selected_high()
def check(*objs):
    print('EXPECTED', [o.name for o in objs], 'ACTUAL', [i.mesh.name if i.mesh else None for i in s.high_sources],flush=True)
    assert len(s.high_sources)==len(objs) and {i.mesh for i in s.high_sources}==set(objs)
bpy.ops.mesh.primitive_cube_add();a=ctx.object
bpy.ops.mesh.primitive_cube_add();b=ctx.object
bpy.ops.mesh.primitive_cube_add();c=ctx.object
select(low)
assert m.targets(ctx)==(low,[])
op.source_slot(manual=True)
select(a,b)
print(add(),flush=True)
check(a,b)
assert s.low_target==low
select(b,c,low);assert add()=={'FINISHED'}
check(a,b,c)
op.source_slot(clear=True)
select(a);assert add()=={'FINISHED'}
check(a)
select(b);assert add()=={'FINISHED'}
check(a,b)
op.source_slot(index=0)
select(a);assert add()=={'FINISHED'}
check(a,b)
select(b);assert add()=={'CANCELLED'}
check(a,b)
s.low_target=None
select(low);op.set_low()
select(a,b,c)
with ctx.temp_override(selected_objects=[]):
    assert add()=={'FINISHED'}
check(a,b,c)
select(low);assert add()=={'CANCELLED'}
check(a,b,c)
assert bpy.ops.preferences.blendbake_uninstall()=={'FINISHED'}
print('PASS')


