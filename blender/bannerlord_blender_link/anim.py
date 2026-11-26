"""Vanilla Bannerlord animation -> Blender Action on an existing armature (numpy + bpy, no UI).

Game data comes from tpac.py, read from the user's own install. Conventions measured on v1.5.7 data:
- rotation keys are absolute parent-relative rotations that REPLACE the rest rotation; bone translations
  always come from the skeleton rest (there are no position keys on non-root bones);
- the root track is a model-space offset added to the pelvis rest translation (w can be NaN, ignored);
- clip time s in [0, duration_s] maps to master frame src_from + (src_to - src_from) * s / duration_s;
- game space is Z up, metres, the character faces +Y.

Retarget (all in the target's armature space, rotation matrices vectorised over frames):
  WORLD_AIM   (default) world rotation delta from rest, plus a fixed per-bone correction that makes each target
              bone point where the vanilla bone points (handles A/T pose and roll differences);
  WORLD_DELTA world rotation delta from rest only;
  LOCAL       copies local rotations (debugging; only right when the bone frames are the game's).
"""
import math
import re
import time

import numpy as np

from . import tpac

LOCAL, WORLD_DELTA, WORLD_AIM = "LOCAL", "WORLD_DELTA", "WORLD_AIM"
TWIST1 = ("l_upperarm_twist1", "l_foretwist1", "r_upperarm_twist1", "r_foretwist1")
FOREARM_HAND = (("l_foretwist1", "l_hand"), ("r_foretwist1", "r_hand"))


# ---------------------------------------------------------------- math (quaternions are w, x, y, z)
def quat_to_mat(q):
    q = q / np.linalg.norm(q, axis=-1, keepdims=True)
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    R = np.empty(q.shape[:-1] + (3, 3))
    R[..., 0, 0] = 1 - 2 * (y * y + z * z); R[..., 0, 1] = 2 * (x * y - z * w); R[..., 0, 2] = 2 * (x * z + y * w)
    R[..., 1, 0] = 2 * (x * y + z * w); R[..., 1, 1] = 1 - 2 * (x * x + z * z); R[..., 1, 2] = 2 * (y * z - x * w)
    R[..., 2, 0] = 2 * (x * z - y * w); R[..., 2, 1] = 2 * (y * z + x * w); R[..., 2, 2] = 1 - 2 * (x * x + y * y)
    return R


def mat_to_quat(R):
    """Shepperd's method, branch-free: pick the largest of w,x,y,z per element (numerically stable)."""
    m = R
    t = np.stack([1 + m[..., 0, 0] + m[..., 1, 1] + m[..., 2, 2],
                  1 + m[..., 0, 0] - m[..., 1, 1] - m[..., 2, 2],
                  1 - m[..., 0, 0] + m[..., 1, 1] - m[..., 2, 2],
                  1 - m[..., 0, 0] - m[..., 1, 1] + m[..., 2, 2]], -1)
    cand = np.stack([
        np.stack([t[..., 0], m[..., 2, 1] - m[..., 1, 2], m[..., 0, 2] - m[..., 2, 0], m[..., 1, 0] - m[..., 0, 1]], -1),
        np.stack([m[..., 2, 1] - m[..., 1, 2], t[..., 1], m[..., 0, 1] + m[..., 1, 0], m[..., 0, 2] + m[..., 2, 0]], -1),
        np.stack([m[..., 0, 2] - m[..., 2, 0], m[..., 0, 1] + m[..., 1, 0], t[..., 2], m[..., 1, 2] + m[..., 2, 1]], -1),
        np.stack([m[..., 1, 0] - m[..., 0, 1], m[..., 0, 2] + m[..., 2, 0], m[..., 1, 2] + m[..., 2, 1], t[..., 3]], -1)], -2)
    i = np.argmax(t, -1)
    q = np.take_along_axis(cand, i[..., None, None], -2)[..., 0, :]
    return q / np.linalg.norm(q, axis=-1, keepdims=True)


def qmul(a, b):
    aw, ax, ay, az = np.moveaxis(a, -1, 0)
    bw, bx, by, bz = np.moveaxis(b, -1, 0)
    return np.stack([aw * bw - ax * bx - ay * by - az * bz, aw * bx + ax * bw + ay * bz - az * by,
                     aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw], -1)


def qconj(q):
    return q * np.array([1.0, -1.0, -1.0, -1.0])


