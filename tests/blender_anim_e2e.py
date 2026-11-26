"""Vanilla Animation on REAL game data in headless Blender (reads the game install, never writes it).

    blender --background --factory-startup --python tests/blender_anim_e2e.py -- [game_dir] [--out DIR]

Game dir: argument, else BANNERLORD_DIR, else the default Steam path; SKIP (exit 0) when missing.
--out DIR also renders Workbench contact sheets there. Prints ANIM_PASS / ANIM_FAIL / ANIM_INFO lines;
exit code = number of failed checks.
"""
import bisect
import math
import os
import sys
import time

import numpy as np
import bpy
from mathutils import Matrix, Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "blender"))
import bannerlord_blender_link as addon  # noqa: E402
from bannerlord_blender_link import anim, tpac  # noqa: E402

DEFAULT = r"C:\Program Files (x86)\Steam\steamapps\common\Mount & Blade II Bannerlord"
args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
out_dir = args[args.index("--out") + 1] if "--out" in args else None
pos = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--out")]
game = pos[0] if pos else os.environ.get("BANNERLORD_DIR", DEFAULT)
if not os.path.isfile(os.path.join(tpac.asset_dir(game), "animations.tpac")):
    print("ANIM_SKIP game not found at %s" % game)
    sys.exit(0)
os.environ["BANNERLORD_DIR"] = game  # the add-on's fallback when no preference is set (not installed as add-on here)

fails = []


def check(name, ok, detail=""):
    print(("ANIM_PASS " if ok else "ANIM_FAIL ") + name + " :: " + detail, flush=True)
    if not ok:
        fails.append(name)


def info(text):
    print("ANIM_INFO " + text, flush=True)


T0 = time.perf_counter()
addon.register()
scn = bpy.context.scene
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
scn.render.fps, scn.render.fps_base = 24, 1.0
wm = bpy.context.window_manager.bl_anim_list
FEET = ("l_foot", "l_toe0", "r_foot", "r_toe0")


def select_clip(name):
    names = [it.name for it in wm.items]
    wm.index = names.index(name)


def heads(rig, frames):
    """{bone: (F, 3) pose head positions in armature space}."""
    out = {b.name: [] for b in rig.pose.bones}
    for f in frames:
        scn.frame_set(f)
        for pb in rig.pose.bones:
            out[pb.name].append(tuple(pb.head))
    return {k: np.array(v) for k, v in out.items()}


def skin_mesh(rig, name):
    """A 4-sided tube from every bone to each child, rigidly weighted, coloured per bone."""
    me = bpy.data.meshes.new(name)
    ob = bpy.data.objects.new(name, me)
    scn.collection.objects.link(ob)
    rng = np.random.default_rng(3)
    verts, faces, groups = [], [], []
    for b in rig.data.bones:
        if b.name == "root":  # a root bone at the origin carries no mesh in real rigs
            continue
        for c in b.children or []:
            h, t = np.array(b.head_local), np.array(c.head_local)
            d = t - h
            L = np.linalg.norm(d)
            if L < 1e-4:
                continue
            y = d / L
            x = np.cross(y, [0, 0, 1.0] if abs(y[2]) < .9 else [1.0, 0, 0]); x /= np.linalg.norm(x)
            z = np.cross(x, y)
            r = min(0.03, L * 0.25)
            base = len(verts)
            for tt in (0.05, 0.5, 0.95):
                for cx, cz in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
                    verts.append(h + d * tt + (x * cx + z * cz) * r)
                    groups.append(b.name)
            for ring in range(2):
                for k in range(4):
                    a, bb = base + ring * 4 + k, base + ring * 4 + (k + 1) % 4
                    faces.append((a, bb, bb + 4, a + 4))
    me.from_pydata([tuple(v) for v in verts], [], faces)
    for b in rig.data.bones:
        ob.vertex_groups.new(name=b.name)
    for vi, g in enumerate(groups):
        ob.vertex_groups[g].add([vi], 1.0, "REPLACE")
    col = me.color_attributes.new("c", "FLOAT_COLOR", "POINT")
    colr = {b.name: tuple(rng.random(3) * 0.6 + 0.35) for b in rig.data.bones}
    for vi, g in enumerate(groups):
        col.data[vi].color = (*colr[g], 1)
    ob.modifiers.new("Armature", "ARMATURE").object = rig
    ob.parent = rig
    return ob


