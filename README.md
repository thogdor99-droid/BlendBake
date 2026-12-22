# BlendBake for Blender

BlendBake bakes a tangent-space normal map from one or more high-poly meshes onto a low-poly mesh in Blender 5.0 or later.

## Install

Download `BlendBake-2.5.0.zip` from [Releases](https://github.com/thogdor99-droid/blendbake-blender/releases/latest). In Blender, open Preferences > Get Extensions, then choose Install from Disk from the top-right menu and select the ZIP.

Open the 3D Viewport sidebar with N and choose BlendBake in Object Mode.

## Sidebar workflow

In narrow sidebars, Add Selected High, Anti-Aliasing and PNG Folder appear as Add High, AA and PNG.

Expand Meshes, Cage, Bake or Normal Preview as needed. Open Collection in Meshes to import multiple high meshes. Advanced Fit in Cage contains the minimum distance and adaptive cage tools. The Bake section includes the draft resolution and Quick Bake above Bake Normal Map. Use Normal Preview to inspect shading, the RGB map or Check Bake results. Expand Bake Groups for saved pairs, name matching and batch baking.

## One low, multiple high meshes

Select the low mesh and click Set Low. Select multiple high meshes and click Add Selected High. Repeat to append more. Alternatively, choose a collection and click Add Collection. This adds mesh objects in nested collections in the current view layer, skipping the low and duplicates. The list is a snapshot. Add the collection again to include newly created meshes.

Use Slot for individual picks. If you select the low before creating the first slot, BlendBake pins it automatically. Add Selected High fills empty slots before adding new ones. Clear Highs empties the current list, including the linked group. The group itself and the mesh objects remain. Lists longer than ten entries collapse automatically.

## Bake groups

Select meshes named Wheel_low, Wheel_high, Wheel_high_01 and Wheel_high.002, then click Match Selected by Name. Matching ignores case. Each base name needs exactly one low and at least one high. Matching updates matching groups, keeps their saved extrusion, leaves other saved groups in place and loads the first match. Review the group list before baking.

For custom names, build a working list manually and click Save / Update Group. Click a saved group to load it. When Auto-update shows the low name, edits to the high list and uniform Cage Extrusion update that group immediately. New Group detaches the list. Use the selection and eye buttons beside a mesh to select it or toggle visibility. Select All selects the pair with the low active. Solo Group temporarily hides unrelated meshes. Exit Solo restores visibility and selection. The X removes only the saved group. Save the blend file to keep groups.

## Bake Engine

Fast is the default for new settings. It projects geometric normals on multiple CPU threads with Blender's bundled Embree 4 on Windows x64. It works for Quick Bake, Bake and groups. Adaptive Cage uses this accelerator automatically, with the original CPU implementation as a fallback.

For uniform cages, apply scale to the low mesh to use Fast. If the low has non-unit scale or the accelerator cannot load, BlendBake uses the scene Cycles device. Select Scene, CPU or GPU for Cycles when you need shader effects, render-only geometry or Cycles padding. Fast uses evaluated viewport meshes and island edge padding. Results can differ near UV seams, intersections and hard edges. Existing scenes may retain their saved engine.

To rebuild the included library on Windows x64 with Zig 0.13, run `zig cc -march=x86_64 -s -O3 -shared -o bbfast.dll bbfast.c` in the extension directory.

## Anti-Aliasing

Select Fast and choose an AA mode below Bake Engine. Quick Bake, final baking and groups use the same setting. Adaptive Cage also supports AA. Cycles modes for uniform cages use their own sampling. Keep AA Off for the original fallback behavior if the native library is unavailable or low scale is unapplied.

- Off (default) keeps one center sample per pixel.
- 2x, 4x and 8x take fixed subpixel samples. Use 8x for fine grooves or thin ridges.
- Adaptive starts with one center sample and resamples at 8x around changes in UV coverage, ray hits or normals differing by about five degrees. Very thin details between pixel centers may escape detection.

Samples within one UV island are averaged as tangent-space vectors and normalized before padding. Missed rays contribute a flat normal. Leave space between UV islands. A pixel shared by multiple islands can represent only one of them.

## Quick Bake and Check Bake

1. Set the low, add the high meshes, and adjust the cage. Choose 512 or 1K in Bake Review, then click Quick Bake. This uses the current device and channel flips for a uniform cage, or the CPU for an adaptive cage. The shaded draft uses a temporary viewport material. It leaves the final material, resolution and PNG untouched.
2. Use Hide High if the sources cover the low. Turn off cage and live error overlays for an unobstructed view. Show the low in Material Preview or Rendered mode.
3. Click Check Bake to inspect the displayed draft. Without a draft it reads the final BlendBake image. It samples up to a 512 by 512 grid inside the active bake UV tile and shows counts on the sidebar.
4. Choose Back to Draft to see the same draft again. Close Review removes temporary display data. A successful final bake closes the review automatically. Use Bake Normal Map for the final 2K or 4K output.

| Color | Meaning | What to check |
| --- | --- | --- |
| Red | Projection missed all sources | Source visibility, cage coverage and mesh alignment |
| Orange | Projection hit a back face | Winding, thin parts and overlapping shells |
| Purple | Suspect decoded normal on a front-facing hit | Texture contents, flipped channels and surface orientation |
| Dark gray | No issue detected at this sample | Inspect fine details in the final map |

The color preview is a snapshot. Red and orange come from ray tests against the current geometry and cage. They estimate projection issues and do not record actual Cycles hits. Purple uses the stored channel convention and flags nonfinite values, a vector length outside 0.9 to 1.1 or a decoded Z below -0.01. A flat normal alone is valid. Each UV sample counts once. Overlapping UVs share the same color. Small defects between samples may be missed. After changing the source, cage or UVs, bake again before comparing results.

## Baking

Each low needs an active UV map. Use Auto Fit as a starting point and inspect Bake Errors. Bake Normal Map uses the working list. Bake All Groups uses saved groups, with the current resolution, device, flips and PNG folder shared by all groups.

An empty PNG folder packs the map only. Otherwise each low produces a packed image and a PNG named after the low with the suffix _Normal.png. Existing files of the same name are replaced. If a runtime error stops a batch, completed groups and their files remain.

## Adaptive Cage

Create Adaptive Cage starts with the uniform extrusion. Smart Auto Fit adjusts individual low vertex distances using high surface samples. The result is an estimate. Thin details, concave areas and intersecting shells can still produce errors. Inspect the cage and Bake Errors before baking. Refit after changing the high meshes. Distances are stored on the low object in the blend file. Refit or reset after topology changes.

Show the low mesh and start Cage Brush. Left drag pushes vertices outward. Hold Ctrl to pull inward, Shift to smooth or Alt to restore the original fit locally. Enter commits and Esc cancels. Radius and step use low mesh local units. Increase the radius if no vertices are within reach. Smooth affects the entire cage. Restore Fit undoes all brush edits since creation or fitting. Return to Uniform Cage removes the adaptive data.

Adaptive baking uses a CPU ray caster with evaluated viewport meshes and the low UV tangent frame. It samples geometric normals including corner normals. Shader bump and displacement effects are excluded. Use non-overlapping UV islands in the 0-1 tile. Missed rays leave a flat normal. Baking is synchronous. Large jobs can temporarily block interaction.

## Normal Preview

Hide overlapping high meshes with Hide High. Choose Shaded after baking or run Quick Bake to inspect a draft. Both use a temporary viewport shader with the UV map and channel corrections from the bake. RGB Map displays the unlit texture.

Choose Clay, Gloss or Metal, then adjust color, roughness and metallic response. Toggle Use Normal Map for a direct comparison under the same light. Normal Strength at 1 shows the baked result. Higher values exaggerate detail for inspection. Reset restores the neutral gray material and strength 1. Settings are stored per low mesh object. The preview controls leave the baked image and original materials untouched.

In Material Preview with Scene World off, rotate the studio light and adjust its intensity to check highlights. These are Blender viewport settings and stay in effect after closing the preview. Click the active mode again to remove the preview or use Close Review for a draft. The preview modifier is disabled for final renders.


## Sidebar screenshots

![Shaded preview](docs/BlendBake-2.5.0-UI.png) ![Cage settings](docs/BlendBake-2.5.0-Cage.png)
