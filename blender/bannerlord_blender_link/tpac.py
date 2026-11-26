# Read-only reader for Bannerlord .tpac asset packages (skeletons, skeletal
# animations, animation clip metadata). Pure Python, no third-party modules.
#
# Format knowledge comes from TpacTool (https://github.com/szszss/TpacTool),
# MIT License, Copyright (c) 2020-2022, szszss. See THIRD-PARTY.md.
# Differences found on game v1.5.7 data are marked "v1.5.7:" below.
#
# The game data is read from the user's own install at runtime and is never
# copied into this repository.

import os
import struct
import uuid

__all__ = [
    "HUMAN_SKELETON_GUID", "Package", "Item", "Segment", "open_package",
    "lz4_block_decompress", "read_skeleton", "read_animation", "read_clip_meta",
    "find_human_catalog", "find_master", "find_human_skeleton", "asset_dir",
]

HUMAN_SKELETON_GUID = "dd7f3586-10ea-47d5-880e-a0c263862217"

TYPE_SKELETON = "c635a3d5-eabb-45dd-883e-aa57e4196113"
TYPE_ANIMATION = "bafab007-7e3f-453f-bac6-e7640043112b"
TYPE_CLIP = "506509c8-e563-4ca4-b166-a53b92e913a7"
DATA_SKELETON_DEF = "11d07d37-e720-406b-ab67-c846f96a8771"
DATA_ANIMATION_DEF = "d07d816d-3ced-421c-a6af-b793e75dc2be"

_MAGIC = 0x43415054  # "TPAC"
_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")
_U64 = struct.Struct("<Q")
_SEG = struct.Struct("<QQQ16s16sQIB")  # offset, actual, stored, owner, type, ?, ?, format


def _guid(b):
    # .NET Guid byte order (first three fields little-endian)
    return str(uuid.UUID(bytes_le=bytes(b)))


class Segment:
    __slots__ = ("offset", "actual_size", "storage_size", "owner_guid", "type_guid", "format")

    def __init__(self, offset, actual_size, storage_size, owner_guid, type_guid, fmt):
        self.offset = offset
        self.actual_size = actual_size
        self.storage_size = storage_size
        self.owner_guid = owner_guid
        self.type_guid = type_guid
        self.format = fmt  # 0 raw, 1 LZ4 block

    def __repr__(self):
        return "Segment(type=%s, fmt=%d, %d->%d bytes)" % (
            self.type_guid, self.format, self.storage_size, self.actual_size)


class Item:
    __slots__ = ("type_guid", "guid", "version", "name", "metadata", "segments", "dependencies")

    def __init__(self, type_guid, guid, version, name, metadata, segments, dependencies):
        self.type_guid = type_guid
        self.guid = guid
        self.version = version
        self.name = name
        self.metadata = metadata          # raw bytes
        self.segments = segments          # [Segment]
        self.dependencies = dependencies  # [(guid, guid, guid)]

    def segment(self, type_guid):
        for s in self.segments:
            if s.type_guid == type_guid:
                return s
        return None

    def __repr__(self):
        return "Item(%r, type=%s)" % (self.name, self.type_guid)


class Package:
    """Parsed header of one .tpac. Segment data is read on demand from the file."""

    def __init__(self, path, guid, version, items):
        self.path = path
        self.guid = guid
        self.version = version
        self.items = items
        self._by_guid = None
        self._by_name = None

    def by_guid(self, guid):
        if self._by_guid is None:
            self._by_guid = {it.guid: it for it in self.items}
        return self._by_guid.get(guid)

    def by_name(self, name):
        if self._by_name is None:
            self._by_name = {}
            for it in self.items:
                self._by_name.setdefault(it.name, it)
        return self._by_name.get(name)

    def read_segment(self, seg):
        # The file is opened per read so no handle stays open on the game install.
        with open(self.path, "rb") as f:
            f.seek(seg.offset)
            raw = f.read(seg.storage_size)
        if len(raw) != seg.storage_size:
            raise ValueError("truncated segment in %s" % self.path)
        if seg.format == 0:
            return raw
        if seg.format == 1:
            return lz4_block_decompress(raw, seg.actual_size)
        raise ValueError("unsupported segment storage format %d" % seg.format)