# ------------------------------------------------------------ independent oracle: raw keys -> FK with mathutils
def _key(times, vals, t, rot):
    if t <= times[0]:
        v = vals[0]
    elif t >= times[-1]:
        v = vals[-1]
    else:
        k = bisect.bisect_right(times, t) - 1
        u = (t - times[k]) / (times[k + 1] - times[k])
        if rot:
            return Quaternion(vals[k]).slerp(Quaternion(vals[k + 1]), u)
        return Vector(vals[k][:3]).lerp(Vector(vals[k + 1][:3]), u)
    return Quaternion(v) if rot else Vector(v[:3])


def oracle_heads(skel_d, a, ts):
    rest = [Matrix(b["rest"]).transposed() for b in skel_d["bones"]]
    res = []
    for t in ts:
        W = []
        for i, b in enumerate(skel_d["bones"]):
            tr = a["bones"][i]
            L = _key(tr["rot_times"], tr["rot_quats"], t, True).to_matrix().to_4x4()
            L.translation = rest[i].translation
            if i == 0 and a["root_pos"]["times"]:
                L.translation = L.translation + _key(a["root_pos"]["times"], a["root_pos"]["values"], t, False)
            W.append(L if b["parent"] < 0 else W[b["parent"]] @ L)
        res.append([tuple(w.translation) for w in W])
    return np.array(res)


# ============================================================ (a) vanilla skeleton + walk_forward_1h via the operators
print("=== (a) vanilla skeleton, walk_forward_1h")
t = time.perf_counter()
r = bpy.ops.bl_link.anim_refresh()
info("refresh %s in %.2f s: %s" % (r, time.perf_counter() - t, wm.report))
check("curated list shows all 35 curated clips", len(wm.items) == 35, "%d items" % len(wm.items))
wm.show_all = True
n_all = len(wm.items)
gd = anim.game_data(game)
n_add = sum(anim.is_additive(c) for c in gd.clips.values())
check("'All human clips' lists every keyed non-additive human clip", n_all == len(gd.clips) - n_add and n_all > 5000,
      "%d listed = %d keyed - %d additive" % (n_all, len(gd.clips), n_add))
bpy.ops.bl_link.anim_make_skeleton()
van = bpy.context.active_object
check("Create vanilla skeleton builds 28 bones", van.type == "ARMATURE" and len(van.data.bones) == 28, van.name)
select_clip("walk_forward_1h")
t = time.perf_counter()
r = bpy.ops.bl_link.anim_apply()
info("apply %s in %.2f s: %s" % (r, time.perf_counter() - t, wm.report))
clip = gd.clips["walk_forward_1h"]
N = round(clip["duration_s"] * 24)
check("frame range = round(1.4 s * 24) = 34 keys spans, loop drops the repeated last frame",
      (scn.frame_start, scn.frame_end) == (1, N), "range %d-%d, N=%d" % (scn.frame_start, scn.frame_end, N))
act = van.animation_data.action
fc = [c for c in act.layers[0].strips[0].channelbags[0].fcurves] if hasattr(act, "layers") else list(act.fcurves)
check("action keys 0..N (35 keys per channel, LINEAR)", all(len(c.keyframe_points) == N + 1 for c in fc)
      and all(k.interpolation == "LINEAR" for k in fc[0].keyframe_points), "%d fcurves" % len(fc))
check("report shows native 25.7 fps and loop", "clip 25.7 fps, loops" in wm.report, wm.report)

