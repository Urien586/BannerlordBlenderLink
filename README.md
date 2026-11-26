# Bannerlord Blender Link

Live link between Blender and the Mount & Blade II: Bannerlord Modding Kit editor (v1.5.7).
Press **Send to Bannerlord** in Blender (or turn on *Send on save*): the selected meshes are
exported as binary FBX into your module's `AssetSources`, and the editor reimports them and
refreshes them in the open scene. No manual reimport, no editor restart.

Status: **v0.1, not yet tested inside the editor.** The Blender side is tested; the editor side
builds but has not run in the Modding Kit yet.

## Parts
- `blender/bannerlord_blender_link.py`: Blender add-on (4.2+, tested headless on 5.3).
- `src/`: editor module `BlenderLink` (net472, `MBSubModuleBase`). It does nothing outside
  `bin\Win64_Shipping_wEditor`.

## Install
1. Build: `dotnet build src -c Release -p:GameBin=<game>\bin\Win64_Shipping_Client`
2. Copy `SubModule.xml` to `<game>\Modules\BlenderLink\` and `src\bin\Release\BlenderLink.dll`
   to `<game>\Modules\BlenderLink\bin\Win64_Shipping_wEditor\`.
3. Start the Modding Kit with `BlenderLink` in the module list.
4. Blender: Edit > Preferences > Add-ons > Install from Disk > `bannerlord_blender_link.py`.
   In the 3D View sidebar (N) > Bannerlord, set your module folder.

The first import of a new mesh is still done once in the editor's Resource Browser (so the
asset gets its material and record); after that every send updates it live.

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
- `tests\run-harness.ps1`: loads the real `BlenderLink.dll` from a folder named `Win64_Shipping_wEditor`,
  checks the protocol, timeouts, slow clients, job queue and unload, then runs the real add-on in headless
  Blender against it (LOD grouping, hidden LODs, Edit Mode, temp files).
- `tests\run-ingame.ps1`: starts the normal game client with the `BlenderLinkTest` module, which runs the
  module's real mesh swap and tick path on a scene in the running engine and writes `result.txt`.
  Close Bannerlord first; Steam must be running.

Not covered without the editor: whether `CheckResourceModifications()` really reimports a changed FBX in
the Modding Kit, and whether the 1.5 s wait is long enough.
