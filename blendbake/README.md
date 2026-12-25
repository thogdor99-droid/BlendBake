# BlendBake

Open the 3D Viewport sidebar with N and choose BlendBake in Object Mode.

## Bake by Name

Choose **Meshes > Bake by Name** in Object Mode. This workflow uses Fast projection on Windows x64, independently of the manual Cycles device. Apply scale to each low before baking. Use editable meshes in the current view layer, with render visibility enabled and active UVs in the 0-1 tile. If you need Cycles or a different platform, use Manual.

### Match meshes

1. Choose **Scene** for the current view layer, **Collection** for one branch including its children, or **Selected** for a working selection. Click **Match by Name** to replace the list. In Selected mode, Auto Sync retains matched objects while you add selections. Manual pairs and saved groups remain separate.
2. Leave **Matching** on **Auto** to separate duplicate names by collection. Within a branch, `Body_low`, `Body_low.001`, `Body_high_02` and `Body_high.001.002` make one group with two lows and two highs. `Body_01_low` belongs to a separate group. Object matching ignores case. Edit the suffixes for other conventions. **Name Only** restores global matching across the scope.
3. **Auto Sync** tracks object and collection renames, moves and membership changes. Turn it off to freeze the list. Refresh manually if a matched object moves or changes groups. Unmatched names are ignored.
4. Click a group to inspect its first low or expand **Groups** to choose a particular low. The arrow selects the group. **Solo Group** isolates its members. **Exit Solo** restores visibility. Show Cage, Bake Errors and Quick Bake operate on the inspected low. Auto Fit Each Low estimates a uniform distance per low. Existing adaptive cages take priority.

With **Auto** and **By Group**, the following collections produce separate maps even when the meshes occupy exactly the same space.

| Collection | Objects | PNG |
| --- | --- | --- |
| Car_A | Bolt_low, Bolt_high, Bolt_high_02 | Car_A_Bolt_Normal.png |
| Car_B | Bolt_low.001, Bolt_high.001 | Car_B_Bolt_Normal.png |
| Weapon / Low and Weapon / High | Body_low and Body_high | Weapon_Body_Normal.png |

Direct sibling folders named Low and High, LowPoly and HighPoly, LP and HP, or matching pairs such as Body_Low and Body_High share their parent's matching scope. Unrelated branches stay separate. **Ambiguous collection** means a mesh belongs to several candidate branches, competing role folders contain the same base, or the suffix conflicts with the folder. Expand Groups to see the objects. Narrow the scope to one collection, fix the links or rename the folders before baking.

### Choose outputs and bake

- **By Material** is the default. The resolution beside a material overrides the global 2K or 4K setting. **By Group** writes one map per matched group. The scene root, default Collection and Name Only use the bare base name. **By Object** writes one per low and **Single Texture** writes one atlas. Each low always projects from its own matched highs.
- Run **Check Sets** first. Low surfaces need triangles or quads for tangents. For larger polygons, add a Triangulate modifier. Check UV Overlap samples triangle interiors on a 512-square grid and can miss very small intersections. Disable it only for intentional stacking, where later projections can replace earlier pixels.
- **Bake Group** writes all outputs used by the inspected group. When another matched group contributes to the same material or atlas, BlendBake rebuilds the entire shared image. Include every contributor in the scope when baking shared textures.
- **Rebake Changed** compares evaluated meshes, transforms, normals, UVs, material slots, cage and bake settings against records stored on the packed images. It checks PNG paths, sizes and modification times and restores missing outputs. The comparison runs on demand. Saving the blend file retains the records. Maps without a record are baked on the first run. Use Bake Group or Bake All to force a fresh result.
- **Bake All** processes all outputs. **Skip Invalid Groups** allows Bake All Valid to skip missing or ambiguous groups and missing UVs. Duplicate output names, invalid UV bounds, UV overlaps and incomplete shared maps still stop the bake.
- **Auto Assign Normal** connects each output to its material and creates missing materials by group. Materials shared outside the batch or requiring different outputs are copied. When UV names differ on a shared material, make the active UV the render UV on each low. Shaded, RGB Map and Check Bake respect separate face materials. Successful assignment closes previews on affected lows. With assignment disabled, packed images stay in the file without changing the material slots.