frames = list(range(1, N + 2))
H = heads(van, frames)
ts = np.linspace(clip["src_from"], clip["src_to"], N + 1)
skel_d = tpac.read_skeleton(*tpac.find_human_skeleton(game))
a = gd.animation(clip)
O = oracle_heads(skel_d, a, ts)
names = [b["name"] for b in skel_d["bones"]]
err = max(np.abs(H[n] - O[:, i]).max() for i, n in enumerate(names))
check("Blender pose == independent mathutils FK of the raw keys (all 28 heads, 35 frames)", err < 1e-4, "max %.2e m" % err)
low = np.min(np.stack([H[n][:, 2] for n in FEET]), 0)
check("lowest foot/toe z within [-0.01, 0.02] every 24 fps frame", low.min() >= -0.01 and low.max() <= 0.02,
      "min %.4f max %.4f mean %.4f" % (low.min(), low.max(), low.mean()))
# at the clip's own key frames (speed chosen so that the 24 fps frames land on master frames 1..37)
anim.apply_clip(van, gd, "walk_forward_1h", speed=clip["duration_s"] * 24 / 36)
Hn = heads(van, list(range(1, 38)))
lown = np.min(np.stack([Hn[n][:, 2] for n in FEET]), 0)
check("at master key frames 1..37: lowest foot/toe z = -0.008..0.020 (Task B, mm-rounded)", lown.min() >= -0.0085 and lown.max() <= 0.0205,
      "min %.4f max %.4f mean %.4f" % (lown.min(), lown.max(), lown.mean()))
select_clip("walk_forward_1h")
bpy.ops.bl_link.anim_apply()
hz = H["head"][:, 2]
check("head z within 1.49-1.57", hz.min() >= 1.49 and hz.max() <= 1.57, "%.3f-%.3f" % (hz.min(), hz.max()))
ly = H["l_foot"][:, 1]
check("l_foot y spans about -0.44..+0.43", abs(ly.min() + 0.44) < 0.03 and abs(ly.max() - 0.43) < 0.03,
      "%.3f..%.3f" % (ly.min(), ly.max()))
cc = np.corrcoef(H["l_foot"][:, 1], H["r_foot"][:, 1])[0, 1]
check("feet alternate (corr l/r foot y < -0.9)", cc < -0.9, "corr %.3f" % cc)
toe = H["r_toe0"][0]
check("frame 1 r_toe0 near (0.099, 0.574, 0.092)", np.linalg.norm(toe - (0.099, 0.574, 0.092)) < 0.01,
      "(%.3f, %.3f, %.3f)" % tuple(toe))

# ============================================================ (b) artist-like rig with a skinned mesh
print("=== (b) artist rig: T pose arms, re-rolled, 1.1x, extra root, no neck, faces -Y")
art = anim.make_armature(gd.skeleton, "artist_rig")
bpy.context.view_layer.objects.active = art
bpy.ops.object.mode_set(mode="EDIT")
eb = art.data.edit_bones
for b in eb:
    b.head, b.tail = b.head * 1.1, b.tail * 1.1
for side in "lr":
    sh = eb[side + "_upperarm_twist"]
    pivot = sh.head.copy()
    d = (eb[side + "_hand"].head - pivot).normalized()
    R = d.rotation_difference(Vector((d.x, d.y, 0)).normalized()).to_matrix().to_4x4()
    T = Matrix.Translation(pivot) @ R @ Matrix.Translation(-pivot)
    for b in [sh] + list(sh.children_recursive):
        b.matrix = T @ b.matrix
for k, b in enumerate(eb):
    b.roll += 0.4 * (k % 5) - 0.8
root = eb.new("root")
root.head, root.tail = (0, 0, 0), (0, 0.2, 0)
eb["pelvis"].parent = root
eb["head"].parent = eb["spine2"]
eb.remove(eb["neck"])
Rz = Matrix.Rotation(math.pi, 4, "Z")
for b in eb:
    b.matrix = Rz @ b.matrix