def qangle(a, b):
    """Angle in degrees between rotations a and b (atan2 form: exact for tiny angles, unlike arccos)."""
    r = qmul(qconj(a), b)
    return np.degrees(2 * np.arctan2(np.linalg.norm(r[..., 1:], axis=-1), np.abs(r[..., 0])))


def fix_continuity(q):
    """q (F, ..., 4): flip signs so consecutive quats have dot >= 0 (Blender interpolates the 4 components
    independently, so a sign jump would spin the bone the long way round)."""
    q = q.copy()
    d = np.einsum("f...c,f...c->f...", q[1:], q[:-1])
    q[1:] *= np.cumprod(np.where(d < 0, -1.0, 1.0), axis=0)[..., None]
    return q


def fk(parent, rot, pos):
    """parent: (n,) ints, parents before children. rot (...,n,3,3), pos (...,n,3) local -> world."""
    wr, wp = rot.copy(), pos.copy()
    for i, p in enumerate(parent):
        if p >= 0:
            wr[..., i, :, :] = wr[..., p, :, :] @ rot[..., i, :, :]
            wp[..., i, :] = wp[..., p, :] + np.einsum("...ij,...j->...i", wr[..., p, :, :], pos[..., i, :])
    return wr, wp


def arc_rotation(a, b):
    """Shortest-arc rotation matrix taking direction a to direction b."""
    a = a / np.linalg.norm(a); b = b / np.linalg.norm(b)
    v = np.cross(a, b); c = float(a @ b)
    if c < -0.999999:  # opposite: any perpendicular axis
        ax = np.cross(a, [1, 0, 0] if abs(a[0]) < 0.9 else [0, 1, 0]); ax /= np.linalg.norm(ax)
        return 2 * np.outer(ax, ax) - np.eye(3)
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K / (1 + c)


# ---------------------------------------------------------------- source: game skeleton + sampled clip
class Skeleton:
    """tpac.read_skeleton() result in game space, column-vector convention (parents precede children)."""

    def __init__(self, d):
        bones = d["bones"]
        self.names = [b["name"] for b in bones]
        self.index = {n: i for i, n in enumerate(self.names)}
        self.parent = np.array([b["parent"] for b in bones])
        rest = np.array([b["rest"] for b in bones], float)  # row-major, row vectors, translation in row 4
        self.rot = np.swapaxes(rest[:, :3, :3], 1, 2)
        self.pos = rest[:, 3, :3].copy()
        self.quat = mat_to_quat(self.rot)
        self.wrot, self.wpos = fk(self.parent, self.rot, self.pos)
        self.children = [[j for j in range(len(bones)) if self.parent[j] == i] for i in range(len(bones))]


def _interp(times, vals, ts, rot):
    """Hold the first/last key outside the keys, slerp (rot) or lerp between neighbours."""
    times = np.asarray(times, float)
    vals = np.asarray(vals, float)
    if len(times) == 1:
        return np.repeat(vals[:1], len(ts), 0)
    k = np.clip(np.searchsorted(times, ts, side="right") - 1, 0, len(times) - 2)
    u = np.clip((ts - times[k]) / (times[k + 1] - times[k]), 0.0, 1.0)[:, None]
    a, b = vals[k], vals[k + 1]
    if not rot:
        return a + u * (b - a)
    d = np.sum(a * b, 1, keepdims=True)
    b = np.where(d < 0, -b, b)
    th = np.arccos(np.clip(np.abs(d), 0.0, 1.0))
    s = np.sin(th)
    lin = s < 1e-6
    s = np.where(lin, 1.0, s)
    q = np.where(lin, 1 - u, np.sin((1 - u) * th) / s) * a + np.where(lin, u, np.sin(u * th) / s) * b
    return q / np.linalg.norm(q, axis=1, keepdims=True)


def sample(skel, anim, ts):
    """Raw keys at master times ts -> local quats (F, n, 4) wxyz, root offset (F, 3). Empty track = rest."""
    if anim["bone_num"] != len(skel.names):
        raise ValueError("%s drives %d bones, the human skeleton has %d" % (anim["name"], anim["bone_num"], len(skel.names)))
    q = np.repeat(skel.quat[None], len(ts), 0)
    for i, b in enumerate(anim["bones"]):
        if b["rot_times"]:
            q[:, i] = _interp(b["rot_times"], b["rot_quats"], ts, True)
    r = anim["root_pos"]
    root = _interp(r["times"], [v[:3] for v in r["values"]], ts, False) if r["times"] else np.zeros((len(ts), 3))
    return q, root


