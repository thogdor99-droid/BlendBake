# BlendBake

Bake tangent-space normal maps from high-poly meshes onto low-poly meshes in Blender. Preview the shading, inspect the cage and save 2K or 4K PNGs directly from the 3D Viewport.

**[Download BlendBake 2.9.0 for Blender](https://github.com/thogdor99-droid/BlendBake/releases/download/v2.9.0/BlendBake-2.9.0.zip)** · [Release notes](https://github.com/thogdor99-droid/BlendBake/releases/tag/v2.9.0) · [User guide](blendbake/README.md)

## Install

1. Download `BlendBake-2.9.0.zip` above and keep it zipped. GitHub's automatic source archives have a different folder layout.
2. In Blender 5.0 or later, open **Edit > Preferences > Get Extensions**. From the upper-right menu, choose **Install from Disk** and select the ZIP.
3. Enter Object Mode in the 3D Viewport, press **N** and open **BlendBake**.

Tested with Blender 5.0.0 on Windows x64. **Bake by Name** uses the Windows x64 Fast backend. For other platforms, use **Manual** with Cycles.

## Bake by Name

Use **Meshes > Bake by Name**, leave **Matching** on **Auto** and click **Match by Name**. BlendBake pairs low and high meshes within each collection branch. This keeps repeated part names separate across assets.

| Collection | Meshes | Output with By Group |
| --- | --- | --- |
| Car_A | `Bolt_low`, `Bolt_high`, `Bolt_high_02` | `Car_A_Bolt_Normal.png` |
| Car_B | `Bolt_low.001`, `Bolt_high.001` | `Car_B_Bolt_Normal.png` |

Choose **By Group** for a separate map per group or keep **By Material** for shared textures. Review the groups, set the PNG folder and run **Check Sets** before baking. Use **Bake All** for the first pass and **Rebake Changed** after edits.

![Two bolt groups in separate collections with their own normal maps in Blender](docs/BlendBake-2.9.0-UI.png)

## Manual pairing

Select the low mesh first, then Shift-select one or more high meshes. Click **Set Pair**. Use **Auto Fit** and **Quick Bake** to inspect the projection before clicking **Bake Normal Map**. Enable **Auto Assign Normal** to connect the result to the low mesh's materials.

See the [user guide](blendbake/README.md) for cage editing, sampling, material assignment, shared textures and shading previews.

## License

BlendBake is licensed under [GPL-3.0-or-later](https://www.gnu.org/licenses/gpl-3.0.html).