bpy.ops.object.mode_set(mode="OBJECT")
art.location = (1.5, 0, 0)
lc = art.pose.bones["l_calf"]  # the artist's own animation, Euler on one bone
lc.rotation_mode = "XYZ"
for f, x in ((1, 0.5), (20, 1.0)):
    lc.rotation_euler = (x, 0, 0)
    lc.keyframe_insert("rotation_euler", frame=f)
own = art.animation_data.action
scn.frame_set(10)
own_x10 = lc.rotation_euler.x
scn.frame_start, scn.frame_end = 1, 250
body = skin_mesh(art, "artist_body")
for o in bpy.context.view_layer.objects:
    o.select_set(o is body)
bpy.context.view_layer.objects.active = body
rest_v = np.array([v.co[:] for v in body.data.vertices])
r = bpy.ops.bl_link.anim_apply()
info("apply on skinned mesh %s: %s" % (r, wm.report))
check("target found through the active mesh's Armature modifier", art.animation_data.action.get("bl_vanilla") == "walk_forward_1h",
      art.animation_data.action.name)
check("report: 27 matched, unmatched root, scale 1.10", "27 bones matched, unmatched: root, scale 1.10" in wm.report, wm.report)
HA = heads(art, frames)
HV = heads(van, frames)
M = np.diag([-1.0, -1.0, 1.0])
info("facing detected: %s" % anim.facing(gd.skeleton, anim.Target(art), anim.match(gd.skeleton, anim.Target(art))).tolist())
worst, pairs = 0.0, 0
for b in art.data.bones:
    for c in b.children:
        if c.name in HV and b.name in HV and van.data.bones[c.name].parent.name == b.name:
            dv = (HV[c.name] - HV[b.name]) @ M.T
            da = HA[c.name] - HA[b.name]
            cos = np.sum(dv * da, 1) / np.linalg.norm(dv, axis=1) / np.linalg.norm(da, axis=1)
            worst = max(worst, float(np.degrees(np.arccos(np.clip(cos, -1, 1))).max()))
            pairs += 1
check("WORLD_AIM: every artist bone->child direction == vanilla (rotated to -Y), all frames", worst < 0.05 and pairs >= 20,
      "%d bone pairs, worst %.4f deg" % (pairs, worst))
perr = max(np.abs(HA[n] - 1.1 * HV[n] @ M.T).max() for n in HA if n not in ("root", "head"))
check("artist heads == 1.1 x vanilla heads (incl. pelvis root motion), all frames", perr < 1e-3, "max %.2e m" % perr)


def body_verts(f):
    scn.frame_set(f)
    ev = body.evaluated_get(bpy.context.evaluated_depsgraph_get())
    return np.array([v.co[:] for v in ev.data.vertices])


mv = np.abs(body_verts(10) - body_verts(1)).max()
check("skinned mesh follows the animation", mv > 0.05, "max vertex move frame 1->10 = %.3f m" % mv)

# ============================================================ (e) re-applying does not pile up actions
print("=== (e) re-apply")
for name in ("walk_forward_1h", "walk_forward_1h", "run_forward_unarmed", "walk_forward_1h"):
    select_clip(name)
    bpy.ops.bl_link.anim_apply()
ours = [x.name for x in bpy.data.actions if x.get("bl_vanilla") and x.name.startswith("BL_artist_rig_")]
check("4 more applies leave one vanilla action on the rig", len(ours) == 1, repr(ours))
check("artist action kept (fake user) while previewing", own.name in bpy.data.actions and own.use_fake_user, own.name)
info("actions in file: %s" % sorted(x.name for x in bpy.data.actions))

# ============================================================ (d) restore
print("=== (d) restore")
r = bpy.ops.bl_link.anim_restore()
scn.frame_set(10)
check("Restore gives back the artist's own action", art.animation_data.action == own, str(art.animation_data.action))
check("artist pose at frame 10 back (Euler on l_calf)", lc.rotation_mode == "XYZ" and abs(lc.rotation_euler.x - own_x10) < 1e-6,
      "mode %s x %.4f (was %.4f)" % (lc.rotation_mode, lc.rotation_euler.x, own_x10))