def twist_static(skel, q):
    """True when the four *twist1 bones never leave the rest pose (942 of the 1.5.7 masters, e.g. walk/run)."""
    idx = [skel.index[n] for n in TWIST1]
    return bool(np.all(qangle(skel.quat[idx], q[:, idx]) < 0.01))


def distribute_twist(skel, q):
    """Move half of the hand's roll (about the forearm's +X) into foretwist1, in place. The hand's world
    transform is unchanged because its offset from foretwist1 lies on +X."""
    for fo, hand in FOREARM_HAND:
        i, h = skel.index[fo], skel.index[hand]
        d = qmul(q[:, h], qconj(skel.quat[h]))[:, :2]                  # (w, x) of the parent-frame delta
        d = d * np.where(d[:, :1] < 0, -1.0, 1.0)
        a = np.arctan2(d[:, 1], d[:, 0])                              # half the hand's twist angle tau
        rx = np.stack([np.cos(a / 2), np.sin(a / 2), 0 * a, 0 * a], -1)  # Rx(tau / 2)
        q[:, i] = qmul(q[:, i], rx)
        q[:, h] = qmul(qconj(rx), q[:, h])
    return q


# ---------------------------------------------------------------- target (existing Blender armature)
def norm_name(n):
    return re.sub(r"\.\d{3}$", "", n).lower()


def _parent_first(names, parents):
    order, seen = [], set()

    def visit(n):
        if n not in seen:
            seen.add(n)
            if parents.get(n) is not None:
                visit(parents[n])
            order.append(n)
    for n in names:
        visit(n)
    return order


class Target:
    """Rest data of an existing armature in armature space (pose matrices are relative to the object, so the
    object's own transform and scale need no care)."""

    def __init__(self, arm_obj):
        bones = arm_obj.data.bones
        names = _parent_first([b.name for b in bones], {b.name: (b.parent.name if b.parent else None) for b in bones})
        self.names = names
        ix = {n: i for i, n in enumerate(names)}
        self.parent = np.array([ix[bones[n].parent.name] if bones[n].parent else -1 for n in names])
        ml = [np.array(bones[n].matrix_local) for n in names]
        self.rot = np.stack([m[:3, :3] for m in ml])
        self.head = np.stack([m[:3, 3] for m in ml])
        self.children = [[j for j in range(len(names)) if self.parent[j] == i] for i in range(len(names))]


def match(skel, target):
    """target index -> source index or -1, by name (exact, then case- and .001-insensitive)."""
    low = {norm_name(n): i for i, n in reversed(list(enumerate(skel.names)))}
    return np.array([skel.index.get(n, low.get(norm_name(n), -1)) for n in target.names])


def auto_scale(skel, target, m):
    r = []
    for j, i in enumerate(m):
        p = target.parent[j]
        if i >= 0 and p >= 0 and m[p] >= 0:
            ls = np.linalg.norm(skel.wpos[i] - skel.wpos[m[p]])
            if ls > 1e-6:
                r.append(np.linalg.norm(target.head[j] - target.head[p]) / ls)
    return float(np.median(r)) if r else 1.0


def facing(skel, target, m):
    """Rotation game space -> target armature space from the up (pelvis->head) and forward (foot->toe) axes,
    snapped to the nearest axis-aligned rotation. Identity when those bones are not matched."""
    where = {skel.names[i]: target.head[j] for j, i in enumerate(m) if i >= 0}
    need = ("pelvis", "head", "l_foot", "l_toe0", "r_foot", "r_toe0")
    if not all(n in where for n in need):
        return np.eye(3)

    def frame(p):
        up = p("head") - p("pelvis")
        fwd = p("l_toe0") - p("l_foot") + p("r_toe0") - p("r_foot")
        z = up / np.linalg.norm(up)
        y = fwd - z * (fwd @ z)
        y /= np.linalg.norm(y)
        return np.stack([np.cross(y, z), y, z], 1)
    M = frame(lambda n: where[n]) @ frame(lambda n: skel.wpos[skel.index[n]]).T
    P = np.zeros((3, 3))
    for c in range(3):
        r = int(np.argmax(np.abs(M[:, c])))
        P[r, c] = np.sign(M[r, c])
    return P if abs(np.linalg.det(P) - 1) < 1e-6 and np.allclose(P @ P.T, np.eye(3)) else M