def open_package(path):
    with open(path, "rb") as f:
        head = f.read(36)
        if len(head) < 36 or _U32.unpack_from(head, 0)[0] != _MAGIC:
            raise ValueError("not a tpac file: %s" % path)
        version = _U32.unpack_from(head, 4)[0]
        if version not in (1, 2):
            raise ValueError("unsupported tpac version %d" % version)
        count, data_offset = struct.unpack_from("<II", head, 24)
        buf = f.read(data_offset)
    pkg_guid = _guid(head[8:24])
    items = []
    pos = 0
    try:
        for _ in range(count):
            type_guid = _guid(buf[pos:pos + 16])
            guid = _guid(buf[pos + 16:pos + 32])
            pos += 32
            item_version = 0
            if version > 1:
                item_version = _U32.unpack_from(buf, pos)[0]
                pos += 4
            n = _I32.unpack_from(buf, pos)[0]
            name = buf[pos + 4:pos + 4 + n].decode("utf-8", "replace")
            pos += 4 + n
            n = _U64.unpack_from(buf, pos)[0]
            metadata = buf[pos + 8:pos + 8 + n]
            pos += 8 + n + 8  # + metadata checksum
            n = _I32.unpack_from(buf, pos)[0]
            pos += 4
            segs = []
            for _ in range(n):
                off, act, sto, owner, stype, _u1, _u2, fmt = _SEG.unpack_from(buf, pos)
                pos += _SEG.size
                segs.append(Segment(off, act, sto, _guid(owner), _guid(stype), fmt))
            n = _I32.unpack_from(buf, pos)[0]
            pos += 4
            deps = []
            for _ in range(n):
                deps.append((_guid(buf[pos:pos + 16]), _guid(buf[pos + 16:pos + 32]),
                             _guid(buf[pos + 32:pos + 48])))
                pos += 48
            items.append(Item(type_guid, guid, item_version, name, metadata, segs, deps))
    except struct.error as e:
        raise ValueError("corrupt tpac header in %s: %s" % (path, e))
    return Package(path, pkg_guid, version, items)