check("scene frame range back to 1-250", (scn.frame_start, scn.frame_end) == (1, 250), "%d-%d" % (scn.frame_start, scn.frame_end))
left = [x.name for x in bpy.data.actions if x.name.startswith("BL_artist_rig_")]
check("vanilla action removed from the file", not left, repr(left))
select_clip("walk_forward_1h")
bpy.ops.bl_link.anim_apply()
bpy.ops.bl_link.anim_restore()
check("apply + restore again: still the artist's action", art.animation_data.action == own, str(art.animation_data.action))

# ============================================================ (c) every curated clip on the vanilla skeleton
print("=== (c) curated clips")
import json  # noqa: E402
cur = json.load(open(os.path.join(os.path.dirname(anim.__file__), "curated_animations.json"), encoding="utf-8"))
errs, rows = [], []
for e in cur:
    try:
        i = anim.apply_clip(van, gd, e["clip"])
    except Exception as ex:
        errs.append("%s: %r" % (e["clip"], ex))
        continue
    fr = list(range(i["frames"][0], i["frames"][1] + 1, max(1, (i["frames"][1] - i["frames"][0]) // 150)))
    h = heads(van, fr)
    low = np.min(np.stack([h[n][:, 2] for n in FEET]), 0)
    allz = np.min(np.stack([v[:, 2] for v in h.values()]), 0)
    travel = np.linalg.norm(h["pelvis"][-1, :2] - h["pelvis"][0, :2])
    rows.append((e["group"], e["clip"], i, low, allz, h["pelvis"][:, 2], travel))
    info("%-10s %-38s frames %4d-%-4d clip %5.1f fps loops=%-5s twist_static=%-5s foot_z %+.3f..%+.3f lowest_joint %+.3f "
         "pelvis_z %.2f..%.2f travel %.2f m  %.2f s" % (e["group"], e["clip"], i["frames"][0], i["frames"][1], i["native_fps"],
         i["loops"], i["twist_static"], low.min(), low.max(), allz.min(), h["pelvis"][:, 2].min(), h["pelvis"][:, 2].max(),
         travel, i["seconds"]))
check("all 35 curated clips apply without error", not errs and len(rows) == 35, "%d ok; %s" % (len(rows), errs))
kinds = {g for g, *_ in rows}
check("curated kinds covered", kinds >= {"idle", "locomotion", "melee", "shield", "ranged", "death", "pose", "mount"}, str(sorted(kinds)))
ground = [(c, lo.min()) for g, c, i, lo, *_ in rows if g in ("idle", "locomotion", "melee", "shield", "ranged") and c != "jump_loop"]
bad = [(c, round(v, 3)) for c, v in ground if not -0.10 <= v <= 0.05]
check("standing clips keep the lowest foot near the ground (-0.10..0.05 m)", not bad, "%d clips, outside: %s" % (len(ground), bad))
deaths = [(c, az.min()) for g, c, i, lo, az, *_ in rows if g == "death"]
check("death clips end lying on the ground (lowest joint < 0.05 m)", all(-0.05 < v < 0.05 for c, v in deaths), str(deaths))
rider = [pz for g, c, i, lo, az, pz, tr in rows if c == "horse_rider_stand_1"][0]
check("rider idle: pelvis at saddle height ~1.69 m", abs(np.median(rider) - 1.69) < 0.03, "median %.3f" % np.median(rider))

# In place on a root-motion clip
death = [r for r in rows if r[1] == "death_fall_back_heavy"][0]
i = anim.apply_clip(van, gd, "death_fall_back_heavy", in_place=True)
h = heads(van, list(range(i["frames"][0], i["frames"][1] + 1)))
tr = np.abs(h["pelvis"][:, :2] - h["pelvis"][0, :2]).max()
check("In place removes horizontal root motion, keeps height", death[6] > 1.0 and tr < 1e-4 and abs(h["pelvis"][:, 2].min() - death[5].min()) < 0.01,
      "travel %.2f m -> %.5f m, pelvis min z %.3f vs %.3f" % (death[6], tr, h["pelvis"][:, 2].min(), death[5].min()))

# Distribute forearm twist on a twist-static 2H swing: hands keep their world transform, foretwist1 rolls
def world_mats(rig, names, fr):
    out = {n: [] for n in names}
    for f in fr:
        scn.frame_set(f)
        for n in names:
            out[n].append(rig.pose.bones[n].matrix.copy())
    return out


i0 = anim.apply_clip(van, gd, "release_overswing_2h")
fr = list(range(i0["frames"][0], i0["frames"][1] + 1))
nm = ("l_hand", "r_hand", "l_foretwist1", "r_foretwist1")
A0 = world_mats(van, nm, fr)
i1 = anim.apply_clip(van, gd, "release_overswing_2h", distribute=True)
A1 = world_mats(van, nm, fr)


def maxang(n):
    a = (math.degrees(x.to_quaternion().rotation_difference(y.to_quaternion()).angle) for x, y in zip(A0[n], A1[n]))
    return max(min(d, 360 - d) for d in a)  # q and -q: angle can come back as 360 - angle


hd = max(maxang("l_hand"), maxang("r_hand"))
hp = max((x.translation - y.translation).length for n in ("l_hand", "r_hand") for x, y in zip(A0[n], A1[n]))
fo = max(maxang("l_foretwist1"), maxang("r_foretwist1"))
check("distribute twist: only for twist-static clips, hands unchanged, foretwist1 rolls",
      i0["twist_static"] and i1["twist_distributed"] and hd < 0.05 and hp < 1e-4 and fo > 10,
      "hand max %.4f deg / %.1e m, foretwist1 max %.1f deg" % (hd, hp, fo))
iw = anim.apply_clip(van, gd, "reload_crossbow", distribute=True)
check("distribute twist is skipped when the clip animates the twist bones", not iw["twist_static"] and not iw["twist_distributed"], "")

# Modes: on the vanilla rig (rest == game rest) World delta must equal World aim; Local only has to run
fr = list(range(1, N + 2))
anim.apply_clip(van, gd, "walk_forward_1h", mode=anim.WORLD_DELTA)
hd_ = heads(van, fr)
md = max(np.abs(hd_[n] - H[n]).max() for n in H)
anim.apply_clip(van, gd, "walk_forward_1h", mode=anim.LOCAL)
check("World delta == World aim on the vanilla rig; Local runs", md < 1e-4, "max %.2e m" % md)

# Panel draw and list filter with stand-in objects (headless Blender has no UI to draw into)
from bannerlord_blender_link import anim_ui  # noqa: E402


class _Layout:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def f(*a, **k):
            self.calls.append(name)
            return self
        return f


lay = _Layout()
try:
    anim_ui.BLLINK_PT_anim.draw(type("P", (), {"layout": lay})(), bpy.context)
    ok, detail = True, "%d layout calls" % len(lay.calls)
except Exception as ex:
    ok, detail = False, repr(ex)
check("panel draw runs", ok, detail)
fake = type("U", (), {"filter_name": "crouch", "bitflag_filter_item": 1 << 30})()
wm.show_all = False
flags, order = anim_ui.BLLINK_UL_clips.filter_items(fake, bpy.context, wm, "items")
shown = [it.name for it, fl in zip(wm.items, flags) if fl]
check("search 'crouch' filters the curated list", shown == ["crouch_stand_unarmed", "crouch_walk_forward_unarmed"], repr(shown))
wm.show_all = True

# ============================================================ renders
if out_dir:
    print("=== renders -> %s" % out_dir)
    os.makedirs(out_dir, exist_ok=True)
    van_body = skin_mesh(van, "vanilla_body")
    art.hide_render = body.hide_render = True
    me = bpy.data.meshes.new("floor")
    me.from_pydata([(-3, -3, 0), (3, -3, 0), (3, 3, 0), (-3, 3, 0)], [], [(0, 1, 2, 3)])
    fl = bpy.data.objects.new("floor", me)
    scn.collection.objects.link(fl)
    c = me.color_attributes.new("c", "FLOAT_COLOR", "POINT")
    for d in c.data:
        d.color = (0.35, 0.37, 0.4, 1)
    scn.render.engine = "BLENDER_WORKBENCH"
    scn.display.shading.light = "STUDIO"
    scn.display.shading.color_type = "VERTEX"
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    scn.collection.objects.link(cam)
    scn.camera = cam
    cam.data.type = "ORTHO"

    def look(loc, at):
        cam.location = loc
        cam.rotation_euler = (Vector(at) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()

    def sheet(label, frames, loc, at, ortho=2.3, res=(300, 420)):
        scn.render.resolution_x, scn.render.resolution_y = res
        cam.data.ortho_scale = ortho  # ortho_scale spans the longer image side
        look(loc, at)
        files = []
        for f in frames:
            scn.frame_set(f)
            p = os.path.join(out_dir, "_tmp_%s_%03d.png" % (label, f))
            scn.render.filepath = p
            bpy.ops.render.render(write_still=True)
            files.append(p)
        imgs = [bpy.data.images.load(p) for p in files]
        w, hh = imgs[0].size
        px = np.zeros((hh, w * len(imgs), 4), np.float32)
        for k, im in enumerate(imgs):
            px[:, k * w:(k + 1) * w] = np.array(im.pixels[:], np.float32).reshape(hh, w, 4)
            px[:, k * w, :3] = 0.6  # frame separator
        img = bpy.data.images.new(label, w * len(imgs), hh, alpha=True)
        img.pixels = px.ravel().tolist()
        img.filepath_raw = os.path.join(out_dir, label + ".png")
        img.file_format = "PNG"
        img.save()
        for p in files:
            os.remove(p)
        info("rendered %s (frames %s)" % (img.filepath_raw, frames))

    def five(i):
        f0, f1 = i["frames"]
        return [round(f0 + (f1 - f0) * k / 4) for k in range(5)]

    anim.apply_clip(van, gd, "walk_forward_1h")
    sheet("walk_side", [1, 6, 11, 16, 21, 26, 31], (4, 0.1, 1.55), (0, 0.1, 0.95))
    sheet("walk_front", [1, 9, 18, 26], (0, 4, 1.55), (0, 0, 0.95))
    sheet("death_fall_back_heavy", five(anim.apply_clip(van, gd, "death_fall_back_heavy")),
          (4, -1.4, 1.3), (0, -1.4, 0.7), ortho=4.4, res=(420, 300))
    sheet("horse_rider_stand_1", five(anim.apply_clip(van, gd, "horse_rider_stand_1")), (4, 0.1, 1.9), (0, 0.1, 1.2), ortho=2.8)
    sheet("crouch_walk_forward_unarmed", five(anim.apply_clip(van, gd, "crouch_walk_forward_unarmed")),
          (4, 0.1, 1.55), (0, 0.1, 0.95))
    sheet("release_overswing_2h", five(anim.apply_clip(van, gd, "release_overswing_2h")), (3, 3, 1.6), (0, 0, 1.0), ortho=2.5)
    art.hide_render = body.hide_render = False
    van_body.hide_render = True
    art.location = (0, 0, 0)
    select_clip("walk_forward_1h")
    for o in bpy.context.view_layer.objects:
        o.select_set(o is body)
    bpy.context.view_layer.objects.active = body
    bpy.ops.bl_link.anim_apply()
    sheet("artist_rig_walk", [1, 9, 18, 26], (4.5, 0.0, 1.6), (0, 0, 1.0), ortho=2.4)

info("total %.1f s" % (time.perf_counter() - T0))
print("ANIM_FAILS %d %s" % (len(fails), fails))
sys.exit(len(fails))