# ---------------------------------------------------------------- the retarget
def solve(skel, Arot, root, target, mode=WORLD_AIM, scale="AUTO"):
    """Arot (F, n, 3, 3) local rotations, root (F, 3) pelvis offset, both game space. Returns
    (matched target names, quats (F, m, 4) wxyz, loc (F, m, 3), has_loc (m,), info): pose-bone basis values.

    P_j = P_parent * Rl_j * B_j with Rl_j = R_parent^-1 R_j (target rest)  =>  B_j = Rl_j^-1 P_parent^-1 P_j
    WORLD_DELTA: P_j = (Ga Gs^T) R_j;  WORLD_AIM: P_j = (Ga Gs^T) Q_j R_j, Q_j = shortest arc from the target rest
    bone direction to the vanilla rest bone direction;  LOCAL: B = Ls^T A.
    """
    m = match(skel, target)
    s = auto_scale(skel, target, m) if scale == "AUTO" else float(scale)
    M = facing(skel, target, m)
    Ga, _ = fk(skel.parent, Arot, np.zeros(Arot.shape[:-1]))
    Ga = M @ Ga @ M.T
    Gs, ws = M @ skel.wrot @ M.T, skel.wpos @ M.T
    F, nt = Arot.shape[0], len(target.names)
    I3 = np.eye(3)

    Q = np.repeat(I3[None], nt, 0)
    if mode == WORLD_AIM:
        for j in range(nt):
            i = m[j]
            if i < 0:
                continue
            q = None
            for cj in target.children[j]:  # first child that is also this bone's child in the game skeleton
                ci = m[cj]
                if ci >= 0 and skel.parent[ci] == i:
                    dt, ds = target.head[cj] - target.head[j], ws[ci] - ws[i]
                    if np.linalg.norm(dt) > 1e-6 and np.linalg.norm(ds) > 1e-6:
                        q = arc_rotation(dt, ds)
                        break
            if q is None and target.parent[j] >= 0:
                q = Q[target.parent[j]]  # leaf: follow the parent
            Q[j] = I3 if q is None else q

    Pr = np.repeat(np.repeat(I3[None, None], F, 0), nt, 1)
    B = Pr.copy()
    loc = np.zeros((F, nt, 3))
    has_root = root is not None and np.abs(root).max() > 0
    for j in range(nt):  # parents first
        p = target.parent[j]
        Rl = target.rot[p].T @ target.rot[j] if p >= 0 else target.rot[j]
        Ppar = Pr[:, p] if p >= 0 else I3
        i = m[j]
        if i < 0:  # unmatched: stays at rest relative to its parent
            Pr[:, j] = Ppar @ Rl
            continue
        if mode == LOCAL:
            B[:, j] = skel.rot[i].T @ Arot[:, i]
            Pr[:, j] = Ppar @ Rl @ B[:, j]
        else:
            Pr[:, j] = Ga[:, i] @ Gs[i].T @ Q[j] @ target.rot[j]
            B[:, j] = Rl.T @ np.swapaxes(Ppar, -1, -2) @ Pr[:, j]
        if i == 0 and has_root:  # pelvis: model-space offset, scaled, expressed in the bone's rest frame
            d = s * (root @ M.T)
            loc[:, j] = np.einsum("fji,fj->fi", Ppar @ Rl if p >= 0 else np.broadcast_to(Rl, (F, 3, 3)), d)

    sel = np.flatnonzero(m >= 0)
    q = mat_to_quat(B[:, sel])
    q[0] *= np.where(q[0, :, :1] < 0, -1, 1)  # canonical first frame
    q = fix_continuity(q)
    has_loc = np.array([np.abs(loc[:, j]).max() > 1e-9 for j in sel], bool)
    used = set(m[sel].tolist())
    return [target.names[j] for j in sel], q, loc[:, sel], has_loc, {
        "scale": s, "matched": len(sel), "facing": M.round(3).tolist(),
        "unmatched_target": [target.names[j] for j in range(nt) if m[j] < 0],
        "unused_source": [n for i, n in enumerate(skel.names) if i not in used]}


# ---------------------------------------------------------------- game data, read once per install
class GameData:
    def __init__(self, game_dir):
        self.game_dir = game_dir
        cat = tpac.find_human_catalog(game_dir)
        # masters without keys are placeholders; no clip of 1.5.7 uses one, but never offer them
        self.clips = {c["name"]: c for c in cat["clips"] if cat["masters"][c["master_guid"]]["keyed"]}
        self.skeleton = Skeleton(tpac.read_skeleton(*tpac.find_human_skeleton(game_dir)))
        self._pkg = None

    def animation(self, clip):
        self._pkg, item = tpac.find_master(self.game_dir, clip["master_guid"], self._pkg)
        if item is None:
            raise LookupError("animation of clip %s not found" % clip["name"])
        return tpac.read_animation(self._pkg, item)