For example, Body_low and Door_low can share M_Paint. They receive details from Body_high and Door_high respectively and write M_Paint_Normal.png together. If Door_low also uses M_Glass, only its glass faces write M_Glass_Normal.png. Different outputs can reuse the same UV coordinates. Leave PNG empty to pack only. Existing files with the same names are replaced. A runtime failure can leave files already written on disk.

## Manual workflow

In **Meshes > Manual**, select the low mesh by itself, then hold Shift and select one or more high meshes. Check the low name and high count on **Set Pair** and click it. This pins the selection for Quick Bake or Bake Normal Map, even if you deselect or hide the meshes. No naming convention is required.

**Set Pair** replaces the working list and detaches it from any saved group. Switching to a low with a saved group restores its uniform extrusion and keeps the highs you just selected. Changing only the highs preserves the current extrusion. A new low keeps the current value and shows a reminder to check it or run **Auto Fit**. Adaptive cages stay on their own low. Use **Save / Update Group** to save the pair and distance. Use **Add Selected High** to append sources.

Blender does not provide a complete click history. With two meshes and no remembered first selection, the active mesh is treated as the high. For larger selections with no known low, the current list stays intact. Select the low alone and Shift-select the highs again, or use **Set Low** and **Add Selected High**.

In narrow sidebars, Add Selected High, Anti-Aliasing and PNG Folder appear as Add High, AA and PNG.

Expand Meshes, Cage, Bake or Normal Preview as needed. Open Collection in Meshes to import multiple high meshes. Advanced Fit in Cage contains the minimum distance and adaptive cage tools. The Bake section includes the draft resolution and Quick Bake above Bake Normal Map. Use Normal Preview to inspect shading, the RGB map or Check Bake results. Expand Bake Groups for saved pairs, name matching and batch baking.

## One low, multiple high meshes

Select the low mesh and click Set Low. Select multiple high meshes and click Add Selected High. Repeat to append more. Alternatively, choose a collection and click Add Collection. This adds mesh objects in nested collections in the current view layer, skipping the low and duplicates. The list is a snapshot. Add the collection again to include newly created meshes.

Use Slot for individual picks. If you select the low before creating the first slot, BlendBake pins it automatically. Add Selected High fills empty slots before adding new ones. Clear Highs empties the current list, including the linked group. The group itself and the mesh objects remain. Lists longer than ten entries collapse automatically.

## Manual bake groups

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

## Check before baking

In Manual mode, click **Check** beside **Quick Bake** to inspect the working pair without creating an image or writing a PNG. BlendBake checks the source list, evaluated geometry, the low's active UVs, Fast AA scale requirements and the output path. Missing UVs, a fully collapsed UV map, UVs outside the 0–1 tile or a conflicting folder path stop the final bake. A blank PNG folder keeps the image in Blender.

The interactive **Bake Normal Map** and **Bake All Groups** buttons run these checks before writing. If the 512 × 512 grid detects stacked UVs or a destination PNG already exists, choose **Cancel** to review the setup or **Bake Anyway** to proceed. Very small overlaps may fall between samples. Scripts that call the operator directly in execute mode skip the overlap scan and confirmation dialog. Bake by Name has separate output and overlap controls.

## Quick Bake and Check Bake

1. Set the low, add the high meshes, and adjust the cage. Choose 512 or 1K in **Bake**, then click **Quick Bake**. This uses the current device and channel flips for a uniform cage, or the CPU for an adaptive cage. The shaded draft uses a temporary viewport material. It leaves the final material, resolution and PNG untouched.
2. The review shows the low, hides its source meshes in the current view layer and pauses the cage and live error overlays. Solid and Wireframe views switch to Material Preview. Inspect the result under **Normal Preview**. Changing the preview finish or strength leaves the draft valid.
3. Click Check Bake to inspect the displayed draft. Without a draft it reads the final BlendBake image. It samples up to a 512 by 512 grid inside the active bake UV tile and shows counts on the sidebar.
4. Choose **Back to Draft** to see the same draft again. **Close Review** removes the temporary display data and restores the previous mesh visibility, overlays and viewport shading. Switching pairs or completing the final bake on this low also closes the review.

**Inputs changed** means the snapshot may be out of date. Run Quick Bake again after edits to meshes, UVs, transforms, the cage or sampling options. The reminder tracks mesh updates and selected settings. Some modifier, shader and procedural changes can go undetected.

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
