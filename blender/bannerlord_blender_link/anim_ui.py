"""Sidebar panel 'Vanilla Animation': pick a vanilla clip from the user's own game install and bake it onto a rig."""
import json
import os
import textwrap

import bpy

from . import anim

DEFAULT_GAME = r"C:\Program Files (x86)\Steam\steamapps\common\Mount & Blade II Bannerlord"
_CURATED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "curated_animations.json")


def game_dir(context):
    """Add-on preference, else BANNERLORD_DIR, else the default Steam folder."""
    addon = context.preferences.addons.get(__package__)
    d = addon.preferences.game_dir if addon and addon.preferences else ""
    return bpy.path.abspath(d) if d else os.environ.get("BANNERLORD_DIR", DEFAULT_GAME)


def find_target(context):
    """The chosen armature, else the active armature, else the armature of the active skinned mesh."""
    s = context.scene.bl_anim
    if s.target:
        return s.target
    o = context.active_object
    if o is None:
        return None
    if o.type == "ARMATURE":
        return o
    for md in getattr(o, "modifiers", ()):
        if md.type == "ARMATURE" and md.object:
            return md.object
    return o.parent if o.parent and o.parent.type == "ARMATURE" else None


def fill_list(context):
    """Curated clips (default) or every non-additive human clip, from the loaded catalog."""
    wm = context.window_manager.bl_anim_list
    wm.items.clear()
    gd = anim._cache.get(game_dir(context))
    if gd is None:
        return 0
    if wm.show_all:
        rows = [(c["name"], "", "", c["master_name"]) for _, c in sorted(gd.clips.items()) if not anim.is_additive(c)]
    else:
        with open(_CURATED, "r", encoding="utf-8") as f:
            rows = [(e["clip"], e["label"], e["group"], gd.clips[e["clip"]]["master_name"])
                    for e in json.load(f) if e["clip"] in gd.clips]
    for name, label, group, master in rows:
        it = wm.items.add()
        it.name, it.label, it.group, it.master = name, label, group, master
    wm.index = min(wm.index, len(rows) - 1) if rows else 0
    return len(rows)


class BLLINK_AnimPrefs(bpy.types.AddonPreferences):
    bl_idname = __package__
    game_dir: bpy.props.StringProperty(
        name="Game folder", subtype="DIR_PATH",
        description="Mount & Blade II Bannerlord install folder. Empty = BANNERLORD_DIR or the default Steam folder")

    def draw(self, context):
        self.layout.prop(self, "game_dir")