_cache = {}


def game_data(game_dir, refresh=False):
    if refresh or game_dir not in _cache:
        _cache[game_dir] = GameData(game_dir)
    return _cache[game_dir]


def is_additive(clip):
    """*_adder masters are additive layers (keys near identity); they look broken on their own."""
    return "_adder" in clip["master_name"]


# ---------------------------------------------------------------- Blender side
def _esc(n):
    return n.replace("\\", "\\\\").replace('"', '\\"')


def _fcurve_factory(action, obj):
    """Blender 4.4+ slotted actions (tested on 5.3). The 4.2/4.3 legacy branch is untested."""
    if hasattr(action, "slots"):
        slot = action.slots.new(id_type="OBJECT", name=obj.name)
        cb = action.layers.new("Layer").strips.new(type="KEYFRAME").channelbag(slot, ensure=True)
        return slot, lambda path, idx, grp: cb.fcurves.new(path, index=idx, group_name=grp)
    return None, lambda path, idx, grp: action.fcurves.new(path, index=idx, action_group=grp)


def write_action(obj, name, names, quat, loc, has_loc, times):
    """One LINEAR fcurve per channel, keys written with foreach_set."""
    import bpy
    old = bpy.data.actions.get(name)  # re-applying the same clip replaces it (never one another object uses)
    if old and old.users <= 1:
        bpy.data.actions.remove(old)
    act = bpy.data.actions.new(name)
    slot, new_fc = _fcurve_factory(act, obj)
    F = len(times)
    co = np.empty((F, 2)); co[:, 0] = times
    for k, bn in enumerate(names):
        base = 'pose.bones["%s"].' % _esc(bn)
        chans = [("rotation_quaternion", c, quat[:, k, c]) for c in range(4)]
        if has_loc[k]:
            chans += [("location", c, loc[:, k, c]) for c in range(3)]
        for prop, idx, vals in chans:
            fc = new_fc(base + prop, idx, bn)
            fc.keyframe_points.add(F)
            co[:, 1] = vals
            fc.keyframe_points.foreach_set("co", co.ravel())
            fc.keyframe_points.foreach_set("interpolation", np.full(F, 1, np.int32))  # 1 == LINEAR
            fc.update()
    return act, slot


def _assign(obj, act, slot):
    ad = obj.animation_data or obj.animation_data_create()
    ad.action = act
    if slot is not None:
        ad.action_slot = slot


def apply_clip(obj, gd, clip_name, mode=WORLD_AIM, speed=1.0, in_place=False, distribute=False, start=1):
    """Bake one vanilla clip onto armature object `obj` at the scene frame rate. Returns an info dict."""
    import bpy
    t0 = time.perf_counter()
    clip = gd.clips.get(clip_name)
    if clip is None:
        raise LookupError("clip %s is not in the catalog" % clip_name)
    skel = gd.skeleton
    anim = gd.animation(clip)
    scn = bpy.context.scene
    fps = scn.render.fps / scn.render.fps_base
    n = max(1, int(round(clip["duration_s"] / speed * fps)))
    ts = np.linspace(clip["src_from"], clip["src_to"], n + 1)  # src_from > src_to plays backwards
    q, root = sample(skel, anim, ts)
    static = twist_static(skel, q)
    if distribute and static:
        distribute_twist(skel, q)
    if in_place:
        root[:, :2] = 0.0
    loops = bool(qangle(q[0], q[-1]).max() < 2.0)  # last sample repeats the first: play [start, start+n-1]

    names, bq, loc, has_loc, info = solve(skel, quat_to_mat(q), root, Target(obj), mode)
    times = start + np.arange(n + 1, dtype=float)
    if "bl_prev_rotmodes" not in obj:  # first apply on this rig: remember the artist's state for restore()
        obj["bl_prev_rotmodes"] = {b: obj.pose.bones[b].rotation_mode for b in names}
        obj["bl_prev_range"] = [scn.frame_start, scn.frame_end]
    ad = obj.animation_data
    if ad and ad.action and not ad.action.get("bl_vanilla"):  # the artist's own action: keep it safe
        ad.action.use_fake_user = True
        obj["bl_prev_action"] = ad.action.name
        slot = getattr(ad, "action_slot", None)
        obj["bl_prev_slot"] = slot.identifier if slot else ""
    for k, b in enumerate(names):
        pb = obj.pose.bones[b]
        pb.rotation_mode = "QUATERNION"
        if not has_loc[k]:
            pb.location = (0, 0, 0)  # no fcurve: an old manual offset would stay
    prev = ad.action if ad and ad.action and ad.action.get("bl_vanilla") else None
    act, slot = write_action(obj, "BL_%s_%s" % (obj.name, clip_name), names, bq, loc, has_loc, times)
    act["bl_vanilla"] = clip_name
    act.use_frame_range = True
    act.frame_start, act.frame_end = float(times[0]), float(times[-1])
    _assign(obj, act, slot)
    try:
        if prev is not None and prev is not act and prev.users == 0:
            bpy.data.actions.remove(prev)  # no pile-up of earlier vanilla clips
    except ReferenceError:  # write_action already removed it (same name)
        pass
    scn.frame_start, scn.frame_end = start, start + n - (1 if loops else 0)
    scn.frame_set(start)
    span = abs(clip["src_to"] - clip["src_from"])
    info.update(clip=clip_name, master=clip["master_name"], frames=(scn.frame_start, scn.frame_end), fps=fps,
                native_fps=span / clip["duration_s"] if clip["duration_s"] else 0.0, loops=loops,
                twist_static=static, twist_distributed=distribute and static, seconds=time.perf_counter() - t0)
    return info


