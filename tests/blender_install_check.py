"""Installs dist\\bannerlord_blender_link.zip the way a user does (Install from Disk) into an isolated user
scripts folder and enables it. Run with BLENDER_USER_SCRIPTS set to an empty temp folder (see run-harness.ps1):

    blender --background --factory-startup --python tests/blender_install_check.py -- <zip> [game_dir]

Game dir: argument, else BANNERLORD_DIR; without one the catalog check is skipped. Exit code = number of failed checks.
"""
import os
import sys

import addon_utils
import bpy

args = sys.argv[sys.argv.index("--") + 1:]
fails = []


def check(name, ok, detail=""):
    print(("INSTALL_PASS " if ok else "INSTALL_FAIL ") + name + " :: " + str(detail), flush=True)
    if not ok:
        fails.append(name)


scripts = bpy.utils.user_resource("SCRIPTS")
check("isolated user scripts folder", os.environ.get("BLENDER_USER_SCRIPTS") and
      os.path.normcase(scripts) == os.path.normcase(os.environ["BLENDER_USER_SCRIPTS"]), scripts)
if fails:
    sys.exit(len(fails))  # never install into the real user profile
r = bpy.ops.preferences.addon_install(filepath=args[0], overwrite=True)
mod = addon_utils.enable("bannerlord_blender_link", default_set=True)
check("zip installs and enables", r == {"FINISHED"} and mod is not None, mod and mod.__file__)
addon = bpy.context.preferences.addons.get("bannerlord_blender_link")
check("add-on preferences (game folder) exist", addon is not None and addon.preferences is not None
      and hasattr(addon.preferences, "game_dir"), addon and addon.preferences)
check("Send to Bannerlord and Vanilla Animation operators registered",
      hasattr(bpy.ops.bl_link, "push") and hasattr(bpy.ops.bl_link, "anim_apply"), "")
game = args[1] if len(args) > 1 else os.environ.get("BANNERLORD_DIR", "")
if game and os.path.isdir(game):
    addon.preferences.game_dir = game
    r = bpy.ops.bl_link.anim_refresh()
    n = len(bpy.context.window_manager.bl_anim_list.items)
    check("Refresh catalog through the preference", r == {"FINISHED"} and n == 35, "%s, %d clips listed" % (r, n))
sys.exit(len(fails))