class BLLINK_AnimItem(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty()  # clip name
    label: bpy.props.StringProperty()
    group: bpy.props.StringProperty()
    master: bpy.props.StringProperty()


def _refill(self, context):
    fill_list(context)


class BLLINK_AnimList(bpy.types.PropertyGroup):  # on the WindowManager: never saved into the .blend
    items: bpy.props.CollectionProperty(type=BLLINK_AnimItem)
    index: bpy.props.IntProperty()
    show_all: bpy.props.BoolProperty(name="All human clips", update=_refill,
                                     description="List every vanilla human clip instead of the curated list "
                                                 "(additive *_adder clips stay hidden)")
    report: bpy.props.StringProperty()


class BLLINK_AnimSettings(bpy.types.PropertyGroup):
    target: bpy.props.PointerProperty(
        name="Armature", type=bpy.types.Object, poll=lambda self, o: o.type == "ARMATURE",
        description="Rig to animate. Empty = the active armature, or the armature of the active skinned mesh")
    mode: bpy.props.EnumProperty(name="Mode", default=anim.WORLD_AIM, items=(
        (anim.WORLD_AIM, "World aim", "Bones point where the vanilla bones point (handles A/T pose and roll differences)"),
        (anim.WORLD_DELTA, "World delta", "Copy each bone's world rotation change from the rest pose"),
        (anim.LOCAL, "Local (debug)", "Copy local rotations as stored; only right when the bone axes are the game's")))
    speed: bpy.props.FloatProperty(name="Speed", default=1.0, min=0.05, max=10.0,
                                   description="Playback speed multiplier (the game may speed up locomotion with movement speed)")
    in_place: bpy.props.BoolProperty(name="In place", description="Drop the horizontal root motion (keeps height)")
    distribute_twist: bpy.props.BoolProperty(
        name="Distribute forearm twist",
        description="For clips whose twist bones are not animated: give half of the hand's roll to foretwist1. "
                    "Not verified against the game; off shows the data as stored")


class BLLINK_UL_clips(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index=0):
        row = layout.row()
        if item.label:
            row.label(text=item.label)
            row.label(text=item.name)
        else:
            row.label(text=item.name)

    def filter_items(self, context, data, propname):
        f = self.filter_name.lower()
        items = getattr(data, propname)
        return [self.bitflag_filter_item if not f or f in ("%s %s %s %s" % (i.name, i.label, i.group, i.master)).lower()
                else 0 for i in items], []


class BLLINK_OT_anim_refresh(bpy.types.Operator):
    bl_idname = "bl_link.anim_refresh"
    bl_label = "Refresh catalog"
    bl_description = "Read the clip list and skeleton from the game install"

    def execute(self, context):
        d = game_dir(context)
        try:
            gd = anim.game_data(d, refresh=True)
        except Exception as e:
            self.report({"ERROR"}, "Cannot read the game at %s: %s" % (d, e))
            return {"CANCELLED"}
        n = fill_list(context)
        context.window_manager.bl_anim_list.report = "%d clips listed, %d human clips in the game" % (n, len(gd.clips))
        return {"FINISHED"}


def _gd(op, context):
    try:
        return anim.game_data(game_dir(context))
    except Exception as e:
        op.report({"ERROR"}, "Cannot read the game at %s: %s" % (game_dir(context), e))
        return None


class BLLINK_OT_anim_apply(bpy.types.Operator):
    bl_idname = "bl_link.anim_apply"
    bl_label = "Apply"
    bl_description = "Bake the selected vanilla clip onto the armature (your own action is kept and can be restored)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        wm, s = context.window_manager.bl_anim_list, context.scene.bl_anim
        obj = find_target(context)
        if obj is None:
            self.report({"ERROR"}, "Select an armature or a skinned mesh, or pick the armature")
            return {"CANCELLED"}
        if not (0 <= wm.index < len(wm.items)):
            self.report({"ERROR"}, "Pick a clip (press Refresh catalog first)")
            return {"CANCELLED"}
        gd = _gd(self, context)
        if gd is None:
            return {"CANCELLED"}
        if context.mode == "EDIT_ARMATURE":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            i = anim.apply_clip(obj, gd, wm.items[wm.index].name, s.mode, s.speed, s.in_place, s.distribute_twist)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        um = i["unmatched_target"]
        wm.report = "%s on %s: %d bones matched%s, scale %.2f, frames %d-%d at %.4g fps (clip %.1f fps%s)%s" % (
            i["clip"], obj.name, i["matched"], ", unmatched: " + ", ".join(um[:4]) + ("..." if len(um) > 4 else "") if um else "",
            i["scale"], i["frames"][0], i["frames"][1], i["fps"], i["native_fps"], ", loops" if i["loops"] else "",
            ", twist bones static" + (" (distributed)" if i["twist_distributed"] else "") if i["twist_static"] else "")
        if i["matched"] == 0:
            self.report({"WARNING"}, "No bone names match the vanilla skeleton")
        else:
            self.report({"INFO"}, wm.report)
        return {"FINISHED"}


class BLLINK_OT_anim_restore(bpy.types.Operator):
    bl_idname = "bl_link.anim_restore"
    bl_label = "Restore my action"
    bl_description = "Remove the vanilla clip and give back the armature's own action, rotation modes and frame range"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = find_target(context)
        if obj is None:
            self.report({"ERROR"}, "No armature")
            return {"CANCELLED"}
        anim.restore(obj)
        context.window_manager.bl_anim_list.report = "Restored " + obj.name
        return {"FINISHED"}


class BLLINK_OT_anim_make_skeleton(bpy.types.Operator):
    bl_idname = "bl_link.anim_make_skeleton"
    bl_label = "Create vanilla skeleton"
    bl_description = "Add an armature with the game's human_skeleton rest pose (Z up, faces +Y like in the game)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        gd = _gd(self, context)
        if gd is None:
            return {"CANCELLED"}
        obj = anim.make_armature(gd.skeleton)
        for o in context.view_layer.objects:
            o.select_set(o is obj)
        context.view_layer.objects.active = obj
        return {"FINISHED"}


class BLLINK_PT_anim(bpy.types.Panel):
    bl_label = "Vanilla Animation"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Bannerlord"

    def draw(self, context):
        wm, s = context.window_manager.bl_anim_list, context.scene.bl_anim
        col = self.layout.column()
        addon = context.preferences.addons.get(__package__)
        if addon and addon.preferences:
            col.prop(addon.preferences, "game_dir")
        else:
            col.label(text="Game: " + game_dir(context))
        row = col.row(align=True)
        row.operator("bl_link.anim_refresh", icon="FILE_REFRESH")
        row.prop(wm, "show_all", toggle=True)
        col.template_list("BLLINK_UL_clips", "", wm, "items", wm, "index", rows=8)
        col.prop(s, "target")
        t = find_target(context)
        col.label(text="Target: " + (t.name if t else "none"), icon="ARMATURE_DATA")
        col.prop(s, "mode")
        row = col.row(align=True)
        row.prop(s, "speed")
        row.prop(s, "in_place", toggle=True)
        col.prop(s, "distribute_twist")
        row = col.row(align=True)
        row.operator("bl_link.anim_apply", icon="PLAY")
        row.operator("bl_link.anim_restore", icon="LOOP_BACK")
        col.operator("bl_link.anim_make_skeleton", icon="OUTLINER_OB_ARMATURE")
        if wm.report:
            box = col.box()
            for line in textwrap.wrap(wm.report, 44):  # sidebar labels do not wrap
                box.label(text=line)


_classes = (BLLINK_AnimPrefs, BLLINK_AnimItem, BLLINK_AnimList, BLLINK_AnimSettings, BLLINK_UL_clips,
            BLLINK_OT_anim_refresh, BLLINK_OT_anim_apply, BLLINK_OT_anim_restore, BLLINK_OT_anim_make_skeleton,
            BLLINK_PT_anim)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.bl_anim_list = bpy.props.PointerProperty(type=BLLINK_AnimList)
    bpy.types.Scene.bl_anim = bpy.props.PointerProperty(type=BLLINK_AnimSettings)


def unregister():
    del bpy.types.Scene.bl_anim
    del bpy.types.WindowManager.bl_anim_list
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
