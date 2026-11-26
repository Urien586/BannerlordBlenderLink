bl_info = {
    "name": "Bannerlord Blender Link",
    "author": "Urien586",
    "version": (0, 2, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > Bannerlord",
    "description": "Export selected objects to a Bannerlord module's AssetSources and tell the open Modding Kit editor "
                   "to reload them; preview vanilla game animations on your rig",
    "category": "Import-Export",
}

import os
import re
import socket

import bpy
from bpy.app.handlers import persistent

from . import anim_ui

PORT = 52740  # must match BlenderLink.SubModule.Port
_LOD_RX = re.compile(r"[._]lod\d+$", re.IGNORECASE)
_SAFE_RX = re.compile(r"[^A-Za-z0-9_.\-]")


def meta_mesh_name(obj_name):
    """Bannerlord groups 'foo', 'foo.lod1' ... into meta mesh 'foo'. Max 128 chars, like the module's name check."""
    return _LOD_RX.sub("", _SAFE_RX.sub("_", obj_name))[:128]


def send(line, timeout=5.0):
    with socket.create_connection(("127.0.0.1", PORT), timeout=timeout) as s:
        s.sendall((line + "\n").encode("utf-8"))
        return s.makefile("r", encoding="utf-8").readline().strip()


def export_selected(context):
    """One binary FBX per meta mesh into <module>/AssetSources/<subfolder>. Returns meta mesh names."""
    props = context.scene.bl_link
    module = bpy.path.abspath(props.module_dir)
    if not os.path.isfile(os.path.join(module, "SubModule.xml")):
        raise RuntimeError("Module folder has no SubModule.xml: " + module)
    out_dir = os.path.join(module, "AssetSources", props.subfolder)
    os.makedirs(out_dir, exist_ok=True)

    # Edit Mode: object operators refuse to run and the mesh data is stale until we leave it.
    if context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    # Key by lower-case name: Windows file names and the module's name match ignore case.
    groups = {}
    for obj in context.selected_objects:
        if obj.type == "MESH":
            groups.setdefault(meta_mesh_name(obj.name).lower(), []).append(obj)
    if not groups:
        raise RuntimeError("Select at least one mesh object")
    # The FBX replaces the whole meta mesh, so every LOD of a selected group goes in, selected or not.
    for obj in context.view_layer.objects:
        key = meta_mesh_name(obj.name).lower()
        if obj.type == "MESH" and key in groups and obj not in groups[key]:
            groups[key].append(obj)

    selected = list(context.selected_objects)
    active = context.view_layer.objects.active
    unhidden = []
    try:
        names = []
        for objs in groups.values():
            objs.sort(key=lambda o: o.name)
            name = meta_mesh_name(objs[0].name)
            names.append(name)
            for o in context.view_layer.objects:
                o.select_set(False)
            for o in objs:
                if o.hide_get():
                    o.hide_set(False)
                    unhidden.append(o)
                o.select_set(True)
            context.view_layer.objects.active = objs[0]
            # Write next to the target (without .fbx, so nothing scans it) and rename, so the editor never reads a half-written file.
            final = os.path.join(out_dir, name + ".fbx")
            tmp = final + ".part"
            try:
                bpy.ops.export_scene.fbx(
                    filepath=tmp,
                    use_selection=True,
                    object_types={"MESH"},
                    apply_scale_options="FBX_SCALE_ALL",
                    mesh_smooth_type="FACE",
                    use_mesh_modifiers=True,
                    bake_anim=False,
                    path_mode="AUTO",
                )
                os.replace(tmp, final)
            except BaseException:
                if os.path.exists(tmp):
                    os.remove(tmp)
                raise
    finally:
        for o in unhidden:
            o.hide_set(True)
        for o in context.view_layer.objects:
            o.select_set(o in selected)
        context.view_layer.objects.active = active
    return sorted(names)


def push(context):
    names = export_selected(context)
    try:
        reply = send("RELOAD " + " ".join(names))
    except OSError as e:
        reply = "editor not reachable (%s)" % e
    return names, reply


class BLLINK_OT_push(bpy.types.Operator):
    bl_idname = "bl_link.push"
    bl_label = "Send to Bannerlord"
    bl_description = "Export selected meshes to AssetSources and reload them in the editor"

    def execute(self, context):
        try:
            names, reply = push(context)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%s -> %s" % (", ".join(names), reply))
        return {"FINISHED"}


class BLLINK_OT_ping(bpy.types.Operator):
    bl_idname = "bl_link.ping"
    bl_label = "Ping editor"

    def execute(self, context):
        try:
            self.report({"INFO"}, send("PING"))
        except OSError as e:
            self.report({"WARNING"}, "editor not reachable (%s)" % e)
        return {"FINISHED"}


class BLLINK_Props(bpy.types.PropertyGroup):
    module_dir: bpy.props.StringProperty(name="Module folder", subtype="DIR_PATH",
                                         description="Your own module folder (the one with SubModule.xml)")
    subfolder: bpy.props.StringProperty(name="AssetSources subfolder", default="blender_link")
    on_save: bpy.props.BoolProperty(name="Send on save", default=False,
                                    description="Export and reload the selected meshes every time the .blend is saved")


class BLLINK_PT_panel(bpy.types.Panel):
    bl_label = "Bannerlord Link"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Bannerlord"

    def draw(self, context):
        p = context.scene.bl_link
        col = self.layout.column()
        col.prop(p, "module_dir")
        col.prop(p, "subfolder")
        col.prop(p, "on_save")
        col.operator("bl_link.push", icon="EXPORT")
        col.operator("bl_link.ping", icon="LINKED")


@persistent
def _on_save(_dummy):
    ctx = bpy.context
    if getattr(ctx.scene, "bl_link", None) and ctx.scene.bl_link.on_save and ctx.selected_objects:
        try:
            names, reply = push(ctx)
            print("[BlenderLink] %s -> %s" % (names, reply))
        except Exception as e:
            print("[BlenderLink] save push failed:", e)


_classes = (BLLINK_Props, BLLINK_OT_push, BLLINK_OT_ping, BLLINK_PT_panel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.bl_link = bpy.props.PointerProperty(type=BLLINK_Props)
    bpy.app.handlers.save_post.append(_on_save)
    anim_ui.register()


def unregister():
    anim_ui.unregister()
    if _on_save in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.remove(_on_save)
    del bpy.types.Scene.bl_link
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
