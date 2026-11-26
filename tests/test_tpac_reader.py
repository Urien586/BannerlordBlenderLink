"""Checks blender/bannerlord_blender_link/tpac.py against the real game install (read-only).

    python tests\\test_tpac_reader.py [game_dir]
    blender --background --factory-startup --python tests\\test_tpac_reader.py -- [game_dir]

Game dir: argument, else BANNERLORD_DIR, else the default Steam path. Skips (exit 0)
when the game is not installed. Exit code = number of failed checks.
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "blender", "bannerlord_blender_link"))
import tpac as bt  # noqa: E402

DEFAULT = r"C:\Program Files (x86)\Steam\steamapps\common\Mount & Blade II Bannerlord"
if "--python" in sys.argv:  # inside Blender: own args come after "--"
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
else:
    args = sys.argv[1:]
game = args[0] if args else os.environ.get("BANNERLORD_DIR", DEFAULT)
fails = 0


def check(label, ok, detail=""):
    global fails
    fails += not ok
    print("%s %s %s" % ("PASS" if ok else "FAIL", label, detail))


# LZ4 block with an overlapping match: literal "ab", then offset 2, length 6 -> "abababab"
check("lz4 overlap", bt.lz4_block_decompress(bytes([0x22, 0x61, 0x62, 0x02, 0x00]), 8) == b"abababab")
try:
    bt.lz4_block_decompress(bytes([0x22, 0x61, 0x62, 0x05, 0x00]), 8)
    check("lz4 rejects bad offset", False)
except ValueError:
    check("lz4 rejects bad offset", True)

if not os.path.isfile(os.path.join(bt.asset_dir(game), "animations.tpac")):
    print("SKIP game not found at %s" % game)
    sys.exit(0)

t = time.perf_counter()
pkg, item = bt.find_human_skeleton(game)
skel = bt.read_skeleton(pkg, item)
bones = skel["bones"]
check("human skeleton has 28 bones", len(bones) == 28, "(%d)" % len(bones))
check("bone 0 is pelvis, root", bones[0]["name"] == "pelvis" and bones[0]["parent"] == -1)
check("parents precede children", all(-1 <= b["parent"] < i for i, b in enumerate(bones)))
check("rest M44 fixed to 1", all(b["rest"][3][3] == 1.0 for b in bones))

cat = bt.find_human_catalog(game)
clips = {c["name"]: c for c in cat["clips"]}
check("catalog has thousands of human clips", len(clips) > 3000, "(%d)" % len(clips))
walk = clips.get("walk_forward_1h")
check("walk_forward_1h in catalog", walk is not None)
if walk:
    check("walk_forward_1h master", walk["master_name"] == "anim_walk_forward_onehanded")
    check("walk_forward_1h range 1-37, 1.4 s",
          (walk["src_from"], walk["src_to"]) == (1, 37) and abs(walk["duration_s"] - 1.4) < 1e-6)
    apkg, aitem = bt.find_master(game, walk["master_guid"])
    check("clip master resolves", aitem is not None)
    anim = bt.read_animation(apkg, aitem)
    check("walk drives 28 bones of human_skeleton",
          len(anim["bones"]) == 28 and anim["skeleton_guid"] == bt.HUMAN_SKELETON_GUID)
    check("walk has 38 rotation keys per bone at frames 0..37",
          all(b["rot_times"] == [float(i) for i in range(38)] for b in anim["bones"]))
    check("walk root position track has 38 keys", len(anim["root_pos"]["times"]) == 38)
    err = max(abs(math.sqrt(sum(c * c for c in q)) - 1) for b in anim["bones"] for q in b["rot_quats"])
    check("walk quaternions are unit", err < 1e-5, "(max err %.1e)" % err)
unresolved = [c["name"] for c in cat["clips"] if c["master_guid"] not in cat["masters"]]
check("every catalog clip has its master", not unresolved, str(unresolved[:3]))
print("took %.1f s" % (time.perf_counter() - t))
sys.exit(fails)