def restore(obj):
    """Undo apply_clip: drop our clip, give back the artist's action, rotation modes and frame range."""
    import bpy
    ad = obj.animation_data
    if ad and ad.action and ad.action.get("bl_vanilla"):
        ours = ad.action
        ad.action = None
        if ours.users == 0:
            bpy.data.actions.remove(ours)
    prev = bpy.data.actions.get(obj.get("bl_prev_action", ""))
    if prev is not None:
        slots = list(getattr(prev, "slots", []))
        slot = next((s for s in slots if s.identifier == obj.get("bl_prev_slot")), slots[0] if slots else None)
        _assign(obj, prev, slot)
    for n, mode in dict(obj.get("bl_prev_rotmodes", {})).items():
        pb = obj.pose.bones.get(n)
        if pb:
            pb.rotation_mode = mode
            if prev is None:
                pb.location = (0, 0, 0); pb.rotation_quaternion = (1, 0, 0, 0); pb.rotation_euler = (0, 0, 0)
    if "bl_prev_range" in obj:
        bpy.context.scene.frame_start, bpy.context.scene.frame_end = obj["bl_prev_range"]
    for k in ("bl_prev_rotmodes", "bl_prev_action", "bl_prev_slot", "bl_prev_range"):
        if k in obj:
            del obj[k]


def make_armature(skel, name="human_skeleton", length=0.04):
    """Armature whose rest is the game rest (game space: Z up, faces +Y). Each bone points at its main child
    (pelvis at spine), roll kept as close to the game frame as possible."""
    import bpy
    from mathutils import Matrix, Vector
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    arm = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, arm)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    frames, lens = [], []
    for i, n in enumerate(skel.names):
        R, h, p = skel.wrot[i], skel.wpos[i], skel.parent[i]
        ch = skel.children[i]
        ch = [c for c in ch if skel.names[c] == "spine"] or ch
        d = skel.wpos[ch[0]] - h if ch else None
        if d is not None and np.linalg.norm(d) > 1e-6:
            ln = float(np.linalg.norm(d)); y = d / ln
        else:  # leaf: continue the parent's direction
            y = frames[p][:3, 1] if p >= 0 else R[:, 1]
            ln = max(lens[p] * 0.5, length) if p >= 0 else length
        z = R[:, 2] - y * (R[:, 2] @ y)
        if np.linalg.norm(z) < 1e-4:
            z = R[:, 0] - y * (R[:, 0] @ y)
        z /= np.linalg.norm(z)
        f = np.eye(4); f[:3, :3] = np.stack([np.cross(y, z), y, z], 1); f[:3, 3] = h
        frames.append(f); lens.append(ln)
    eb = []
    for i, n in enumerate(skel.names):
        e = arm.edit_bones.new(n)
        e.head = Vector(frames[i][:3, 3]); e.tail = Vector(frames[i][:3, 3] + frames[i][:3, 1] * lens[i])
        e.matrix = Matrix(frames[i].tolist())
        eb.append(e)
    for i, p in enumerate(skel.parent):
        if p >= 0:
            eb[i].parent = eb[p]
    bpy.ops.object.mode_set(mode="OBJECT")
    return obj
