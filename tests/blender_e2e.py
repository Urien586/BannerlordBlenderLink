"""Headless-Blender end-to-end test of the real add-on against a live listener on 127.0.0.1:52740.

Run (see tests/run-harness.ps1):
  blender --background --factory-startup --python tests/blender_e2e.py -- <moduleDir> [--blocker]

--blocker: hold an idle raw connection to the port while pushing, to measure how the add-on's 2 s
read timeout interacts with the module's listener.
Prints E2E_* lines; exit code 1 if any hard check fails.
"""
import os
import socket
import sys
import time

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blender"))
import bannerlord_blender_link as m  # noqa: E402

args = sys.argv[sys.argv.index("--") + 1:]
module_dir = args[0]
blocker = "--blocker" in args
fails = []


def check(name, ok, detail):
    print(("E2E_PASS " if ok else "E2E_FAIL ") + name + " :: " + detail, flush=True)
    if not ok:
        fails.append(name)


m.register()
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_cube_add()
bpy.context.object.name = "bl_test_box"
bpy.ops.mesh.primitive_ico_sphere_add(location=(3, 0, 0))
bpy.context.object.name = "bl_test_box.lod1"
bpy.ops.mesh.primitive_cylinder_add(location=(6, 0, 0))
bpy.context.object.name = "bl_test_pillar"
bpy.ops.object.select_all(action="SELECT")
bpy.context.scene.bl_link.module_dir = module_dir

try:
    ping = m.send("PING")
except OSError as e:
    ping = "OSERROR %s" % e
print("E2E_INFO PING reply = %r" % ping, flush=True)

held = None
if blocker:
    held = socket.create_connection(("127.0.0.1", m.PORT), timeout=2.0)
    time.sleep(0.2)

t0 = time.time()
names, reply = m.push(bpy.context)
dt = time.time() - t0
print("E2E_INFO push -> names=%s reply=%r in %.2fs" % (names, reply, dt), flush=True)
if held:
    held.close()

if blocker:
    check("blocker run: push got a real reply", reply.startswith("OK queued"), "reply=%r (add-on timeout is 5.0 s)" % reply)
    sys.exit(1 if fails else 0)

check("metamesh names grouped (lod1 folded into box)", names == ["bl_test_box", "bl_test_pillar"], repr(names))
check("Blender got OK queued 2", reply == "OK queued 2", repr(reply))

out = os.path.join(module_dir, "AssetSources", "blender_link")
MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"
for n, want, notwant in (("bl_test_box", [b"bl_test_box", b"bl_test_box.lod1"], [b"bl_test_pillar"]),
                         ("bl_test_pillar", [b"bl_test_pillar"], [b"bl_test_box"])):
    p = os.path.join(out, n + ".fbx")
    ok = os.path.isfile(p)
    data = open(p, "rb").read() if ok else b""
    check(n + ".fbx exists and is binary FBX", ok and data.startswith(MAGIC), "size=%d head=%r" % (len(data), data[:23]))
    check(n + ".fbx contains expected objects", all(w in data for w in want) and not any(x in data for x in notwant),
          "wanted %s, unwanted %s" % (want, notwant))
check("PING answered", ping.startswith("PONG"), repr(ping))

# Partial LOD selection with LOD0 hidden: the file must still hold every LOD, and hide/selection come back.
box, lod1 = bpy.data.objects["bl_test_box"], bpy.data.objects["bl_test_box.lod1"]
os.remove(os.path.join(out, "bl_test_box.fbx"))
box.hide_set(True)
for o in bpy.context.view_layer.objects:
    o.select_set(o is lod1)
bpy.context.view_layer.objects.active = lod1
names, reply = m.push(bpy.context)
data = open(os.path.join(out, "bl_test_box.fbx"), "rb").read()
check("partial LOD push exports the whole group", names == ["bl_test_box"] and b"bl_test_box.lod1" in data and b"bl_test_box" in data.replace(b"bl_test_box.lod1", b""),
      "names=%r reply=%r" % (names, reply))
check("hidden LOD0 hidden again, selection restored", box.hide_get() and lod1.select_get() and not box.select_get(),
      "box hidden=%s lod1 sel=%s box sel=%s" % (box.hide_get(), lod1.select_get(), box.select_get()))
box.hide_set(False)

# Edit Mode push: must leave Edit Mode and export, not fail on operator poll.
pillar = bpy.data.objects["bl_test_pillar"]
for o in bpy.context.view_layer.objects:
    o.select_set(o is pillar)
bpy.context.view_layer.objects.active = pillar
bpy.ops.object.mode_set(mode="EDIT")
try:
    names, reply = m.push(bpy.context)
    check("push works from Edit Mode", names == ["bl_test_pillar"] and reply.startswith("OK queued"), "names=%r reply=%r" % (names, reply))
except Exception as e:
    check("push works from Edit Mode", False, repr(e))

# Case-only duplicate names go to one group (one file on Windows).
bpy.ops.mesh.primitive_cube_add(location=(9, 0, 0))
bpy.context.object.name = "BL_TEST_PILLAR"
for o in bpy.context.view_layer.objects:
    o.select_set(o.name.lower() == "bl_test_pillar")
names, reply = m.push(bpy.context)
check("case-only duplicates form one meta mesh", len(names) == 1, repr(names))
check("long names capped at 128", len(m.meta_mesh_name("x" * 250)) == 128, str(len(m.meta_mesh_name("x" * 250))))

left = [f for f in os.listdir(out) if f.endswith(".part") or f.endswith(".tmp.fbx")]
check("no temp files left behind", not left, repr(left))
sys.exit(1 if fails else 0)
