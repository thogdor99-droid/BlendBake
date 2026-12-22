# Run in a disposable Blender profile with BB_ZIP pointing to the extension archive.
import bpy, os, importlib
from pathlib import Path
import numpy as np

ctx = bpy.context
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert Path(os.environ['BLENDER_USER_RESOURCES']) in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(filepath=os.environ['BB_ZIP'], repo=repo.module,
                                                enable_on_install=True) == {'FINISHED'}
m = importlib.import_module('bl_ext.user_default.blendbake')
s = ctx.scene.blendbake
assert s.bake_device == 'FAST'
s.draft_size = '512'
bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12)
low = ctx.object
bpy.ops.object.shade_smooth()
sources = []
for x in (-.14,.14):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=80, ring_count=40, radius=1.05, location=(x,0,0))
    bpy.ops.object.shade_smooth()
    sources.append(ctx.object)
ctx.view_layer.update()

def sample():
    img, _ = m.bake(ctx, low, sources, s, .35, draft=True)
    data = np.empty(512*512*4, dtype='f')
    img.pixels.foreach_get(data)
    bpy.data.images.remove(img)
    return data.reshape(-1,4)[:,:3].copy()

native = m.fast_project
hits = []
def probe(*args):
    hits.append(native(*args))
    return hits[-1]
m.fast_project = probe
base = sample()
assert hits == [True] and base[:,0].std() > .01
assert np.array_equal(base, sample())
s.flip_x = s.flip_y = s.flip_z = True
assert np.abs(base + sample() - 1).max() < .005
s.flip_x = s.flip_y = s.flip_z = False
print("PASS multi-high, repeatability, three flips")
low.scale.x = 1.1
ctx.view_layer.update()
hits.clear()
sample()
assert not hits
low.scale.x = 1
ctx.view_layer.update()
print("PASS scale fallback")
low[m.STAMP] = m.topology(low.data)
m.write_cage(low, np.linspace(.32,.42,len(low.data.vertices)))
fast = sample()
assert hits == [True]
original = m.__file__
m.__file__ = str(Path(original).parent / 'missing' / 'dummy.py')
ref = sample()
assert not hits[-1]
d = np.abs(fast-ref)*255
print("CURVED absolute difference mean max", d.mean(), d.max())
assert d.mean() < .1
del low[m.CAGE]
sample()
assert not hits[-1]
m.__file__ = original
print("PASS curved adaptive projection, missing DLL both modes")
assert bpy.ops.preferences.blendbake_uninstall() == {'FINISHED'}

