"""Disposable profile only. Exercise actual preview shaders from the installed ZIP."""
import bpy, os, importlib, json, time
from pathlib import Path

ctx = bpy.context
root = Path(os.environ['BLENDER_USER_RESOURCES'])
repo = next(r for r in ctx.preferences.extensions.repos if r.module == 'user_default')
assert root in Path(repo.directory).parents
op = bpy.ops.blendbake
ledger = []
def record(case, expected, actual):
    passed = actual == expected
    ledger.append(dict(case=case, expected=expected, observed=actual, passed=passed, elapsed=time.perf_counter()-start))
    (root/'results.json').write_text(json.dumps(ledger,indent=2))
    assert passed, ledger[-1]

low = ctx.object
bpy.ops.object.duplicate()
high = ctx.object
high.scale *= 1.01
low.select_set(True)
ctx.view_layer.update()
for iteration in range(2):
    start = time.perf_counter()
    assert bpy.ops.extensions.package_install_files(filepath=os.environ['BB_ZIP'],repo=repo.module,enable_on_install=True)=={'FINISHED'}
    m = importlib.import_module('bl_ext.user_default.blendbake')
    pref = ctx.preferences.addons[m.__package__].preferences
    pref.show_panel=False
    assert not m.BB_PT_panel.is_registered
    pref.category="Test"
    pref.show_panel=True
    record("category", "Test", m.BB_PT_panel.bl_category)
    pref.category="BlendBake"
    s=ctx.scene.blendbake
    s.low_target=low
    if not s.high_sources:
        s.high_sources.add().mesh=high
    assert len(s.high_sources)==1 and s.high_sources[0].mesh==high
    s.extrusion=.1
    s.flip_y=True
    if not iteration:
        record("no map",['CANCELLED'],list(op.normal_preview(mode='SHADED')))
    assert op.bake()=={'FINISHED'}
    mat=low.active_material
    image=m.baked_texture(low)[0]
    def state():
        tree=m.preview_shader(m.normal_preview(low)).node_tree
        n=next(n for n in tree.nodes if n.type=='NORMAL_MAP')
        p=next(n for n in tree.nodes if n.type=='BSDF_PRINCIPLED')
        assert p.inputs['Normal'].links[0].from_node==n
        assert n.inputs['Color'].links[0].from_node.operation=='MULTIPLY_ADD'
        return [round(sock.default_value,3) for sock in (n.inputs['Strength'],p.inputs['Metallic'],p.inputs['Roughness'])]
    assert op.normal_preview(mode='SHADED')=={'FINISHED'}
    style=low.blendbake_shading
    op.preview_finish(finish='RESET')
    for key,metal,rough in [('CLAY',0,.72),('GLOSS',0,.18),('METAL',1,.24)]:
        assert op.preview_finish(finish=key)=={'FINISHED'}
        record(key,[1,metal,rough],state())
    style.strength=5
    style.enabled=False
    record('off',[0,1,.24],state())
    style.enabled=True
    record('on',[5,1,.24],state())
    style.tint=(.1,.3,.7)
    style.metallic=.3
    style.roughness=.8
    style.strength=0
    record('custom',[0,.3,.8],state())
    op.normal_preview(mode='RGB')
    record('raw protected',['CANCELLED'],list(op.preview_finish(finish='CLAY')))
    op.normal_preview(mode='SHADED')
    record('switch',[0,.3,.8],state())
    record('original intact',True,mat==low.active_material and image==m.baked_texture(low)[0] and high.blendbake_shading.strength==1)
    op.preview_finish(finish='RESET')
    record('reset',[1,0,.36],state())
    op.normal_preview(mode='SHADED')
    assert op.review(action='DRAFT')=={'FINISHED'}
    op.preview_finish(finish='METAL')
    style.strength=1.7
    assert op.review(action='CHECK')=={'FINISHED'}
    assert op.review(action='BACK')=={'FINISHED'}
    record('draft restored',[1.7,1,.24],state())
    assert bpy.ops.preferences.blendbake_uninstall()=={'FINISHED'}
    record('cleanup',True,not low.modifiers and not hasattr(bpy.types.Object,'blendbake_shading') and not hasattr(bpy.types.Scene,'blendbake'))
print('PASS',len(ledger))

