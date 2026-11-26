# Bannerlord Blender Link

Live link between Blender and the Mount & Blade II: Bannerlord Modding Kit editor (v1.5.7).
Press **Send to Bannerlord** in Blender (or turn on *Send on save*): the selected meshes are
exported as binary FBX into your module's `AssetSources`, and the editor reimports them and
refreshes them in the open scene. No manual reimport, no editor restart.

Status: **v0.2, live link not yet tested inside the editor.** The Blender side is tested; the editor side
builds but has not run in the Modding Kit yet.

## Parts
- `blender/bannerlord_blender_link/`: Blender add-on (4.2+, tested headless on 5.3): Send to Bannerlord
  (`__init__.py`), Vanilla Animation preview (`anim_ui.py`, `anim.py`), `.tpac` reader (`tpac.py`).
- `src/`: editor module `BlenderLink` (net472, `MBSubModuleBase`). It does nothing outside
  `bin\Win64_Shipping_wEditor`.

## Install
1. Build: `dotnet build src -c Release -p:GameBin=<game>\bin\Win64_Shipping_Client`
2. Copy `SubModule.xml` to `<game>\Modules\BlenderLink\` and `src\bin\Release\BlenderLink.dll`
   to `<game>\Modules\BlenderLink\bin\Win64_Shipping_wEditor\`.
3. Start the Modding Kit with `BlenderLink` in the module list.
4. Blender: run `tools\make-addon-zip.ps1` (writes `dist\bannerlord_blender_link.zip`), or zip the
   `blender\bannerlord_blender_link` folder yourself (the folder must be the top entry in the zip). Then
   Edit > Preferences > Add-ons > Install from Disk > that zip. In the 3D View sidebar (N) > Bannerlord,
   set your module folder.

The first import of a new mesh is still done once in the editor's Resource Browser (so the
asset gets its material and record); after that every send updates it live.

## Vanilla animation preview
Sidebar (N) > Bannerlord > **Vanilla Animation**: pick a vanilla Bannerlord animation and play it on your own
rigged armature, then scrub the timeline to check weight paint and deformation.

- **Game folder**: add-on preference (also shown in the panel). Empty = `BANNERLORD_DIR`, else the default
  Steam folder. Animations are read from your own install at runtime (`Modules\Native\AssetPackages`:
  `animations.tpac`, `animation_clips.tpac`, `core_game.tpac`). Nothing from the game ships with the add-on,
  and the game files are only read.
- **Refresh catalog** reads the clip list (about 0.5 s). The list shows 35 curated clips (idle, walk, run,
  crouch, jumps, 1H/2H/polearm attacks, shield, bow, crossbow, javelin, kick, deaths, sitting, cheer, rider).
  **All human clips** lists every vanilla human clip (about 5400). The search box matches clip, label and
  animation names.
- **Armature**: empty = the active armature, or the armature of the active skinned mesh.
- **Mode**: *World aim* (default) makes every matched bone point where the vanilla bone points, so a rig with
  a different rest pose (T pose vs A pose), other bone rolls or another size still gets the right pose.
  *World delta* copies each bone's world rotation change from the rest pose. *Local* is for debugging.
- Bones are matched by name with the game's `human_skeleton` (`pelvis`, `l_thigh`, ..., `r_finger0`; case and
  `.001` suffixes ignored). Unmatched bones keep their rest pose relative to their parent; extra bones (a `root`,
  props) are fine. The rig's up and forward axes are found from pelvis/head and feet/toes, so a rig facing -Y
  (Blender convention) or +Y (game) both work. Root motion is scaled to the rig's size.
- **Apply** bakes the clip into an action (one LINEAR key per scene frame) at the scene frame rate, using the
  clip's duration and frame range from the game. **Speed** scales playback, **In place** drops horizontal root
  motion. For looping clips the scene range is set so the loop is seamless. The report line shows matched and
  unmatched bones, scale, frame range and fps.
- **Restore my action** removes the preview and gives back your own action, rotation modes and frame range.
  Applying again replaces the previous preview action (no pile-up in the .blend).
- **Create vanilla skeleton** adds the game's `human_skeleton` as an armature (Z up, faces +Y like in the game),
  as a reference or a test target.

Limits:
- Only the Native module's human animations (`human_skeleton`). DLC, mod and non-human (horse, camel, siege)
  animations are not listed.
- Twist bones are shown as stored. In about 940 vanilla animations (walk, run, many 2H attacks) the
  `*_upperarm_twist1` / `*_foretwist1` bones are not animated at all while the hand turns up to ~120 degrees, so
  the wrist can look twisted on a skinned arm. Whether the game corrects this at runtime is not verified.
  **Distribute forearm twist** (off by default, only used for those animations) moves half of the hand's roll
  into `foretwist1`; the hand itself stays exactly where it was.
- Additive clips (`*_adder`) are hidden: they are layers on top of other animations and look broken alone.
- Horse-dependent clips play without the horse: rider clips sit in the air at saddle height (fine for judging
  hips and knees), mounting clips end up there too.
- In game, locomotion may play faster than the clip's nominal speed (movement speed); use **Speed**.
- NLA tracks on your rig are left alone, so a strip with full influence can hide the preview.
- Blender 4.2/4.3 (before slotted actions) is untested.

## Protocol
TCP `127.0.0.1:52740`, one UTF-8 line per connection, one line back:
- `PING` → `PONG scene|noscene`
- `RELOAD name1 name2 ...` → `OK queued N` (names = meta mesh names, `[A-Za-z0-9_.-]`)

The module then calls `Utilities.CheckResourceModifications()` (engine reimports changed
AssetSources files) and, after a short wait, swaps every matching meta mesh in the open scene
for a fresh copy (`MetaMesh.GetCopy`).

## Naming
Objects `foo`, `foo.lod1`, `foo_lod2` go into one file `foo.fbx` = meta mesh `foo`.

## Tests (no Modding Kit needed)
- `tests\run-harness.ps1` also builds the add-on zip and installs it into an isolated Blender user folder, then
  runs `tests\test_tpac_reader.py` and `tests\blender_anim_e2e.py` on the real game data (skipped when the game
  is not installed): the vanilla skeleton's walk against an independent forward-kinematics computation, an
  artist-like rig (T pose, other rolls, 1.1x, extra root, missing neck, facing -Y) with a skinned mesh, all 35
  curated clips, Restore and re-apply. `blender_anim_e2e.py -- --out <dir>` also renders Workbench contact sheets.
- `tests\run-harness.ps1`: loads the real `BlenderLink.dll` from a folder named `Win64_Shipping_wEditor`,
  checks the protocol, timeouts, slow clients, job queue and unload, then runs the real add-on in headless
  Blender against it (LOD grouping, hidden LODs, Edit Mode, temp files).
- `tests\run-ingame.ps1`: starts the normal game client with the `BlenderLinkTest` module, which runs the
  module's real mesh swap and tick path on a scene in the running engine and writes `result.txt`.
  Close Bannerlord first; Steam must be running.

Not covered without the editor: whether `CheckResourceModifications()` really reimports a changed FBX in
the Modding Kit, and whether the 1.5 s wait is long enough.
