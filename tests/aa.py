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
import json, time
root=Path(os.environ["BLENDER_USER_RESOURCES"])
bpy.ops.mesh.primitive_plane_add()
low=ctx.object
bpy.ops.mesh.primitive_plane_add(size=4,location=(0,0,.05))
base=ctx.object
bpy.ops.mesh.primitive_plane_add()
top=ctx.object
for v in top.data.vertices:
    x,y,z=v.co
    v.co=(.37*y+.001 if x>0 else -2,y,.5+.35*y)
top.data.update()
ctx.view_layer.update()
src=[base,top]
def sample(mode):
    s.aa=mode
    img,_=m.bake(ctx,low,src,s,1,draft=True)
    buf=np.empty(512*512*4,dtype=np.float32)
    img.pixels.foreach_get(buf)
    bpy.data.images.remove(img)
    return buf.reshape(512,512,4)[:,:,:3]*2-1

# Reference coverage of a sloping boundary, integrated along Y.
y,x=np.mgrid[:512,:512]
d=.37*(y+.5-256)+256+.256-x
edge=(d>-.185)&(d<1.185)
w=np.mean(np.clip(d[edge,None]+.37*((np.arange(256)+.5)/256-.5),0,1),axis=1)
normal=np.array([0,-.35,1])
target=w[:,None]*normal/np.linalg.norm(normal)+(1-w[:,None])*[0,0,1]
target/=np.linalg.norm(target,axis=1)[:,None]
times={}
errors={}
results={}
assert s.aa=='OFF'
for mode in ['OFF','2','4','8','ADAPTIVE']:
    start=time.perf_counter()
    a=results[mode]=sample(mode)
    times[mode]=time.perf_counter()-start
    errors[mode]=float(np.linalg.norm(a[edge]-target,axis=1).mean())
    print(mode,errors[mode],times[mode],flush=True)
    assert np.abs(np.linalg.norm(a,axis=2)-1).max()<.012
    assert np.array_equal(a,sample(mode))
assert all(errors[key]<errors['OFF'] for key in ['2','4','8','ADAPTIVE'])
assert np.array_equal(results['ADAPTIVE'],results['8'])
# An isolated ridge 0.25 pixels wide between pixel centers.
original=[v.co.copy() for v in top.data.vertices]
for v in top.data.vertices:
    v.co.x=(.125 if v.co.x>0 else -.125)/256
top.data.update()
ctx.view_layer.update()
ridge={key:float(np.max(np.abs(sample(key)[128:380,255:257,1]))) for key in ('OFF','8','ADAPTIVE')}
print('Subpixel ridge',ridge)
assert ridge['8']>.01 and ridge['OFF']<.01
for v,pos in zip(top.data.vertices,original):
    v.co=pos
top.data.update()
ctx.view_layer.update()
# Split the two low triangles along their shared diagonal.
loops=m.mesh_triangles(low.data,'loops')
uv=np.array([tuple(v.uv) for v in low.data.uv_layers.active.data],dtype=np.float32)
assert len(set(m.uv_charts(low.data,uv,loops)))==1
separate=bpy.data.meshes.new('Separated')
separate.from_pydata([(0,0,0),(1,0,0),(1,1,0),(0,1,0)],[],[(0,1,2),(0,2,3)])
split=np.array([[0,0],[1,0],[1,1],[0,.01],[.99,1],[0,1]],dtype=np.float32)
assert len(set(m.uv_charts(separate,split,m.mesh_triangles(separate,'loops'))))==2
bpy.data.meshes.remove(separate)
s.flip_x=s.flip_y=s.flip_z=True
assert np.abs(results['8']+sample('8')).max()<.009
s.flip_x=s.flip_y=s.flip_z=False
low[m.STAMP]=m.topology(low.data)
m.write_cage(low,np.ones(4))
assert np.allclose(sample('ADAPTIVE'),results['8'],atol=.009)
del low[m.CAGE]
low.scale.x=1.1
ctx.view_layer.update()
try:
    sample('4')
    raise AssertionError('Expected scale error')
except ValueError as exc:
    assert 'scale' in str(exc)
assert not low.data.materials
low.scale.x=1
ctx.view_layer.update()
for loop in low.data.uv_layers.active.data:
    loop.uv=np.asarray(loop.uv)*.6+.2
low.data.update()
ctx.view_layer.update()
a=sample('4')
assert a[255,101,1]<-.2 and abs(a[255,80,1])<.01
s.low_target=low
for h in src:s.high_sources.add().mesh=h
s.extrusion=1
s.output_dir=str(root/'png')
s.size='2048'
op=bpy.ops.blendbake
assert op.review(action='DRAFT')=={'FINISHED'}
assert op.review(action='CLOSE')=={'FINISHED'}
assert op.group(action='SAVE')=={'FINISHED'}
assert op.bake(batch=True)=={'FINISHED'}
assert len(list((root/'png').glob('*.png')))==1
assert bpy.ops.preferences.blendbake_uninstall()=={'FINISHED'}
(root/'aa.json').write_text(json.dumps(dict(status='PASS',errors=errors,times=times,ridge=ridge,edge_pixels=int(edge.sum())),indent=2))
print('PASS AA')