def lz4_block_decompress(src, uncompressed_size):
    """Decode one raw LZ4 block (no frame header)."""
    dst = bytearray()
    i = 0
    n = len(src)
    try:
        while i < n:
            tok = src[i]
            i += 1
            lit = tok >> 4
            if lit == 15:
                while True:
                    b = src[i]
                    i += 1
                    lit += b
                    if b != 255:
                        break
            if lit:
                dst += src[i:i + lit]
                i += lit
            if i >= n:
                break  # last sequence has literals only
            off = src[i] | (src[i + 1] << 8)
            i += 2
            ml = tok & 15
            if ml == 15:
                while True:
                    b = src[i]
                    i += 1
                    ml += b
                    if b != 255:
                        break
            ml += 4
            start = len(dst) - off
            if off == 0 or start < 0:
                raise ValueError("bad LZ4 match offset")
            if off >= ml:
                dst += dst[start:start + ml]
            else:  # overlapping copy repeats the last `off` bytes
                dst += (dst[start:] * (ml // off + 1))[:ml]
    except IndexError:
        raise ValueError("truncated LZ4 block")
    if len(dst) != uncompressed_size:
        raise ValueError("LZ4 size mismatch: %d != %d" % (len(dst), uncompressed_size))
    return bytes(dst)


class _Reader:
    __slots__ = ("b", "p")

    def __init__(self, b, p=0):
        self.b = b
        self.p = p

    def u32(self):
        v = _U32.unpack_from(self.b, self.p)[0]
        self.p += 4
        return v

    def i32(self):
        v = _I32.unpack_from(self.b, self.p)[0]
        self.p += 4
        return v

    def f32(self, n=1):
        v = struct.unpack_from("<%df" % n, self.b, self.p)
        self.p += 4 * n
        return v if n != 1 else v[0]

    def byte(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def guid(self):
        v = _guid(self.b[self.p:self.p + 16])
        self.p += 16
        return v

    def string(self):
        n = self.i32()
        v = bytes(self.b[self.p:self.p + n]).decode("utf-8", "replace")
        self.p += n
        return v


def _data(pkg, item, data_type):
    seg = item.segment(data_type)
    if seg is None:
        raise ValueError("%s has no %s segment" % (item.name, data_type))
    return pkg.read_segment(seg)


def read_skeleton(pkg, item):
    r = _Reader(_data(pkg, item, DATA_SKELETON_DEF))
    name = r.string()
    bones = []
    for _ in range(r.i32()):
        bname = r.string()
        parent = r.i32()
        m = r.f32(16)
        # Row-major as stored (row-vector convention, translation in row 4).
        # v1.5.7: the 4th column holds 0 / denormal junk and M44 is 0; make it (0,0,0,1).
        rest = [[m[0], m[1], m[2], 0.0], [m[4], m[5], m[6], 0.0],
                [m[8], m[9], m[10], 0.0], [m[12], m[13], m[14], 1.0]]
        bones.append({"name": bname, "parent": parent, "rest": rest})
    return {"name": name, "guid": item.guid, "bones": bones}


def _track(r, width):
    """One key track: two unknown uints, count, all times, then all values."""
    r.p += 8
    n = r.u32()
    times = list(r.f32(n)) if n else []
    flat = r.f32(n * 4) if n else ()
    vals = [flat[k:k + width] for k in range(0, 4 * n, 4)]
    return times, vals


def _anim_meta(item):
    # version, geometry guid, bool, skeleton guid, bone count, duration, int
    r = _Reader(item.metadata)
    r.u32()
    r.p += 17
    skel = r.guid()
    bone_num = r.i32()
    duration = r.i32()
    return skel, bone_num, duration


def read_animation(pkg, item):
    """Keys of one SkeletalAnimation. Key times are frame indices (floats).

    Per bone: rot_quats are (w, x, y, z) as stored; pos values are (x, y, z, w).
    Bones are indexed like the skeleton's bones (the data carries no names).
    v1.5.7: root_pos w is sometimes NaN; only x, y, z carry meaning.
    """
    skel, bone_num, duration = _anim_meta(item)
    r = _Reader(_data(pkg, item, DATA_ANIMATION_DEF))
    name = r.string()
    bones = []
    for _ in range(r.i32()):
        rt, rq = _track(r, 4)
        pt, pv = _track(r, 4)
        bones.append({"rot_times": rt, "rot_quats": rq, "pos_times": pt, "pos": pv})
    t, v = _track(r, 4)
    root_pos = {"times": t, "values": v}
    t, v = _track(r, 3)  # stored as vec4, 4th float unused
    root_scale = {"times": t, "values": v}
    return {"name": name, "guid": item.guid, "skeleton_guid": skel, "bone_num": bone_num,
            "duration": duration, "bones": bones, "root_pos": root_pos, "root_scale": root_scale}


# Byte sizes after the usage type string (uint + floats), from TpacTool.
_USAGE_SIZE = {"displacement": 4 + 16 + 4, "quad_movement": 16, "bip_mov_ik": 32,
               "blend": 12, "mount_change": 12}


def read_clip_meta(item):
    """AnimationClip metadata. src_from/src_to are frame indices into the master.

    v1.5.7: clips are metadata version 6, laid out like TpacTool's version 5.
    The master guid comes from the metadata; the first dependency agrees for
    most clips but not all (generated clips), so it is not used.
    """
    r = _Reader(item.metadata)
    version = r.u32()
    duration, src_from, src_to = r.f32(3)
    r.p += 12 + 4  # params 1-3, priority
    master = r.guid()
    r.p += 16  # step points
    for _ in range(5):  # sound, voice, facial, blends_with, continue_with
        r.string()
    r.p += 8  # left/right hand pose
    r.string()  # combat parameter
    r.p += 8 + 1 + 4  # blend in/out, do_not_interpolate, int
    if version >= 4:
        for _ in range(3):
            r.string()
        if version >= 5:
            r.p += 1
        r.p += 6
    else:
        r.p += 4
    flags = [r.string() for _ in range(r.i32())]
    usages = []
    for _ in range(r.i32()):
        kind = r.string()
        if kind not in _USAGE_SIZE:
            usages.append(kind)  # unknown payload size: stop here, keep what we have
            break
        r.p += _USAGE_SIZE[kind]
        usages.append(kind)
    return {"name": item.name, "guid": item.guid, "master_guid": master,
            "src_from": src_from, "src_to": src_to, "duration_s": duration,
            "flags": flags, "usages": usages}


def asset_dir(game_dir):
    return os.path.join(game_dir, "Modules", "Native", "AssetPackages")


def _stamp(path):
    st = os.stat(path)
    return [st.st_size, int(st.st_mtime)]


def find_human_catalog(game_dir, skeleton_guid=HUMAN_SKELETON_GUID):
    """Clips of vanilla (Native) animations that drive the given skeleton.

    Returns a JSON-serialisable dict; `sources` (size, mtime) lets a caller
    decide whether a cached copy is still valid.
    shortcut: Native module only; DLC/mod animation packages are ignored.
    """
    d = asset_dir(game_dir)
    anim_path = os.path.join(d, "animations.tpac")
    clip_path = os.path.join(d, "animation_clips.tpac")
    masters = {}
    for it in open_package(anim_path).items:
        if it.type_guid != TYPE_ANIMATION:
            continue
        skel, bone_num, duration = _anim_meta(it)
        if skel == skeleton_guid:
            seg = it.segment(DATA_ANIMATION_DEF)
            # v1.5.7: some masters hold no keys at all; their data is just the
            # name plus empty tracks (24 bytes per bone + 24 for the root tracks).
            empty = 8 + len(it.name.encode("utf-8")) + 24 * bone_num + 24
            masters[it.guid] = {"name": it.name, "bone_num": bone_num, "duration": duration,
                                "keyed": seg is not None and seg.actual_size > empty}
    clips = []
    for it in open_package(clip_path).items:
        if it.type_guid != TYPE_CLIP:
            continue
        c = read_clip_meta(it)
        m = masters.get(c["master_guid"])
        if m is not None:
            c["master_name"] = m["name"]
            clips.append(c)
    clips.sort(key=lambda c: c["name"])
    return {"skeleton_guid": skeleton_guid, "animations_tpac": anim_path,
            "sources": {anim_path: _stamp(anim_path), clip_path: _stamp(clip_path)},
            "masters": masters, "clips": clips}


def find_master(game_dir, guid, pkg=None):
    """(package, item) of the SkeletalAnimation with this guid, or (pkg, None)."""
    if pkg is None:
        pkg = open_package(os.path.join(asset_dir(game_dir), "animations.tpac"))
    return pkg, pkg.by_guid(guid)


def find_human_skeleton(game_dir, guid=HUMAN_SKELETON_GUID):
    """(package, item) of the skeleton; core_game.tpac first, then every Native package."""
    d = asset_dir(game_dir)
    first = os.path.join(d, "core_game.tpac")
    paths = [first] + sorted(os.path.join(d, n) for n in os.listdir(d)
                             if n.endswith(".tpac") and n != "core_game.tpac")
    for p in paths:
        if not os.path.isfile(p):
            continue
        pkg = open_package(p)
        it = pkg.by_guid(guid)
        if it is not None and it.type_guid == TYPE_SKELETON:
            return pkg, it
    raise LookupError("skeleton %s not found under %s" % (guid, d))
