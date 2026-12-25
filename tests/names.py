import bpy, os, importlib, json, time
from pathlib import Path
ctx = bpy.context
root = Path(os.environ['BLENDER_USER_RESOURCES'])
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert root in Path(repo.directory).parents
assert bpy.ops.extensions.package_install_files(filepath=os.environ['BB_ZIP'],repo=repo.module,enable_on_install=True)=={'FINISHED'}
m = importlib.import_module('bl_ext.user_default.blendbake')
op = bpy.ops.blendbake
s = ctx.scene.blendbake
start = time.perf_counter()
results = []
def check(case, value, expected=True):
    results.append(dict(build=bpy.app.version_string,case=case,expected=expected,observed=value,elapsed=time.perf_counter()-start,passed=value==expected))
    (root/'results.json').write_text(json.dumps(results,indent=2))
    assert value==expected, results[-1]
def material(name):
    mat=bpy.data.materials.new(name)
    mat.use_nodes=True
    return mat
def part(name,x,offset,mat=None,slope=0):
    bpy.ops.mesh.primitive_plane_add(location=(x,0,0))
    obj=ctx.object
    obj.name=name
    for v in obj.data.vertices:
        v.co.z=v.co.x*slope
    for uv in obj.data.uv_layers.active.data:
        uv.uv.x=uv.uv.x*.23+offset
    if mat: obj.data.materials.append(mat)
    obj.data.update()
    return obj
def tex(mat):
    return next(n.image for n in mat.node_tree.nodes if n.get(m.TAG)=='image')
