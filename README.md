# BlendBake for Blender

BlendBake bakes a tangent-space normal map from one or more high-poly meshes onto a low-poly mesh in Blender 5.0 or later.

## Install

Download `BlendBake-1.9.2.zip` from [Releases](../../releases/latest). In Blender, open Preferences > Get Extensions, then choose Install from Disk from the top-right menu and select the ZIP.

Open the 3D Viewport sidebar with N and choose BlendBake in Object Mode.

## One low, multiple high meshes

Select the low mesh and click Set Low. Select multiple high meshes and click Add Selected High. Repeat to append more. Alternatively, choose a collection and click Add Collection. This adds mesh objects in nested collections in the current view layer, skipping the low and duplicates. The list is a snapshot. Add the collection again to include newly created meshes.

Use Slot for individual picks. If you select the low before creating the first slot, BlendBake pins it automatically. Add Selected High fills empty slots before adding new ones. Clear Highs resets the working list without deleting objects or saved groups. Lists longer than ten entries collapse automatically.

## Bake groups

Select meshes named Wheel_low, Wheel_high, Wheel_high_01 and Wheel_high.002, then click Match Selected by Name. Matching ignores case. Each base name needs exactly one low and at least one high. Matching updates matching groups, keeps their saved extrusion, leaves other saved groups in place and loads the first match. Review the group list before baking.

For custom names, build a working list manually and click Save / Update Group. Click a saved group to load it. Save again after changing its sources or Cage Extrusion. The X removes only the saved group. Save the blend file to keep groups.

## Baking

Each low needs an active UV map. Use Auto Fit Cage as a starting point and inspect Preview Bake Errors. Save any cage changes to the group. Bake Normal Map uses the working list. Bake All Groups uses saved groups, with the current resolution, device, flips and PNG folder shared by all groups.

An empty PNG folder packs the map only. Otherwise each low produces a packed image and a PNG named after the low with the suffix _Normal.png. Existing files of the same name are replaced. If a runtime error stops a batch, completed groups and their files remain.

## Normal Preview

After baking, hide overlapping high meshes with Hide High. Choose Shaded for a neutral gray material lit by the viewport, or RGB Map for the unlit texture. Shaded uses the UV map and flipped channel corrections from the completed bake. Switch modes directly or click the active button again to restore the original materials. The preview modifier is disabled for final renders. Solid and Wireframe switch to Material Preview and stay there when you turn the preview off.