def red(img,x):
    w,h=img.size
    return img.pixels[4*(w*(h//2)+int(x*w))]
s.workflow='NAME'
s.scope='SCENE'
s.aa='2'
s.extrusion=.6
s.output_dir=str(root/'out')
a=material("M_Body")
b=material("M_Glass")
L=part("Body_low",0,0,a)
H=part("Body_HIGH",0,0,slope=.25)
L2=part("Body_low",4,.25,a)
H2=part("Body_high.001.002",4,0,slope=-.25)
D=part("Door_low",0,.5,a)
D.data.uv_layers.active.name="DoorUV"
DH=part("Door_high_03",0,0,slope=-.25)
ctx.view_layer.update()
check("match",op.named(action="MATCH")=={'FINISHED'})
check("group sizes",[(len(ls),len(hs)) for _,ls,hs in m.name_groups(s,ctx).values()],[(2,2),(1,1)])
check("single material",len(m.texture_sets(s,m.name_groups(s,ctx))[0]),1)
H2.hide_set(True)
check("bake",op.named(action='BAKE')=={'FINISHED'})
img=tex(a)
check("correct rays",red(img,.1)<.45 and red(img,.35)>.55 and red(img,.6)>.55)
check("png", (root/'out/M_Body_Normal.png').exists() and bool(img.packed_file))
check("hidden high",H2.hide_get())
check("render UV fallback",m.baked_normal(D)[1]=="DoorUV")
check("same material",L.active_material==L2.active_material==D.active_material==a)
for uv in D.data.uv_layers.active.data:uv.uv.x-=.5
D.data.update()
ctx.view_layer.update()
try:
    m.bake_named(ctx,s,True)
    assert False
except ValueError as e:
    check("overlap blocked","UV overlap" in str(e) and tex(a)==img)
s.check_overlap=False
check("intentional stacks",m.bake_named(ctx,s,True)[0],1)
s.check_overlap=True
D.data.materials[0]=b
check("different materials",m.bake_named(ctx,s,True)[0],2)
for mode, count in [('GROUP',2),('OBJECT',3)]:
    s.output_mode=mode
    check(mode,m.bake_named(ctx,s,True)[0],count)
s.output_mode='SINGLE'
for uv in D.data.uv_layers.active.data:uv.uv.x+=.5
D.data.update()
ctx.view_layer.update()
check("atlas",m.bake_named(ctx,s)[0],1)
check("atlas attached",tex(a)==tex(b))
s.output_mode='GROUP'
check("group output",m.bake_named(ctx,s)[0]==2 and tex(a)!=tex(b) and (root/'out/Body_Normal.png').exists())
s.output_mode='OBJECT'
check("object output",m.bake_named(ctx,s)[0]==3 and tex(L.active_material)!=tex(L2.active_material))
s.output_mode='MATERIAL'
s.scope='SELECTED'
bpy.ops.object.select_all(action='DESELECT')
# Two faces with coincident UVs must receive different normal maps.
mesh=bpy.data.meshes.new("dual")
mesh.from_pydata([(x+8,y,0) for x in (-2,0,2) for y in (-1,1)],[],[(0,2,3,1),(2,4,5,3)])
dual=bpy.data.objects.new("Dual_low",mesh)
ctx.collection.objects.link(dual)
u=mesh.uv_layers.new()
for i,loop in enumerate(u.data):loop.uv=[(0,0),(1,0),(1,1),(0,1)][i%4]
c,d=material("Left"),material("Right")
mesh.materials.append(c)
mesh.materials.append(d)
mesh.polygons[1].material_index=1
mesh.update()
h1=part("Dual_high",7,0,slope=.25)
h2=part("Dual_high_01",9,0,slope=-.25)
for o in (dual,h1,h2):o.select_set(True)
ctx.view_layer.objects.active=dual
ctx.view_layer.update()
op.named(action='MATCH')
s.aa='ADAPTIVE'
d.blendbake_size='4096'
check("multi face",m.bake_named(ctx,s)[0],2)
check("split normals",red(tex(c),.5)<.45 and red(tex(d),.5)>.55)
check("size overrides",[tex(c).size[0],tex(d).size[0]],[2048,4096])
for mode in ('SHADED','RGB'):
    check(mode,op.normal_preview(mode=mode)=={'FINISHED'})
    ctx.view_layer.update()
    ev=dual.evaluated_get(ctx.evaluated_depsgraph_get())
    mats=[ev.data.materials[p.material_index] for p in ev.data.polygons]
    images=[next(n.image for n in mat.node_tree.nodes if n.type=='TEX_IMAGE') for mat in mats]
    check(mode+" slot images",images==[tex(c),tex(d)] and mats[0]!=c and mats[1]!=d)
    op.normal_preview(mode=mode)
before=len(bpy.data.images)
check("Review",op.review(action="CHECK")=={'FINISHED'})
check("Masks",len(m.preview_materials(m.normal_preview(dual))),2)
op.review(action="CLOSE")
check("Mask cleanup",len(bpy.data.images),before)
h2.name="Other_high"
m.auto_names()
check("rename",len(m.name_groups(s,ctx)),2)
s.skip_invalid=True
check("skip",m.bake_named(ctx,s,True)[1],1)
bpy.data.objects.remove(h2,do_unlink=True)
m.auto_names()
check("remove",len(m.name_groups(s,ctx)),1)
s.scope='COLLECTION'
s.name_collection=ctx.collection
m.auto_names()
check("collection",len(m.name_groups(s,ctx)),3)
s.scope='SELECTED'
empty=part("Blank_low",14,0)
high=part("Blank_high",14,0,slope=.02)
empty.select_set(True)
ctx.view_layer.update()
op.named(action='MATCH')
s.fit_each=True
s.aa='OFF'
s.assign_maps=False
check("no assign",m.bake_named(ctx,s)[0]==1 and not empty.material_slots)
s.assign_maps=True
check("new material",m.bake_named(ctx,s)[0]==1 and empty.active_material.name=="Blank_Material")
s.auto_sync=False
new=part("Blank_high.001",14,0)
ctx.view_layer.update()
m.auto_names()
check("frozen",len(m.name_groups(s,ctx)['blank'][2]),1)
s.auto_sync=True
m.auto_names()
m.auto_names()
check("duplicate appended once",len(m.name_groups(s,ctx)['blank'][2]),2)
s.scope="SCENE"
s.low_suffix="_LP"
s.high_suffix="_HP"
empty.name="Panel_01_lp.003"
high.name="Panel_01_HP_03"
op.named(action="MATCH")
check("custom suffix",list(m.name_groups(s,ctx)),['panel_01'])
outside=part("External",20,0,empty.active_material)
original=outside.active_material
ctx.view_layer.update()
m.bake_named(ctx,s)
check("shared isolation",outside.active_material==original and empty.active_material!=original)
empty.data.uv_layers.remove(empty.data.uv_layers.active)
ctx.view_layer.update()
try:
    m.bake_named(ctx,s)
    assert False
except ValueError as exc:
    check("missing UV","Unwrap" in str(exc))
assert m.uninstall_extension()=={'FINISHED'}
check("cleanup",not hasattr(bpy.types.Material,"blendbake_size") and not bpy.app.timers.is_registered(m.auto_names))
print("PASS",len(results))
