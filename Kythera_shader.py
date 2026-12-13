bl_info = {
    "name": "Kythera Shader",
    "author": "Jideeh",
    "version": (1, 9, 0),
    "blender": (5, 0, 0),
    "location": "View3D > Sidebar > Kythera",
    "description": "Swap ZZZ shaders for Kythera's ZZZ Shader and carry over textures. "
                   "Works on Setup-Wizard models and raw ZZZ FBX exports.",
    "category": "Material",
}

import os
import re
import io
import math
import colorsys
import json
import time
import shutil
import zipfile
import threading
#yes we're downloading stuff from the internet inside blender, what could go wrong lol
import urllib.request
import bpy
import numpy as np
from mathutils import Matrix, Vector
from bpy.props import StringProperty, BoolProperty, PointerProperty, IntProperty, FloatProperty
from bpy.types import Operator, Panel, AddonPreferences
from bpy_extras.io_utils import ImportHelper


#constants n stuff

#setup wizard mat names and wat suffix the new mat gets
_KYSH_BODY_MATERIALS = {
    "ZZZ Shader Body": " (Body)",
    "ZZZ Shader Body 2": " (Body 2)",
    "ZZZ Shader Body3/Leg": " (Body3/Leg)",
    "ZZZ Shader Hair": " (Hair)",
    "ZZZ Shader Weapon": " (Weapon)",
    "ZZZ Shader Eye": " (Eye)",
    "ZZZ EyeHighlights": " (EyeHighlight)",
}
_KYSH_FACE_MATERIAL = "ZZZ Shader Face"
_KYSH_EYE_TRANSPARENT = "Eye Transparent"
_KYSH_BODY_PREFIX = "Kythera's ZZZ Shader V"
_KYSH_FACE_PREFIX = "Kythera's ZZZ Face Shader V"
#.001 .002 .003 blender's favorite hobby is duplicating things
_KYSH_DUP = re.compile(r"\.\d{3}$")
_KYSH_BODY_MAPS = (
    ("_D", "Body_D", "_D Map"),
    ("_M", "Body_M", "_M Map"),
    ("_A", "Body_A", "_A Map"),
    ("_N", "Body_N", "_N Map"),
)
_KYSH_MAP_SOCKETS = ("_D Map", "_M Map", "_A Map", "_N Map")
# these r data textures so no color managment on them ever
_KYSH_NONCOLOR_NODES = ("Body_M", "Body_A", "Body_N")

#raw fbx unity tex slots in the json mapped to kythera map suffix
_KYSH_JSON_SLOTS = {
    "_MainTex": "_D",
    "_OtherDataTex": "_M",
    "_OtherDataTex2": "_A",
    "_LightTex": "_N",
}
_KYSH_IMG_EXTS = (".png", ".tga", ".jpg", ".jpeg", ".dds", ".tif", ".tiff", ".bmp", ".exr")

#face direction stuff
_KYSH_GN_NAME = "Kythera ZZZ Face Vectors (Auto)"
_KYSH_GN_MOD = "Kythera Face Vectors"
_KYSH_SUN_NAME = "Kythera Sun"
_KYSH_HEAD_SUFFIX = " Head Direction"
_KYSH_HEAD_BONES = (
    "Bip001 Head", "DEF-head", "ORG-head", "head", "Head",
    "J_Bip_C_Head", "Head_M", "mixamorig:Head",
)
#sun defaults stolen straight from the Sun obj in kytheras blend lol
_KYSH_SUN_ROT = (0.8285405039787292, 0.0, -2.181661367416382)
_KYSH_SUN_ENERGY = 2.0

#what a mat ends up as
_K_BODY, _K_FACE, _K_HIDE, _K_SKIP = "BODY", "FACE", "HIDE", "SKIP"
_K_DELETE, _K_EYE = "DELETE", "EYE"

_KYSH_EYE_SHADOW = "Eye Shadow"
_KYSH_EYE_HL = "Eye Highlights"
_KYSH_EYE_HL_PREFIX = "Kythera's ZZZ Eye Highlights"
_KYSH_EYE_SHADOW_PREFIX = "Kythera's ZZZ Eye Shadow"
_KYSH_SRC = {}
_KYSH_ROLE = "kysh_role"
_KYSH_OL_GN = "Kythera ZZZ Outlines"
_KYSH_OL_FAST_GN = "Kythera ZZZ Outlines (Fast)"
_KYSH_OL_MOD = "Kythera Outlines"
_KYSH_OL_FACE_MOD = "Kythera Face Outlines"
_KYSH_OL_SUFFIX = " Outline"
_KYSH_OL_HIDDEN = "Kythera Outline Hidden"
_KYSH_OL_WELD = "kysh_ol_weld"
_KYSH_OL_WIDTH = "kysh_ol_width"
_KYSH_OL_MAT = "kysh_ol_mat"
_KYSH_OL_THICKNESS = 0.075
_KYSH_OL_FACE_THICKNESS = 0.001
_KYSH_OL_MASTER = "kysh_ol_master"
_KYSH_OL_VGROUP = "Kythera Outline Width"
_KYSH_EYE_TAG = "kysh_eye"


#lil helpers

def _kysh_strip_dup(name):
    return _KYSH_DUP.sub("", name)

#picks the newest version bc nobody deletes the old ones, me included
def _kysh_pick_latest(mats, prefix):
    best = None
    best_v = -1
    for mt in mats:
        rest = mt.name[len(prefix):]
        digits = ""
        for ch in rest:
            if ch.isdigit():
                digits += ch
            else:
                break
        v = int(digits) if digits else 0
        if v > best_v:
            best_v = v
            best = mt
    return best


def _kysh_load_sources(filepath):
    with bpy.data.libraries.load(filepath, link=False) as (data_from, data_to):
        wanted = [m for m in data_from.materials
                  if m.startswith((_KYSH_FACE_PREFIX, _KYSH_BODY_PREFIX,
                                   _KYSH_EYE_HL_PREFIX, _KYSH_EYE_SHADOW_PREFIX))]
        data_to.materials = wanted
    appended = [m for m in data_to.materials if m is not None]
    body_mats = [m for m in appended if m.name.startswith(_KYSH_BODY_PREFIX)]
    face_mats = [m for m in appended if m.name.startswith(_KYSH_FACE_PREFIX)]
    body_src = _kysh_pick_latest(body_mats, _KYSH_BODY_PREFIX)
    face_src = _kysh_pick_latest(face_mats, _KYSH_FACE_PREFIX)
    hl_mats = [m for m in appended if m.name.startswith(_KYSH_EYE_HL_PREFIX)]
    _KYSH_SRC["eye_hl"] = _kysh_pick_latest(hl_mats, _KYSH_EYE_HL_PREFIX) if hl_mats else None
    sh_mats = [m for m in appended if m.name.startswith(_KYSH_EYE_SHADOW_PREFIX)]
    _KYSH_SRC["eye_shadow"] = _kysh_pick_latest(sh_mats, _KYSH_EYE_SHADOW_PREFIX) if sh_mats else None
    _KYSH_SRC["images"] = _kysh_collect_images(appended)
    return appended, body_src, face_src


def _kysh_collect_images(mats):
    names, paths = set(), set()
    seen = set()
    stack = [m.node_tree for m in mats if m.node_tree is not None]
    while stack:
        tree = stack.pop()
        if tree.as_pointer() in seen:
            continue
        seen.add(tree.as_pointer())
        for n in tree.nodes:
            if n.type == 'TEX_IMAGE' and n.image is not None:
                names.add(n.image.name)
                if n.image.filepath:
                    paths.add(n.image.filepath)
            elif n.type == 'GROUP' and n.node_tree is not None:
                stack.append(n.node_tree)
    return names, paths


#the shader blend ships its own packed lightmap, it must never win over the model's own
def _kysh_is_src_image(img):
    if img is None:
        return False
    names, paths = _KYSH_SRC.get("images") or (set(), set())
    if img.name in names:
        return True
    return img.packed_file is not None and bool(img.filepath) and img.filepath in paths


def _kysh_src_alive(key):
    src = _KYSH_SRC.get(key)
    try:
        if src is not None:
            src.name
    except ReferenceError:
        src = None
    return src

def _kysh_targets(context):
    return [o for o in context.scene.objects if o.type == 'MESH']


def _kysh_node_by_name(mat, name):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and (node.name == name or node.label == name):
            return node
    return None


def _kysh_image_from_node(mat, name):
    node = _kysh_node_by_name(mat, name)
    return node.image if node is not None else None


def _kysh_img_base(img):
    return _KYSH_DUP.sub("", os.path.splitext(_KYSH_DUP.sub("", img.name))[0])


def _kysh_find_map_image(mat, suffix):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and node.image is not None:
            if node.label and node.label.endswith(suffix):
                return node.image
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and node.image is not None:
            if _kysh_img_base(node.image).endswith(suffix):
                return node.image
    return None


def _kysh_find_group(mat):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None
    groups = [n for n in mat.node_tree.nodes if n.type == 'GROUP']
    for node in groups:
        names = [s.name for s in node.inputs]
        for sock in _KYSH_MAP_SOCKETS:
            if sock in names:
                return node
    return groups[0] if groups else None

def _kysh_link(mat, from_node, socket_name, group_node):
    if mat is None or from_node is None or group_node is None:
        return
    out = None
    for o in from_node.outputs:
        if o.name == "Color" or o.type == 'RGBA':
            out = o
            break
    if out is None and len(from_node.outputs):
        out = from_node.outputs[0]
    dst = None
    for i in group_node.inputs:
        if i.name == socket_name:
            dst = i
            break
    if out is not None and dst is not None:
        mat.node_tree.links.new(out, dst)


def _kysh_set_input(mat, socket_name, value):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    for node in mat.node_tree.nodes:
        for inp in node.inputs:
            if inp.name == socket_name:
                try:
                    inp.default_value = value
                except (TypeError, AttributeError, ValueError):
                    continue


def _kysh_set_premul(img):
    if img is None:
        return
    try:
        img.alpha_mode = 'PREMUL'
    except (TypeError, AttributeError):
        pass


def _kysh_mat_tree(mat):
    try:
        if not mat.use_nodes:
            mat.use_nodes = True
    except AttributeError:
        pass
    return mat.node_tree


def _kysh_find_lightmap_image(mat):
    if mat is None or mat.node_tree is None:
        return None
    stack = [mat.node_tree]
    seen = set()
    while stack:
        tree = stack.pop()
        if tree.name in seen:
            continue
        seen.add(tree.name)
        for n in tree.nodes:
            if n.type == 'TEX_IMAGE' and n.image is not None:
                if _kysh_is_src_image(n.image):
                    continue
                key = (n.name + n.label + n.image.name).lower().replace(" ", "").replace("_", "")
                if ("lightmap" in key and "outline" not in key) or _kysh_feeds_closure(n):
                    return n.image
            elif n.type == 'GROUP' and n.node_tree is not None:
                stack.append(n.node_tree)
    return None


def _kysh_feeds_closure(node):
    return any(l.to_node.bl_idname == 'NodeClosureOutput' for o in node.outputs for l in o.links)


def _kysh_direct_lightmap_nodes(tree):
    out = []
    for n in tree.nodes:
        if n.type != 'TEX_IMAGE' or n.name == "Face_D" or n.label == "Face_D":
            continue
        name = n.image.name.lower().replace("_", "").replace(" ", "") if n.image is not None else ""
        if _kysh_feeds_closure(n) or "lightmap" in name:
            out.append(n)
    return out


def _kysh_set_colorspace(img, suffix):
    if img is None:
        return
    try:
        img.colorspace_settings.name = 'sRGB' if suffix == "_D" else 'Non-Color'
    except TypeError:
        pass
    try:
        img.alpha_mode = 'CHANNEL_PACKED'
    except (TypeError, AttributeError):
        pass


# mat builders

def _kysh_build_body(src, images, name):
    #images is dict of suffix to image, any of em can be missing its fine
    new_mat = src.copy()
    new_mat.name = name
    group = _kysh_find_group(new_mat)
    for suffix, node_name, socket_name in _KYSH_BODY_MAPS:
        node = _kysh_node_by_name(new_mat, node_name)
        if node is None:
            continue
        img = images.get(suffix)
        if img is not None:
            _kysh_set_colorspace(img, suffix)
            node.image = img
            _kysh_link(new_mat, node, socket_name, group)
    _kysh_set_input(new_mat, "Fake SSS Intensity", 1.0)
    if images.get("_N") is not None:
        #kythera's note in the shader says set normal strength to 1 if normal map connected so yea
        _kysh_set_input(new_mat, "Normal Strength", 1.0)
    _kysh_fix_material_colorspaces(new_mat)
    return new_mat


def _kysh_fix_material_colorspaces(mat):
    #force M A N body textures to non color, returns how many got changed
    changed = 0
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return 0
    for node in mat.node_tree.nodes:
        if node.type != 'TEX_IMAGE' or node.image is None:
            continue
        if node.name in _KYSH_NONCOLOR_NODES or node.label in _KYSH_NONCOLOR_NODES:
            if node.image.colorspace_settings.name != 'Non-Color':
                try:
                    node.image.colorspace_settings.name = 'Non-Color'
                    changed += 1
                except TypeError:
                    pass
    return changed


def _kysh_fix_all_colorspaces():
    return sum(_kysh_fix_material_colorspaces(m) for m in bpy.data.materials)

def _kysh_lightmap_group_node(tree):
    #finds the group node thats wrapping the face lightmap tex
    if tree is None:
        return None
    for n in tree.nodes:
        if n.type == 'GROUP' and n.node_tree is not None:
            for inner in n.node_tree.nodes:
                if inner.type == 'TEX_IMAGE':
                    return n
    return None


_KYSH_LM_CACHE = {}


def _kysh_apply_lightmap(new_mat, lightmap_img):
    # gives the face mat its own lightmap bc male n female ones r diff
    if lightmap_img is None:
        return
    _kysh_set_colorspace(lightmap_img, "_LM")
    #v2.1 yeeted the lightmap out the nested group into a closure on the mat itself, so the old path found nothin n the blend's lightmap stayed. sus
    direct = _kysh_direct_lightmap_nodes(new_mat.node_tree)
    if direct:
        for n in direct:
            n.image = lightmap_img
        return
    face_group_node = _kysh_find_group(new_mat)
    if face_group_node is None or face_group_node.node_tree is None:
        return
    face_tree = face_group_node.node_tree
    inner = _kysh_lightmap_group_node(face_tree)
    if inner is None or inner.node_tree is None:
        return
    lm_tree = inner.node_tree
    tex = next((n for n in lm_tree.nodes if n.type == 'TEX_IMAGE'), None)
    if tex is not None and tex.image == lightmap_img:
        return

    key = (face_tree.name, lightmap_img.name)
    cached = _KYSH_LM_CACHE.get(key)
    if cached is not None:
        try:
            new_face_tree, new_lm_tree = cached
            new_face_tree.name  #ReferenceError check
            new_lm_tree.name
        except ReferenceError:
            cached = None
    if cached is None:
        new_lm_tree = lm_tree.copy()
        new_lm_tree.name = "Face Lightmap (%s)" % _kysh_img_base(lightmap_img)
        for n in new_lm_tree.nodes:
            if n.type == 'TEX_IMAGE':
                n.image = lightmap_img
        new_face_tree = face_tree.copy()
        new_face_tree.name = "%s (%s)" % (face_tree.name, _kysh_img_base(lightmap_img))
        new_inner = _kysh_lightmap_group_node(new_face_tree)
        if new_inner is not None:
            new_inner.node_tree = new_lm_tree
        _KYSH_LM_CACHE[key] = (new_face_tree, new_lm_tree)
    else:
        new_face_tree, new_lm_tree = cached

    face_group_node.node_tree = new_face_tree
    #the loose Face Lightmap node on the mat is just the shortcut for ppl to click into
    for n in new_mat.node_tree.nodes:
        if n.type == 'GROUP' and n.node_tree == lm_tree:
            n.node_tree = new_lm_tree


def _kysh_build_face(src, face_img, name=None, lightmap_img=None):
    new_mat = src.copy()
    new_mat.name = name or src.name
    node = _kysh_node_by_name(new_mat, "Face_D")
    if node is not None:
        if face_img is not None:
            _kysh_set_colorspace(face_img, "_D")
            _kysh_set_premul(face_img)
            node.image = face_img
        group = _kysh_find_group(new_mat)
        _kysh_link(new_mat, node, "_D Map", group)
    _kysh_apply_lightmap(new_mat, lightmap_img)
    return new_mat


def _kysh_fix_eye_transparent(mat):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return False
    nt = mat.node_tree
    bsdf = None
    for node in nt.nodes:
        if node.type == 'GROUP' and (node.name == "Principled BSDF" or node.label == "Principled BSDF"):
            bsdf = node
            break
    if bsdf is None:
        for node in nt.nodes:
            if node.type == 'BSDF_PRINCIPLED':
                bsdf = node
                break
    if bsdf is None:
        return False
    out_node = None
    for node in nt.nodes:
        if node.type == 'OUTPUT_MATERIAL':
            out_node = node
            if node.is_active_output:
                break
    if out_node is None:
        return False
    src = None
    for o in bsdf.outputs:
        if o.type == 'SHADER' or o.name in ("BSDF", "Shader"):
            src = o
            break
    if src is None and len(bsdf.outputs):
        src = bsdf.outputs[0]
    dst = None
    for i in out_node.inputs:
        if i.name == "Surface":
            dst = i
            break
    if src is not None and dst is not None:
        nt.links.new(src, dst)
        return True
    return False


def _kysh_eye_shadow_material(face_img):
    src = _kysh_src_alive("eye_shadow")
    if src is not None:
        src[_KYSH_ROLE] = "eye_shadow"
        return src
    #no Eye Shadow mat in the blend?? fine we cook our own like the old days
    for m in bpy.data.materials:
        if m.get(_KYSH_ROLE) != "eye_shadow" or m.node_tree is None:
            continue
        tex = next((n for n in m.node_tree.nodes if n.type == 'TEX_IMAGE'), None)
        if tex is not None and tex.image == face_img:
            return m
    mat = bpy.data.materials.new(_KYSH_EYE_SHADOW)
    mat[_KYSH_ROLE] = "eye_shadow"
    nt = _kysh_mat_tree(mat)
    nt.nodes.clear()
    tex = _kysh_new_node(nt, 'ShaderNodeTexImage', (-200, 50))
    tex.name = tex.label = "Face_D"
    tex.image = face_img
    tex.interpolation = 'Cubic'
    tex.width = 240.0
    bsdf = _kysh_new_node(nt, 'ShaderNodeBsdfTransparent', (180, 30))
    bsdf2 = _kysh_new_node(nt, 'ShaderNodeBsdfTransparent', (190, -100))
    mix = _kysh_new_node(nt, 'ShaderNodeMixShader', (380, 10))
    mix.inputs[0].default_value = 0.5
    out = _kysh_new_node(nt, 'ShaderNodeOutputMaterial', (560, 50))
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Color"])
    nt.links.new(bsdf.outputs["BSDF"], mix.inputs[1])
    nt.links.new(bsdf2.outputs["BSDF"], mix.inputs[2])
    nt.links.new(mix.outputs["Shader"], out.inputs["Surface"])
    try:
        mat.surface_render_method = 'BLENDED'
    except (AttributeError, TypeError):
        pass
    return mat


def _kysh_hl_tex(mat):
    if mat is None or mat.node_tree is None:
        return None
    for n in mat.node_tree.nodes:
        if n.type == 'TEX_IMAGE' and (n.name == "Face_D" or n.label == "Face_D"):
            return n
    return next((n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE'), None)


def _kysh_eye_hl_material(face_img):
    for m in bpy.data.materials:
        #users check skips the old one a reimport just swapped out, else it sneaks back in as an extra slot
        if m.get(_KYSH_ROLE) != "eye_highlight" or m.users == 0:
            continue
        tex = _kysh_hl_tex(m)
        if tex is not None and tex.image == face_img:
            return m
    src = _kysh_eye_hl_source()
    if src is not None:
        mat = src if src.get(_KYSH_ROLE) != "eye_highlight" and src.users == 0 else src.copy()
        return _kysh_eye_hl_prepare(mat, face_img)
    return None


def _kysh_eye_hl_prepare(mat, face_img):
    mat[_KYSH_ROLE] = "eye_highlight"
    try:
        mat.surface_render_method = 'BLENDED'
    except (AttributeError, TypeError):
        pass
    tex = _kysh_hl_tex(mat)
    if tex is not None and face_img is not None:
        tex.image = face_img
    if mat.node_tree is not None:
        for n in mat.node_tree.nodes:
            if n.type == 'VALTORGB' and len(n.color_ramp.elements):
                max(n.color_ramp.elements, key=lambda e: e.position).color = (1.0, 1.0, 1.0, 1.0)
    return mat


def _kysh_eye_hl_source():
    return _kysh_src_alive("eye_hl")


def _kysh_eye_fallback_material(obj):
    face = None
    for slot in obj.material_slots:
        m = slot.material
        if m is None or m.get(_KYSH_ROLE) or not _kysh_material_is_face(m):
            continue
        if m.get(_KYSH_EYE_TAG):
            return m
        if face is None:
            face = m
    return face


def _kysh_eye_masks(me):
    cols = me.color_attributes
    ca = cols.active_color if cols.active_color is not None else (cols[0] if len(cols) else None)
    np_loops = len(me.loops)
    if ca is None or not len(ca.data) or not np_loops or not len(me.polygons):
        return None, None
    raw = np.empty(len(ca.data) * 4, dtype=np.float32)
    ca.data.foreach_get("color_srgb" if ca.data_type == 'BYTE_COLOR' else "color", raw)
    raw = raw.reshape(-1, 4)
    if ca.domain != 'CORNER':
        vi = np.empty(np_loops, dtype=np.int32)
        me.loops.foreach_get("vertex_index", vi)
        raw = raw[vi]
    r = np.rint(raw[:, 0] * 255.0)
    g = np.rint(raw[:, 1] * 255.0)
    shadow = (r >= 1) & (r <= 2) & ((g == 0) | (g == 3))
    hl = ((r == 0) & (g == 3)) | ((r == 3) & (g == 4))
    starts = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_start", starts)
    return np.logical_and.reduceat(shadow, starts), np.logical_and.reduceat(hl, starts)


def _kysh_slot_for(obj, mat):
    mats = obj.data.materials
    for i, m in enumerate(mats):
        if m == mat:
            return i
    mats.append(mat)
    return len(mats) - 1


def _kysh_split_eyes(obj):
    me = obj.data
    shadow, hl = _kysh_eye_masks(me)
    if shadow is None:
        return 0
    face_img = _kysh_object_face_image(obj)
    allowed = np.array([m is not None and (_kysh_material_is_face(m) or m.get(_KYSH_ROLE) in ("eye_shadow", "eye_highlight"))
                        for m in me.materials] or [False], dtype=bool)
    tagged = np.array([m is not None and (bool(m.get(_KYSH_EYE_TAG)) or m.get(_KYSH_ROLE) in ("eye_shadow", "eye_highlight"))
                       for m in me.materials] or [False], dtype=bool)
    if tagged.any():
        allowed = tagged
    mi = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", mi)
    ok = allowed[np.clip(mi, 0, len(allowed) - 1)]
    changed = 0
    for mask, maker in ((shadow & ok, _kysh_eye_shadow_material), (hl & ok, _kysh_eye_hl_material)):
        if not mask.any():
            continue
        target = maker(face_img) or _kysh_eye_fallback_material(obj)
        if target is None:
            continue
        idx = _kysh_slot_for(obj, target)
        mi[mask] = idx
        changed += int(mask.sum())
    if changed:
        me.polygons.foreach_set("material_index", mi)
        me.update()
    return changed


#eyebrows n eyes share the face's lightmap, so if one of em lost it just borrow from the homie
def _kysh_object_lightmap(obj):
    if obj is None:
        return None
    for slot in obj.material_slots:
        m = slot.material
        if m is None or m.get(_KYSH_ROLE):
            continue
        base = _kysh_strip_dup(m.name)
        if _kysh_material_is_face(m) or base == _KYSH_FACE_MATERIAL or "face" in base.lower():
            img = _kysh_find_lightmap_image(m)
            if img is not None:
                return img
    return None


def _kysh_object_face_image(obj):
    for slot in obj.material_slots:
        m = slot.material
        if m is None or m.get(_KYSH_ROLE):
            continue
        img = _kysh_image_from_node(m, "Face_D") or _kysh_find_map_image(m, "Face_D")
        if img is not None:
            return img
    return None


#raw zzz fbx support, the MAT_ name _UI mats and the Materials json files

def _kysh_is_kythera(mat):
    n = mat.name
    return n.startswith(_KYSH_BODY_PREFIX) or n.startswith(_KYSH_FACE_PREFIX)


def _kysh_is_raw(mat):
    if mat.get(_KYSH_ROLE):
        return False
    base = _kysh_strip_dup(mat.name)
    if _kysh_is_kythera(mat) or base in _KYSH_BODY_MATERIALS or base in (_KYSH_FACE_MATERIAL, _KYSH_EYE_TRANSPARENT):
        return False
    return base.startswith("MAT_") or _kysh_find_map_image(mat, "_D") is not None


def _kysh_material_dir(mat):
    #folder where fbx textures live, we get it from the imgs the fbx importer alredy loaded
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and node.image is not None and node.image.filepath:
            path = bpy.path.abspath(node.image.filepath)
            folder = os.path.dirname(path)
            if os.path.isdir(folder):
                return folder
    return None

def _kysh_search_dirs(folder):
    if not folder:
        return []
    dirs = [folder]
    for sub in ("Textures", "Texture", "textures", "Tex"):
        p = os.path.join(folder, sub)
        if os.path.isdir(p):
            dirs.append(p)
    parent = os.path.dirname(folder)
    if parent and parent != folder:
        dirs.append(parent)
        for sub in ("Textures", "Texture", "textures"):
            p = os.path.join(parent, sub)
            if os.path.isdir(p):
                dirs.append(p)
    return dirs


def _kysh_find_texture_file(dirs, tex_name):
    if not tex_name:
        return None
    stem = os.path.splitext(tex_name)[0]
    for d in dirs:
        for ext in _KYSH_IMG_EXTS:
            p = os.path.join(d, stem + ext)
            if os.path.isfile(p):
                return p
    return None


def _kysh_find_lightmap_file(dirs):
    for d in dirs:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for fn in names:
            low = fn.lower()
            if "face_lightmap" in low and low.endswith(_KYSH_IMG_EXTS):
                return os.path.join(d, fn)
    return None


def _kysh_load_image(path):
    if not path:
        return None
    try:
        return bpy.data.images.load(path, check_existing=True)
    except RuntimeError:
        return None



def _kysh_read_json(path):
    #try every encoding known to man until one works, very professional rofl
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return json.load(fh)
        except (UnicodeError, ValueError):
            continue
        except OSError:
            return None
    return None


def _kysh_material_json(mat, folder):
    if not folder:
        return None
    base = _kysh_strip_dup(mat.name)
    for d in (os.path.join(folder, "Materials"), folder,
              os.path.join(os.path.dirname(folder), "Materials")):
        p = os.path.join(d, base + ".json")
        if os.path.isfile(p):
            return _kysh_read_json(p)
    return None


def _kysh_json_info(data):
    #returns shader name and a dict of slot to texture name
    if not isinstance(data, dict):
        return "", {}
    shader = ""
    sh = data.get("m_Shader")
    if isinstance(sh, dict):
        shader = sh.get("Name") or ""
    tex = {}
    envs = (data.get("m_SavedProperties") or {}).get("m_TexEnvs") or {}
    if isinstance(envs, list):  #older assetstudio layout is a list of key value dicts smh
        envs = {e.get("Key") or e.get("first"): e.get("Value") or e.get("second")
                for e in envs if isinstance(e, dict)}
    for slot, val in envs.items():
        if not isinstance(val, dict):
            continue
        t = val.get("m_Texture") or {}
        name = t.get("Name") if isinstance(t, dict) else None
        if name:
            tex[slot] = name
    return shader, tex


# the sorting hat but for materials
def _kysh_classify_raw(mat, shader):
    base = _kysh_strip_dup(mat.name).lower()
    s = shader.lower()
    if "shadowcaster" in s or "stencilshadow" in s or "hairshadow" in base:
        return _K_DELETE
    if "outline" in s or "outline" in base:
        return _K_HIDE
    if s.endswith("eye") or (not s and (base.endswith("_eye") or base.endswith("_eye_ui"))):
        return _K_EYE
    #billy's robot face runs the regular body shader, so the name only gets a vote when the json didnt name a shader
    if "uiface" in s or s.endswith("face") or (not s and ("_face" in base or "brow" in base)):
        return _K_FACE
    return _K_BODY


def _kysh_raw_images(mat, folder):
    #grabs D M A N imgs and the face lightmap for a raw fbx mat
    dirs = _kysh_search_dirs(folder)
    data = _kysh_material_json(mat, folder)
    shader, tex = _kysh_json_info(data)
    kind = _kysh_classify_raw(mat, shader)

    images = {}
    lightmap = None
    if tex:
        for slot, suffix in _KYSH_JSON_SLOTS.items():
            name = tex.get(slot)
            if not name:
                continue
            img = _kysh_load_image(_kysh_find_texture_file(dirs, name)) or _kysh_image_by_stem(os.path.splitext(name)[0], mat)
            if img is None:
                continue
            if kind in (_K_FACE, _K_EYE) and slot == "_LightTex":
                lightmap = img
            else:
                images[suffix] = img
    for slot, img in _kysh_node_slot_images(mat).items():
        suffix = _KYSH_JSON_SLOTS[slot]
        if kind in (_K_FACE, _K_EYE) and slot == "_LightTex":
            if lightmap is None:
                lightmap = img
        elif suffix not in images:
            images[suffix] = img

    # fallback, just go off the _D the importer loaded tbh
    d_img = images.get("_D") or _kysh_find_map_image(mat, "_D")
    if d_img is None and mat.use_nodes and mat.node_tree is not None:
        for n in mat.node_tree.nodes:
            if n.type == 'TEX_IMAGE' and n.image is not None:
                d_img = n.image
                break
    if d_img is not None and "_D" not in images:
        path = bpy.path.abspath(d_img.filepath) if d_img.filepath else ""
        images["_D"] = _kysh_load_image(path) if os.path.isfile(path) else d_img
    if kind == _K_BODY:
        _kysh_fill_siblings(images, mat, folder)

    if kind in (_K_FACE, _K_EYE) and lightmap is None:
        lightmap = (_kysh_load_image(_kysh_find_lightmap_file(dirs)) or _kysh_find_lightmap_image(mat)
                    or _kysh_lightmap_from_data())
    if kind == _K_BODY and images.get("_D") is None:
        kind = _K_SKIP
    return kind, images, lightmap

def _kysh_node_slot_images(mat):
    out = {}
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return out
    for node in mat.node_tree.nodes:
        if node.type != 'TEX_IMAGE' or node.image is None or not node.label:
            continue
        slot = node.label.split(" (", 1)[0].strip()
        if slot in _KYSH_JSON_SLOTS and slot not in out:
            out[slot] = node.image
    return out


def _kysh_image_by_stem(stem, mat=None):
    want = stem.lower()
    if mat is not None and mat.use_nodes and mat.node_tree is not None:
        for node in mat.node_tree.nodes:
            if node.type == 'TEX_IMAGE' and node.image is not None and _kysh_img_base(node.image).lower() == want:
                return node.image
    hits = [img for img in bpy.data.images
            if img.type == 'IMAGE' and _kysh_img_base(img).lower() == want and not _kysh_is_src_image(img)]
    for img in hits:
        if img.packed_file is not None or (img.filepath and os.path.isfile(bpy.path.abspath(img.filepath))):
            return img
    return hits[0] if hits else None


def _kysh_image_dirs(images, folder=None):
    dirs = []
    for img in images:
        if img is None or not img.filepath:
            continue
        d = os.path.dirname(bpy.path.abspath(img.filepath))
        if d and os.path.isdir(d):
            dirs.extend(_kysh_search_dirs(d))
    dirs.extend(_kysh_search_dirs(folder))
    if bpy.data.filepath:
        dirs.extend(_kysh_search_dirs(os.path.dirname(bpy.data.filepath)))
    out = []
    for d in dirs:
        if d not in out:
            out.append(d)
    return out


def _kysh_fill_siblings(images, mat=None, folder=None):
    d_img = images.get("_D")
    if d_img is None:
        return images
    m = re.match(r"^(.*?)[_\-. ]?(d|diffuse|albedo|basecolor|color)$", _kysh_img_base(d_img), re.I)
    if not m or not m.group(1):
        return images
    base = m.group(1)
    dirs = None
    for suffix in ("_M", "_A", "_N"):
        if images.get(suffix) is not None:
            continue
        img = _kysh_image_by_stem(base + suffix, mat)
        if img is None:
            if dirs is None:
                dirs = _kysh_image_dirs([d_img], folder)
            img = _kysh_load_image(_kysh_find_texture_file(dirs, base + suffix))
        if img is not None:
            images[suffix] = img
    return images


def _kysh_lightmap_from_data():
    for img in bpy.data.images:
        key = img.name.lower().replace(" ", "").replace("_", "")
        if "facelightmap" in key and not _kysh_is_src_image(img):
            return img
    return None


def _kysh_pretty(mat_name):
    n = _kysh_strip_dup(mat_name)
    if n.startswith("MAT_"):
        n = n[4:]
    if n.endswith("_UI"):
        n = n[:-3]
    return n


#light and geo nodes for face shader

#the addon used to forget the sun existed. flat earth shading era is over lmao
def _kysh_ensure_sun(context):
    scn = context.scene
    sun = scn.kythera_sun
    if sun is not None:
        try:
            if sun.name in bpy.data.objects and sun.type == 'LIGHT':
                if sun.name not in scn.objects:
                    scn.collection.objects.link(sun)
                sun.data.use_shadow = True
                return sun
        except ReferenceError:
            pass
    sun = bpy.data.objects.get(_KYSH_SUN_NAME)
    if sun is None or sun.type != 'LIGHT':
        data = bpy.data.lights.new(_KYSH_SUN_NAME, type='SUN')
        data.energy = _KYSH_SUN_ENERGY
        data.color = (1.0, 1.0, 1.0)
        data.angle = 0.009180432185530663
        sun = bpy.data.objects.new(_KYSH_SUN_NAME, data)
        sun.rotation_euler = _KYSH_SUN_ROT
        #location doesnt matter for a sun lamp but it looks lonely at the origin
        sun.location = (0.0, 0.0, 3.0)
    sun.data.use_shadow = True
    if sun.name not in scn.objects:
        scn.collection.objects.link(sun)
    scn.kythera_sun = sun
    return sun


#render shadows on, sun shadows on, world pitch black. the toon look hates ambient light
def _kysh_scene_setup(context):
    scn = context.scene
    eevee = getattr(scn, "eevee", None)
    if eevee is not None and hasattr(eevee, "use_shadows"):
        eevee.use_shadows = True
    _kysh_ensure_sun(context)
    world = scn.world
    if world is None:
        world = bpy.data.worlds.new("World")
        scn.world = world
    world.color = (0.0, 0.0, 0.0)
    if hasattr(world, "use_nodes") and not world.use_nodes:
        world.use_nodes = True
    nt = world.node_tree
    if nt is None:
        return
    bg = next((n for n in nt.nodes if n.type == 'BACKGROUND'), None)
    if bg is None:
        #no background node?? who did this to u
        bg = nt.nodes.new('ShaderNodeBackground')
        out = next((n for n in nt.nodes if n.type == 'OUTPUT_WORLD'), None) or nt.nodes.new('ShaderNodeOutputWorld')
        nt.links.new(bg.outputs[0], out.inputs["Surface"])
    col = bg.inputs["Color"]
    for link in list(col.links):
        nt.links.remove(link)
    col.default_value = (0.0, 0.0, 0.0, 1.0)


def _kysh_new_node(tree, idname, loc):
    n = tree.nodes.new(idname)
    n.location = loc
    return n


def _kysh_ensure_face_gn():
    #python port of Kytheras ZZZ Face Vectors but the objs r inputs now
    #outputs get stored as attrs on the face mesh n the face shader reads em
    #  SUN is the sun local +Z in world space, so pointing at the light
    #  RIGHT is head direction local +X in world
    #  FRONT is head direction local +Y in world
    # head direction empty gets made so these line up w what the shader wants
    g = bpy.data.node_groups.get(_KYSH_GN_NAME)
    if g is not None and g.bl_idname == 'GeometryNodeTree':
        return g
    g = bpy.data.node_groups.new(_KYSH_GN_NAME, 'GeometryNodeTree')
    iface = g.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    iface.new_socket("Sun", in_out='INPUT', socket_type='NodeSocketObject')
    iface.new_socket("Head Direction", in_out='INPUT', socket_type='NodeSocketObject')
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    for nm in ("SUN", "RIGHT", "FRONT"):
        iface.new_socket(nm, in_out='OUTPUT', socket_type='NodeSocketVector')

    gin = _kysh_new_node(g, 'NodeGroupInput', (-700, 0))
    gout = _kysh_new_node(g, 'NodeGroupOutput', (500, 0))
    g.links.new(gin.outputs["Geometry"], gout.inputs["Geometry"])

    use_rot_node = hasattr(bpy.types, "FunctionNodeRotateVector")
    rows = (
        ("SUN", "Sun", (0.0, 0.0, 1.0), 300),
        ("RIGHT", "Head Direction", (1.0, 0.0, 0.0), -100),
        ("FRONT", "Head Direction", (0.0, 1.0, 0.0), -500),
    )
    for out_name, obj_input, axis, y in rows:
        info = _kysh_new_node(g, 'GeometryNodeObjectInfo', (-450, y))
        info.transform_space = 'ORIGINAL'
        g.links.new(gin.outputs[obj_input], info.inputs["Object"])
        vec = _kysh_new_node(g, 'ShaderNodeCombineXYZ', (-450, y + 120))
        vec.inputs[0].default_value = axis[0]
        vec.inputs[1].default_value = axis[1]
        vec.inputs[2].default_value = axis[2]
        if use_rot_node:
            rot = _kysh_new_node(g, 'FunctionNodeRotateVector', (-200, y))
            g.links.new(vec.outputs[0], rot.inputs["Vector"])
            g.links.new(info.outputs["Rotation"], rot.inputs["Rotation"])
        else:
            rot = _kysh_new_node(g, 'ShaderNodeVectorRotate', (-200, y))
            rot.rotation_type = 'EULER_XYZ'
            g.links.new(vec.outputs[0], rot.inputs["Vector"])
            g.links.new(info.outputs["Rotation"], rot.inputs["Rotation"])
        norm = _kysh_new_node(g, 'ShaderNodeVectorMath', (50, y))
        norm.operation = 'NORMALIZE'
        g.links.new(rot.outputs[0], norm.inputs[0])
        g.links.new(norm.outputs["Vector"], gout.inputs[out_name])
    return g

def _kysh_iface_id(group, name, in_out):
    for it in group.interface.items_tree:
        if it.item_type == 'SOCKET' and it.in_out == in_out and it.name == name:
            return it.identifier
    return None


def _kysh_mod_set_input(mod, ident, value):
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):  #blender 5.1 and up
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            sock.value = value
            return
    mod[ident] = value  #blender 5.0 n older


def _kysh_mod_set_output_attr(mod, ident, attr):
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "outputs"):
        sock = getattr(props.outputs, ident, None)
        if sock is not None:
            sock.attribute_name = attr
            return
    mod[ident + "_attribute_name"] = attr


def _kysh_find_armature(obj):
    for m in obj.modifiers:
        if m.type == 'ARMATURE' and m.object is not None:
            return m.object
    p = obj.parent
    while p is not None:
        if p.type == 'ARMATURE':
            return p
        p = p.parent
    return None



def _kysh_find_head_bone(arm):
    bones = arm.data.bones
    for nm in _KYSH_HEAD_BONES:
        if nm in bones:
            return nm
    for b in bones:
        low = b.name.lower()
        if low.endswith("head") and "top" not in low and "end" not in low:
            return b.name
    return None


#looking for eyes in a skeleton, sounds cursed when u say it out loud
def _kysh_find_eye_bones(arm):
    left = right = None
    for b in arm.data.bones:
        low = b.name.lower().replace(" ", "_")
        if "eye" not in low or "brow" in low or "lid" in low:
            continue
        if left is None and ("_l_" in low or low.startswith("l_") or low.endswith("_l") or ".l" in low or "left" in low):
            left = b.name
        elif right is None and ("_r_" in low or low.startswith("r_") or low.endswith("_r") or ".r" in low or "right" in low):
            right = b.name
    return left, right


def _kysh_head_frame(arm, head_bone, face_obj):
    #world space right front up for the head
    up = Vector((0.0, 0.0, 1.0))
    right = None
    if arm is not None:
        lb, rb = _kysh_find_eye_bones(arm)
        if lb and rb:
            pl = arm.matrix_world @ arm.pose.bones[lb].head
            pr = arm.matrix_world @ arm.pose.bones[rb].head
            v = pr - pl
            if v.length > 1e-6:
                right = v.normalized()
    if right is None:
        #zzz and blender both got the char facing -Y so right is -X
        #if this runs ur character has no eyes and honestly thats a bigger problem
        right = Vector((-1.0, 0.0, 0.0))
    right = (right - up * right.dot(up))
    if right.length < 1e-6:
        right = Vector((-1.0, 0.0, 0.0))
    right.normalize()
    front = up.cross(right).normalized()
    return right, front, up


def _kysh_ensure_head_empty(face_obj):
    arm = _kysh_find_armature(face_obj)
    head_bone = _kysh_find_head_bone(arm) if arm is not None else None
    owner = arm if arm is not None else face_obj
    name = owner.name + _KYSH_HEAD_SUFFIX
    empty = bpy.data.objects.get(name)
    if empty is not None and empty.type == 'EMPTY':
        return empty

    if arm is not None and head_bone:
        loc = arm.matrix_world @ arm.pose.bones[head_bone].head
    else:
        loc = face_obj.matrix_world.translation.copy()
    right, front, up = _kysh_head_frame(arm, head_bone, face_obj)
    #kytheras face shader wants the same frame as the Face Shader obj in the demo file
    #at zero rot w the char facing -Y, so local +X is the chars LEFT and +Y is the back of the head
    # yea its backwards i tested it rofl
    x_axis = -right
    y_axis = -front
    mat = Matrix((
        (x_axis.x, y_axis.x, up.x, loc.x),
        (x_axis.y, y_axis.y, up.y, loc.y),
        (x_axis.z, y_axis.z, up.z, loc.z),
        (0.0, 0.0, 0.0, 1.0),
    ))

    empty = bpy.data.objects.new(name, None)
    empty.empty_display_type = 'SINGLE_ARROW'
    empty.empty_display_size = 0.15
    for coll in face_obj.users_collection:
        coll.objects.link(empty)
        break
    else:
        bpy.context.scene.collection.objects.link(empty)

    if arm is not None and head_bone:
        empty.parent = arm
        empty.parent_type = 'BONE'
        empty.parent_bone = head_bone
        bpy.context.view_layer.update()
        empty.matrix_world = mat
    else:
        empty.parent = face_obj
        empty.matrix_world = mat
    #nobody wants a floating arrow in their render lol
    empty.hide_render = True
    return empty


def _kysh_setup_face_object(context, obj, sun):
    group = _kysh_ensure_face_gn()
    mod = None
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None and (
                m.name == _KYSH_GN_MOD or m.node_group.name.startswith("Kythera's ZZZ Face Vectors")
                or m.node_group == group):
            mod = m
            break
    if mod is None:
        mod = obj.modifiers.new(_KYSH_GN_MOD, 'NODES')
    mod.node_group = group
    head = _kysh_ensure_head_empty(obj)
    _kysh_mod_set_input(mod, _kysh_iface_id(group, "Sun", 'INPUT'), sun)
    _kysh_mod_set_input(mod, _kysh_iface_id(group, "Head Direction", 'INPUT'), head)
    for nm in ("SUN", "RIGHT", "FRONT"):
        _kysh_mod_set_output_attr(mod, _kysh_iface_id(group, nm, 'OUTPUT'), nm)
    #keep it last so it sees the deformed mesh
    try:
        while obj.modifiers[-1] != mod:
            obj.modifiers.move(list(obj.modifiers).index(mod), len(obj.modifiers) - 1)
    except (AttributeError, RuntimeError):
        pass
    _kysh_ol_to_end(obj)
    obj.update_tag()
    return mod


def _kysh_material_is_face(mat):
    return mat is not None and mat.name.startswith(_KYSH_FACE_PREFIX)

def _kysh_ol_image(mat):
    for nm in ("Body_D", "Face_D"):
        img = _kysh_image_from_node(mat, nm)
        if img is not None:
            return img
    img = _kysh_find_map_image(mat, "_D")
    if img is None and mat is not None and mat.node_tree is not None:
        img = next((n.image for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image is not None), None)
    return img


def _kysh_ol_finish(mat):
    try:
        mat.surface_render_method = 'DITHERED'
    except (AttributeError, TypeError):
        pass
    mat.use_backface_culling = True
    try:
        mat.use_backface_culling_shadow = True
    except AttributeError:
        pass


def _kysh_ol_hidden_material():
    mat = bpy.data.materials.get(_KYSH_OL_HIDDEN)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(_KYSH_OL_HIDDEN)
    mat[_KYSH_ROLE] = "outline"
    nt = _kysh_mat_tree(mat)
    nt.nodes.clear()
    tr = _kysh_new_node(nt, 'ShaderNodeBsdfTransparent', (-150, 0))
    out = _kysh_new_node(nt, 'ShaderNodeOutputMaterial', (100, 0))
    nt.links.new(tr.outputs[0], out.inputs["Surface"])
    _kysh_ol_finish(mat)
    return mat


def _kysh_sock(sockets, ident):
    return next((s for s in sockets if s.identifier == ident), None)


def _kysh_ol_build(mat, src):
    img = _kysh_ol_image(src)
    nt = _kysh_mat_tree(mat)
    nt.nodes.clear()
    tex = _kysh_new_node(nt, 'ShaderNodeTexImage', (-950, 0))
    tex.name = tex.label = "Outline_Diffuse"
    tex.image = img
    hsv = _kysh_new_node(nt, 'ShaderNodeHueSaturation', (-650, 0))
    hsv.inputs[0].default_value = 0.5
    hsv.inputs[1].default_value = 3.0 if _kysh_material_is_face(src) else 1.2
    hsv.inputs[2].default_value = 0.4
    hsv.inputs[3].default_value = 1.0
    hsv.inputs[4].default_value = (0.1, 0.1, 0.1, 1.0)
    if img is not None:
        nt.links.new(tex.outputs["Color"], hsv.inputs[4])
    col = _kysh_new_node(nt, 'ShaderNodeRGB', (-650, -250))
    col.name = col.label = "Outline Color"
    col.outputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
    flat = _kysh_new_node(nt, 'ShaderNodeValue', (-650, -450))
    flat.name = flat.label = "Flat Color"
    flat.outputs[0].default_value = 0.0
    mix = _kysh_new_node(nt, 'ShaderNodeMix', (-400, 0))
    mix.data_type = 'RGBA'
    mix.blend_type = 'MIX'
    nt.links.new(flat.outputs[0], _kysh_sock(mix.inputs, "Factor_Float"))
    nt.links.new(hsv.outputs[0], _kysh_sock(mix.inputs, "A_Color"))
    nt.links.new(col.outputs[0], _kysh_sock(mix.inputs, "B_Color"))
    emit = _kysh_new_node(nt, 'ShaderNodeEmission', (-200, 0))
    nt.links.new(_kysh_sock(mix.outputs, "Result_Color"), emit.inputs["Color"])
    lp = _kysh_new_node(nt, 'ShaderNodeLightPath', (-200, 350))
    tr = _kysh_new_node(nt, 'ShaderNodeBsdfTransparent', (-200, -150))
    mx = _kysh_new_node(nt, 'ShaderNodeMixShader', (50, 0))
    nt.links.new(lp.outputs["Is Shadow Ray"], mx.inputs[0])
    nt.links.new(emit.outputs[0], mx.inputs[1])
    nt.links.new(tr.outputs[0], mx.inputs[2])
    out = _kysh_new_node(nt, 'ShaderNodeOutputMaterial', (250, 0))
    nt.links.new(mx.outputs[0], out.inputs["Surface"])
    _kysh_ol_finish(mat)


def _kysh_ol_material(src):
    name = src.name + _KYSH_OL_SUFFIX
    mat = bpy.data.materials.get(name)
    if mat is not None and mat.get(_KYSH_ROLE) == "outline":
        if mat.node_tree is None or mat.node_tree.nodes.get("Outline Color") is None:
            _kysh_ol_build(mat, src)
        return mat
    mat = bpy.data.materials.new(name)
    mat[_KYSH_ROLE] = "outline"
    _kysh_ol_build(mat, src)
    return mat


def _kysh_ol_skip(mat):
    if mat is None:
        return True
    role = mat.get(_KYSH_ROLE)
    if role or mat.get(_KYSH_EYE_TAG):
        return True
    return (_kysh_strip_dup(mat.name) in (_KYSH_EYE_SHADOW, _KYSH_EYE_HL, _KYSH_EYE_TRANSPARENT)
            or mat.name.startswith(_KYSH_EYE_HL_PREFIX))


def _kysh_ol_strip_slots(obj):
    mats = obj.data.materials
    for i in reversed(range(len(mats))):
        m = mats[i]
        if m is not None and m.get(_KYSH_ROLE) == "outline":
            mats.pop(index=i)


def _kysh_set_attr(me, name, dtype, domain, values):
    a = me.attributes.get(name)
    if a is not None and (a.data_type != dtype or a.domain != domain):
        me.attributes.remove(a)
        a = None
    if a is None:
        a = me.attributes.new(name, dtype, domain)
    a.data.foreach_set("value", values)


def _kysh_ol_prepare(obj):
    _kysh_ol_strip_slots(obj)
    me = obj.data
    mats = me.materials
    n = len(mats)
    lut = []
    for i in range(n):
        m = mats[i]
        if _kysh_ol_skip(m):
            mats.append(_kysh_ol_hidden_material())
            lut.append(-1)
        else:
            mats.append(_kysh_ol_material(m))
            lut.append(n + i)
    if not lut:
        lut = [-1]
    nv = len(me.vertices)
    co = np.empty(nv * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    key = np.round(co.reshape(-1, 3) * 100000.0).astype(np.int64)
    _u, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(-1).astype(np.int32)
    width = np.ones(nv, dtype=np.float32)
    cols = me.color_attributes
    ca = cols.active_color if cols.active_color is not None else (cols[0] if len(cols) else None)
    if ca is not None and len(ca.data):
        raw = np.empty(len(ca.data) * 4, dtype=np.float32)
        ca.data.foreach_get("color_srgb" if ca.data_type == 'BYTE_COLOR' else "color", raw)
        red = np.clip(raw[0::4] * 2.0, 0.0, 2.0)
        if ca.domain == 'CORNER':
            vi = np.empty(len(me.loops), dtype=np.int32)
            me.loops.foreach_get("vertex_index", vi)
            tot = np.bincount(vi, weights=red, minlength=nv)
            cnt = np.bincount(vi, minlength=nv)
            width = (tot / np.maximum(cnt, 1)).astype(np.float32)
        else:
            width = red.astype(np.float32)
        gmax = np.zeros(int(inv.max()) + 1 if nv else 1, dtype=np.float32)
        np.maximum.at(gmax, inv, width)
        width = gmax[inv]
    mi = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", mi)
    lut = np.array(lut, dtype=np.int32)
    olm = lut[np.clip(mi, 0, len(lut) - 1)]
    _kysh_set_attr(me, _KYSH_OL_WELD, 'INT', 'POINT', inv)
    _kysh_set_attr(me, _KYSH_OL_WIDTH, 'FLOAT', 'POINT', width)
    _kysh_set_attr(me, _KYSH_OL_MAT, 'INT', 'FACE', olm)
    me.update()
    return n


def _kysh_ol_new_group(name):
    g = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    iface = g.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    th = iface.new_socket("Thickness", in_out='INPUT', socket_type='NodeSocketFloat')
    th.default_value = _KYSH_OL_THICKNESS
    th.min_value = 0.0
    iface.new_socket("Screen Space", in_out='INPUT', socket_type='NodeSocketBool')
    iface.new_socket("Camera", in_out='INPUT', socket_type='NodeSocketObject')
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    gin = _kysh_new_node(g, 'NodeGroupInput', (-1400, 0))
    gout = _kysh_new_node(g, 'NodeGroupOutput', (900, 0))
    return g, gin, gout


def _kysh_ol_named(g, name, dtype, loc):
    n = _kysh_new_node(g, 'GeometryNodeInputNamedAttribute', loc)
    n.data_type = dtype
    n.inputs["Name"].default_value = name
    return n


def _kysh_ol_tail(g, gin, gout, geo_socket, dir_socket):
    width = _kysh_ol_named(g, _KYSH_OL_WIDTH, 'FLOAT', (-900, -300))
    m1 = _kysh_new_node(g, 'ShaderNodeMath', (-700, -200))
    m1.operation = 'MULTIPLY'
    g.links.new(gin.outputs["Thickness"], m1.inputs[0])
    m1.inputs[1].default_value = 0.01
    m2 = _kysh_new_node(g, 'ShaderNodeMath', (-500, -200))
    m2.operation = 'MULTIPLY'
    g.links.new(m1.outputs[0], m2.inputs[0])
    g.links.new(width.outputs["Attribute"], m2.inputs[1])
    cam = _kysh_new_node(g, 'GeometryNodeObjectInfo', (-900, -550))
    cam.transform_space = 'RELATIVE'
    g.links.new(gin.outputs["Camera"], cam.inputs["Object"])
    pos = _kysh_new_node(g, 'GeometryNodeInputPosition', (-900, -750))
    dist = _kysh_new_node(g, 'ShaderNodeVectorMath', (-700, -600))
    dist.operation = 'DISTANCE'
    g.links.new(pos.outputs[0], dist.inputs[0])
    g.links.new(cam.outputs["Location"], dist.inputs[1])
    sw = _kysh_new_node(g, 'GeometryNodeSwitch', (-500, -450))
    sw.input_type = 'FLOAT'
    g.links.new(gin.outputs["Screen Space"], sw.inputs["Switch"])
    sw.inputs["False"].default_value = 1.0
    g.links.new(dist.outputs["Value"], sw.inputs["True"])
    m3 = _kysh_new_node(g, 'ShaderNodeMath', (-300, -250))
    m3.operation = 'MULTIPLY'
    g.links.new(m2.outputs[0], m3.inputs[0])
    g.links.new(sw.outputs[0], m3.inputs[1])
    scl = _kysh_new_node(g, 'ShaderNodeVectorMath', (-100, -100))
    scl.operation = 'SCALE'
    g.links.new(dir_socket, scl.inputs[0])
    g.links.new(m3.outputs[0], scl.inputs["Scale"])
    setp = _kysh_new_node(g, 'GeometryNodeSetPosition', (100, 0))
    g.links.new(geo_socket, setp.inputs["Geometry"])
    g.links.new(scl.outputs[0], setp.inputs["Offset"])
    olm = _kysh_ol_named(g, _KYSH_OL_MAT, 'INT', (100, -300))
    lt = _kysh_new_node(g, 'ShaderNodeMath', (300, -250))
    lt.operation = 'LESS_THAN'
    g.links.new(olm.outputs["Attribute"], lt.inputs[0])
    lt.inputs[1].default_value = 0.0
    dele = _kysh_new_node(g, 'GeometryNodeDeleteGeometry', (300, 0))
    dele.domain = 'FACE'
    g.links.new(setp.outputs[0], dele.inputs["Geometry"])
    g.links.new(lt.outputs[0], dele.inputs["Selection"])
    smi = _kysh_new_node(g, 'GeometryNodeSetMaterialIndex', (500, 0))
    g.links.new(dele.outputs[0], smi.inputs["Geometry"])
    g.links.new(olm.outputs["Attribute"], smi.inputs["Material Index"])
    flip = _kysh_new_node(g, 'GeometryNodeFlipFaces', (650, 0))
    g.links.new(smi.outputs[0], flip.inputs[0])
    inst = _kysh_new_node(g, 'GeometryNodeGeometryToInstance', (800, 100))
    g.links.new(gin.outputs["Geometry"], inst.inputs[0])
    g.links.new(flip.outputs[0], inst.inputs[0])
    g.links.new(inst.outputs[0], gout.inputs["Geometry"])


def _kysh_ol_ensure_inputs(g):
    names = {it.name for it in g.interface.items_tree if it.item_type == 'SOCKET' and it.in_out == 'INPUT'}
    if "Outline Color" not in names:
        c = g.interface.new_socket("Outline Color", in_out='INPUT', socket_type='NodeSocketColor')
        c.default_value = (0.0, 0.0, 0.0, 1.0)
    if "Flat Color" not in names:
        f = g.interface.new_socket("Flat Color", in_out='INPUT', socket_type='NodeSocketFloat')
        try:
            f.subtype = 'FACTOR'
        except (AttributeError, TypeError):
            pass
        f.default_value = 0.0
        f.min_value = 0.0
        f.max_value = 1.0
    return g


def _kysh_ensure_ol_gn():
    g = bpy.data.node_groups.get(_KYSH_OL_GN)
    if g is not None and g.bl_idname == 'GeometryNodeTree':
        return _kysh_ol_ensure_inputs(g)
    g, gin, gout = _kysh_ol_new_group(_KYSH_OL_GN)
    merge = _kysh_new_node(g, 'GeometryNodeMergeByDistance', (-1100, 200))
    g.links.new(gin.outputs["Geometry"], merge.inputs["Geometry"])
    merge.inputs["Distance"].default_value = 0.0001
    nrm = _kysh_new_node(g, 'GeometryNodeInputNormal', (-900, 0))
    _kysh_ol_tail(g, gin, gout, merge.outputs["Geometry"], nrm.outputs["Normal"])
    return _kysh_ol_ensure_inputs(g)


def _kysh_ensure_ol_fast_gn():
    g = bpy.data.node_groups.get(_KYSH_OL_FAST_GN)
    if g is not None and g.bl_idname == 'GeometryNodeTree':
        return _kysh_ol_ensure_inputs(g)
    g, gin, gout = _kysh_ol_new_group(_KYSH_OL_FAST_GN)
    nrm = _kysh_new_node(g, 'GeometryNodeInputNormal', (-1100, 0))
    weld = _kysh_ol_named(g, _KYSH_OL_WELD, 'INT', (-1100, -150))
    acc = _kysh_new_node(g, 'GeometryNodeAccumulateField', (-900, 0))
    acc.data_type = 'FLOAT_VECTOR'
    acc.domain = 'POINT'
    g.links.new(nrm.outputs["Normal"], acc.inputs[0])
    g.links.new(weld.outputs["Attribute"], acc.inputs[1])
    norm = _kysh_new_node(g, 'ShaderNodeVectorMath', (-700, 0))
    norm.operation = 'NORMALIZE'
    g.links.new(acc.outputs["Total"], norm.inputs[0])
    _kysh_ol_tail(g, gin, gout, gin.outputs["Geometry"], norm.outputs["Vector"])
    return _kysh_ol_ensure_inputs(g)


def _kysh_ol_is_mod(m):
    if m.type == 'NODES':
        return m.name == _KYSH_OL_MOD or (m.node_group is not None and m.node_group.name.startswith(_KYSH_OL_GN))
    return m.type == 'SOLIDIFY' and m.name == _KYSH_OL_FACE_MOD


def _kysh_ol_mod(obj):
    return next((m for m in obj.modifiers if _kysh_ol_is_mod(m)), None)


def _kysh_ol_clear_drivers(owner, prefixes):
    ad = getattr(owner, "animation_data", None)
    if ad is None:
        return
    for fc in list(ad.drivers):
        if fc.data_path.startswith(prefixes):
            ad.drivers.remove(fc)


def _kysh_ol_vgroup(obj):
    vg = obj.vertex_groups.get(_KYSH_OL_VGROUP)
    if vg is not None:
        obj.vertex_groups.remove(vg)
    vg = obj.vertex_groups.new(name=_KYSH_OL_VGROUP)
    me = obj.data
    a = me.attributes.get(_KYSH_OL_WIDTH)
    if a is None or a.domain != 'POINT':
        return vg
    w = np.empty(len(me.vertices), dtype=np.float32)
    a.data.foreach_get("value", w)
    w = np.clip(w, 0.0, 1.0)
    for value in np.unique(w):
        if value <= 0.0:
            continue
        vg.add(np.nonzero(w == value)[0].tolist(), float(value), 'REPLACE')
    return vg


def _kysh_ol_remove(obj):
    _kysh_ol_clear_drivers(obj, ('modifiers["%s"]' % _KYSH_OL_MOD, 'modifiers["%s"]' % _KYSH_OL_FACE_MOD))
    for m in list(obj.modifiers):
        if _kysh_ol_is_mod(m):
            obj.modifiers.remove(m)
    if _KYSH_OL_MASTER in obj:
        del obj[_KYSH_OL_MASTER]
    vg = obj.vertex_groups.get(_KYSH_OL_VGROUP)
    if vg is not None:
        obj.vertex_groups.remove(vg)
    _kysh_ol_strip_slots(obj)
    me = obj.data
    for nm in (_KYSH_OL_WELD, _KYSH_OL_WIDTH, _KYSH_OL_MAT):
        a = me.attributes.get(nm)
        if a is not None:
            me.attributes.remove(a)


def _kysh_ol_to_end(obj):
    for m in [m for m in obj.modifiers if _kysh_ol_is_mod(m)]:
        try:
            obj.modifiers.move(list(obj.modifiers).index(m), len(obj.modifiers) - 1)
        except (AttributeError, RuntimeError, ValueError):
            pass


def _kysh_ol_master(scn):
    for obj in scn.objects:
        if obj.get(_KYSH_OL_MASTER):
            m = _kysh_ol_mod(obj)
            if m is not None and m.type == 'NODES' and m.node_group is not None:
                return obj, m
    return None, None


def _kysh_ol_input(mod, name):
    ident = _kysh_iface_id(mod.node_group, name, 'INPUT') if mod.node_group is not None else None
    if ident is None:
        return None, None, None
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            return sock, "value", sock.path_from_id("value")
    return mod, '["%s"]' % ident, '%s["%s"]' % (mod.path_from_id(), ident)


def _kysh_ol_read(mod):
    vals = {"Thickness": _KYSH_OL_THICKNESS, "Outline Color": (0.0, 0.0, 0.0, 1.0),
            "Flat Color": 0.0, "Screen Space": False}
    if mod is None:
        return vals
    for name in list(vals):
        data, prop, _p = _kysh_ol_input(mod, name)
        if data is None:
            continue
        try:
            v = data.value if prop == "value" else data[prop[2:-2]]
        except (KeyError, AttributeError):
            continue
        vals[name] = tuple(v) if hasattr(v, "__len__") else v
    return vals


def _kysh_drive(owner, path, index, target, src_path, expr="v"):
    try:
        owner.driver_remove(path, index)
    except (TypeError, RuntimeError):
        pass
    fc = owner.driver_add(path, index)
    drv = fc.driver
    drv.type = 'SCRIPTED'
    for v in list(drv.variables):
        drv.variables.remove(v)
    var = drv.variables.new()
    var.name = "v"
    var.type = 'SINGLE_PROP'
    var.targets[0].id_type = 'OBJECT'
    var.targets[0].id = target
    var.targets[0].data_path = src_path if index < 0 else "%s[%d]" % (src_path, index)
    drv.expression = expr
    return fc


def _kysh_ol_link(master, mmod, obj, mod):
    for nm in ("show_viewport", "show_render"):
        _kysh_drive(obj, "%s.%s" % (mod.path_from_id(), nm), -1, master, "%s.%s" % (mmod.path_from_id(), nm))
    _d, _p, thick = _kysh_ol_input(mmod, "Thickness")
    if mod.type == 'SOLIDIFY':
        if thick:
            _kysh_drive(obj, mod.path_from_id("thickness"), -1, master, thick,
                        "v*%.6f" % (_KYSH_OL_FACE_THICKNESS / _KYSH_OL_THICKNESS))
        return
    for name, size in (("Thickness", 0), ("Screen Space", 0), ("Flat Color", 0), ("Outline Color", 4)):
        _a, _b, src = _kysh_ol_input(mmod, name)
        _c, _e, dst = _kysh_ol_input(mod, name)
        if not src or not dst:
            continue
        if size:
            for i in range(size):
                _kysh_drive(obj, dst, i, master, src)
        else:
            _kysh_drive(obj, dst, -1, master, src)


def _kysh_ol_link_material(mat, master, mmod):
    nt = mat.node_tree
    if nt is None or nt.nodes.get("Outline Color") is None or nt.nodes.get("Flat Color") is None:
        return
    _a, _b, col = _kysh_ol_input(mmod, "Outline Color")
    _c, _d, flat = _kysh_ol_input(mmod, "Flat Color")
    if col:
        for i in range(4):
            _kysh_drive(nt, 'nodes["Outline Color"].outputs[0].default_value', i, master, col)
    if flat:
        _kysh_drive(nt, 'nodes["Flat Color"].outputs[0].default_value', -1, master, flat)


def _kysh_ol_targets(context):
    shapes = set()
    for o in context.scene.objects:
        if o.type == 'ARMATURE' and o.pose is not None:
            for pb in o.pose.bones:
                if pb.custom_shape is not None:
                    shapes.add(pb.custom_shape)
    out = []
    for obj in _kysh_targets(context):
        if obj in shapes or obj.name.startswith(("WGT", "ColorWheel")) or len(obj.data.polygons) == 0:
            continue
        if not any(s.material is not None for s in obj.material_slots):
            continue
        out.append(obj)
    return out


def _kysh_ol_pick_master(objs):
    pool = [o for o in objs if not any(_kysh_material_is_face(s.material) for s in o.material_slots)] or list(objs)
    named = [o for o in pool if "body" in o.name.lower()]
    pool = named or pool
    return max(pool, key=lambda o: len(o.data.vertices)) if pool else None


def _kysh_add_outlines(context, fast):
    scn = context.scene
    _old, old_mod = _kysh_ol_master(scn)
    settings = _kysh_ol_read(old_mod)
    show = (old_mod.show_viewport, old_mod.show_render) if old_mod is not None else (True, True)
    group = _kysh_ensure_ol_fast_gn() if fast else _kysh_ensure_ol_gn()
    targets = _kysh_ol_targets(context)
    master = _kysh_ol_pick_master(targets)
    if master is None:
        return 0
    done = []
    for obj in targets:
        _kysh_ol_remove(obj)
        for m in obj.modifiers:
            if m.name.startswith("Outlines") and (m.type == 'SOLIDIFY' or (
                    m.type == 'NODES' and m.node_group is not None and m.node_group.name.startswith("ZZZ Outlines"))):
                m.show_viewport = False
                m.show_render = False
        n = _kysh_ol_prepare(obj)
        is_face = any(_kysh_material_is_face(s.material) for s in obj.material_slots)
        if is_face and not fast and obj != master:
            mod = obj.modifiers.new(_KYSH_OL_FACE_MOD, 'SOLIDIFY')
            mod.offset = 1.0
            mod.use_flip_normals = True
            mod.use_even_offset = False
            mod.use_quality_normals = False
            mod.use_rim = False
            mod.material_offset = n
            mod.thickness = _KYSH_OL_FACE_THICKNESS
            _kysh_ol_vgroup(obj)
            mod.vertex_group = _KYSH_OL_VGROUP
            mod.thickness_vertex_group = 0.0
        else:
            mod = obj.modifiers.new(_KYSH_OL_MOD, 'NODES')
            mod.node_group = group
            _kysh_mod_set_input(mod, _kysh_iface_id(group, "Camera", 'INPUT'), scn.camera)
        _kysh_ol_to_end(obj)
        done.append((obj, mod))
    mmod = _kysh_ol_mod(master)
    master[_KYSH_OL_MASTER] = True
    for name, value in settings.items():
        _kysh_mod_set_input(mmod, _kysh_iface_id(group, name, 'INPUT'), value)
    mmod.show_viewport, mmod.show_render = show
    for obj, mod in done:
        if obj != master:
            _kysh_ol_link(master, mmod, obj, mod)
    for mat in bpy.data.materials:
        if mat.get(_KYSH_ROLE) == "outline":
            _kysh_ol_link_material(mat, master, mmod)
    for obj, _m in done:
        obj.update_tag()
    return len(done)


def _kysh_kythera_suffix(mat, prefix):
    rest = _kysh_strip_dup(mat.name)[len(prefix):]
    i = 0
    while i < len(rest) and (rest[i].isdigit() or rest[i] == "."):
        i += 1
    return rest[i:]


def _kysh_ver_of(name, prefix):
    rest = _kysh_strip_dup(name)[len(prefix):]
    i = 0
    while i < len(rest) and (rest[i].isdigit() or rest[i] == "."):
        i += 1
    return rest[:i]


def _kysh_upgrade_existing(mat, body_src, face_src, obj):
    if mat is None:
        return None
    role = mat.get(_KYSH_ROLE)
    if role == "eye_shadow":
        img = _kysh_image_from_node(mat, "Face_D") or _kysh_object_face_image(obj)
        return _kysh_eye_shadow_material(img)
    if role == "eye_highlight":
        src = _kysh_eye_hl_source()
        if src is None:
            return None
        node = _kysh_hl_tex(mat)
        img = node.image if node is not None else None
        return _kysh_eye_hl_prepare(src.copy(), img)
    if role:
        return None
    name = mat.name
    if name.startswith(_KYSH_BODY_PREFIX):
        if body_src is None or _kysh_ver_of(name, _KYSH_BODY_PREFIX) == _kysh_ver_of(body_src.name, _KYSH_BODY_PREFIX):
            return None
        images = {sfx: (_kysh_image_from_node(mat, node) or _kysh_find_map_image(mat, sfx))
                  for sfx, node, _s in _KYSH_BODY_MAPS}
        return _kysh_build_body(body_src, images, body_src.name + _kysh_kythera_suffix(mat, _KYSH_BODY_PREFIX))
    if name.startswith(_KYSH_FACE_PREFIX):
        if face_src is None:
            return None
        lightmap = (_kysh_find_lightmap_image(mat) or _kysh_object_lightmap(obj)
                    or _kysh_load_image(_kysh_find_lightmap_file(_kysh_search_dirs(_kysh_material_dir(mat)))))
        if _kysh_ver_of(name, _KYSH_FACE_PREFIX) == _kysh_ver_of(face_src.name, _KYSH_FACE_PREFIX):
            #same version so no rebuild, but still heal mats that got stuck w the blend's lightmap
            _kysh_apply_lightmap(mat, lightmap)
            return None
        face_img = _kysh_image_from_node(mat, "Face_D")
        new = _kysh_build_face(face_src, face_img, face_src.name + _kysh_kythera_suffix(mat, _KYSH_FACE_PREFIX), lightmap)
        if mat.get(_KYSH_EYE_TAG):
            new[_KYSH_EYE_TAG] = True
        return new
    return None


def _kysh_convert_object(obj, body_src, face_src, cache, raw_folder=None):
    count = 0
    has_face = False
    hide = 0
    delete = 0
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None:
            continue
        if mat in cache:
            new = cache[mat]
            if new == _K_DELETE:
                delete += 1
            elif new == _K_HIDE:
                hide += 1
            elif new is not None:
                slot.material = new
                count += 1
                if _kysh_material_is_face(new):
                    has_face = True
            elif _kysh_material_is_face(mat):
                has_face = True
            continue
        new = _kysh_upgrade_existing(mat, body_src, face_src, obj)
        if new is not None:
            cache[mat] = new
            slot.material = new
            count += 1
            if _kysh_material_is_face(new):
                has_face = True
            continue
        if _kysh_material_is_face(mat):
            cache[mat] = None
            has_face = True
            continue
        base = _kysh_strip_dup(mat.name)
        new = None
        if base == "ZZZ EyeHighlights" and (_kysh_eye_hl_source() is not None or face_src is not None):
            img = _kysh_ol_image(mat) or _kysh_object_face_image(obj)
            new = _kysh_eye_hl_material(img)
            if new is None:
                new = _kysh_build_face(face_src, img, face_src.name + _KYSH_BODY_MATERIALS[base])
                new[_KYSH_EYE_TAG] = True
        elif base in _KYSH_BODY_MATERIALS and body_src is not None:
            images = {sfx: _kysh_find_map_image(mat, sfx) for sfx, _n, _s in _KYSH_BODY_MAPS}
            _kysh_fill_siblings(images, mat, _kysh_material_dir(mat) or raw_folder)
            new = _kysh_build_body(body_src, images, body_src.name + _KYSH_BODY_MATERIALS[base])
        elif base == _KYSH_FACE_MATERIAL and face_src is not None:
            lightmap = _kysh_find_lightmap_image(mat) or _kysh_object_lightmap(obj)
            if lightmap is None:
                lightmap = _kysh_load_image(_kysh_find_lightmap_file(_kysh_search_dirs(_kysh_material_dir(mat))))
            new = _kysh_build_face(face_src, _kysh_image_from_node(mat, "Face_D") or _kysh_find_map_image(mat, "_D"),
                                   lightmap_img=lightmap)
        elif base == _KYSH_EYE_TRANSPARENT:
            new = _kysh_eye_shadow_material(_kysh_object_face_image(obj))
        elif _kysh_is_raw(mat):
            folder = _kysh_material_dir(mat) or raw_folder
            kind, images, lightmap = _kysh_raw_images(mat, folder)
            label = " (%s)" % _kysh_pretty(mat.name)
            low = base.lower().replace("_", "")
            #some rips ship eye shadow n highlights as their own mats w the eye shader, so the name decides not the shader
            if kind == _K_EYE and "eyeshadow" in low:
                new = _kysh_eye_shadow_material(images.get("_D"))
            elif kind == _K_EYE and ("eyehi" in low or "eyehighlight" in low):
                new = _kysh_eye_hl_material(images.get("_D"))
            if new is not None:
                pass
            elif kind == _K_FACE and face_src is not None:
                new = _kysh_build_face(face_src, images.get("_D"), face_src.name + label, lightmap)
            elif kind == _K_EYE and face_src is not None:
                new = _kysh_build_face(face_src, images.get("_D"), face_src.name + label, lightmap)
                new[_KYSH_EYE_TAG] = True
            elif kind == _K_BODY and body_src is not None:
                new = _kysh_build_body(body_src, images, body_src.name + label)
            elif kind == _K_HIDE:
                hide += 1
                new = _K_HIDE
            elif kind == _K_DELETE:
                delete += 1
                new = _K_DELETE
        cache[mat] = new
        if new is not None and not isinstance(new, str):
            slot.material = new
            count += 1
            if _kysh_material_is_face(new):
                has_face = True
    used = len([s for s in obj.material_slots if s.material is not None])
    doomed = "hairshadow" in obj.name.lower() or (delete and delete + hide == used)
    if not doomed and hide and hide == used:
        obj.hide_set(True)
        obj.hide_render = True
    return count, has_face, doomed


def _kysh_delete_objects(objs):
    removed = 0
    for obj in objs:
        try:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
        except ReferenceError:
            continue
        removed += 1
        try:
            if data is not None and data.users == 0 and isinstance(data, bpy.types.Mesh):
                bpy.data.meshes.remove(data)
        except ReferenceError:
            pass
    return removed


def _kysh_convert_targets(context, objs, body_src, face_src, raw_folder=None):
    total = 0
    cache = {}
    face_objs = []
    doomed = []
    for obj in objs:
        n, has_face, kill = _kysh_convert_object(obj, body_src, face_src, cache, raw_folder)
        total += n
        if kill:
            doomed.append(obj)
        elif has_face:
            face_objs.append(obj)
    _kysh_delete_objects(doomed)
    for obj in face_objs:
        _kysh_split_eyes(obj)
    if face_objs or total:
        sun = _kysh_ensure_sun(context)
        for obj in face_objs:
            _kysh_setup_face_object(context, obj, sun)
    return total, len(face_objs)


#taking out the trash, unlike me irl
def _kysh_cleanup(appended):
    for mt in appended:
        try:
            if mt.users == 0:
                bpy.data.materials.remove(mt)
        except ReferenceError:
            continue
    for mt in list(bpy.data.materials):
        if mt.users == 0 and mt.get(_KYSH_ROLE) in ("eye_shadow", "eye_highlight"):
            bpy.data.materials.remove(mt)
    for prefix in (_KYSH_EYE_SHADOW_PREFIX, _KYSH_EYE_HL_PREFIX):
        for mt in list(bpy.data.materials):
            if mt.name.startswith(prefix) and _KYSH_DUP.search(mt.name) and mt.get(_KYSH_ROLE):
                base = _kysh_strip_dup(mt.name)
                if bpy.data.materials.get(base) is None:
                    mt.name = base


def _kysh_apply_from_file(context, filepath, objs=None, raw_folder=None):
    if not filepath or not os.path.isfile(filepath):
        return None, None, "Kythera shader .blend not found"
    _KYSH_LM_CACHE.clear()
    appended, body_src, face_src = _kysh_load_sources(filepath)
    if body_src is None and face_src is None:
        _kysh_cleanup(appended)
        return None, None, "No Kythera shader materials found in file"
    if objs is None:
        objs = _kysh_targets(context)
    total, faces = _kysh_convert_targets(context, objs, body_src, face_src, raw_folder)
    _kysh_fix_all_colorspaces()
    _kysh_scene_setup(context)
    _KYSH_LAST["lp"], _KYSH_LAST["lp_err"] = 0, ""
    alive = []
    for o in objs:
        try:
            if o.name in bpy.data.objects:
                alive.append(o)
        except ReferenceError:
            continue
    try:
        _KYSH_LAST["lp"] = _kysh_lp_setup(context, alive, create=_kysh_lp_auto())
    except (RuntimeError, KeyError, AttributeError, TypeError) as e:
        #the shaders already landed fine, a cursed rig shudnt take the whole import down w it
        _KYSH_LAST["lp_err"] = str(e)
    _kysh_cleanup(appended)
    _kysh_set_cached(context, filepath)
    return total, faces, None


#shader blend cache lives in the addon prefs now so it survives new files n restarts
#the old scene prop is only read as a fallback for scenes made w older versions
def _kysh_get_cached(context):
    prefs = _kysh_prefs()
    path = prefs.shader_path if prefs is not None else ""
    if not path:
        path = getattr(context.scene, "kythera_shader_last_file", "")
    path = bpy.path.abspath(path) if path else ""
    return path if path and os.path.isfile(path) else ""

def _kysh_cache_enabled():
    prefs = _kysh_prefs()
    return prefs.use_shader_cache if prefs is not None else True


def _kysh_set_cached(context, path):
    if not _kysh_cache_enabled():
        return
    context.scene.kythera_shader_last_file = path
    prefs = _kysh_prefs()
    if prefs is None or prefs.shader_path == path:
        return
    prefs.shader_path = path
    #save prefs right away, blender only autosaves them on quit n crashes dont count lol
    try:
        context.preferences.is_dirty = True
        if not context.preferences.use_preferences_save:
            bpy.ops.wm.save_userpref()
    except (RuntimeError, AttributeError):
        pass


def _kysh_clear_cached(context):
    context.scene.kythera_shader_last_file = ""
    prefs = _kysh_prefs()
    if prefs is not None:
        prefs.shader_path = ""
        try:
            context.preferences.is_dirty = True
            if not context.preferences.use_preferences_save:
                bpy.ops.wm.save_userpref()
        except (RuntimeError, AttributeError):
            pass


#light panel, same rig as in the Aria n Sunna idol files
#bones live in the char's own armature so u can grab em while posing, no rig swapping

_KYSH_LP_GROUP = "Light Panel Controls"
_KYSH_LP_NODE = "Light Panel"
_KYSH_LP_PANEL = "LP_Panel"
_KYSH_LP_BCOLL = "Light Panel"
_KYSH_LP_BCOLL_EXTRA = "Light Panel Extras"
_KYSH_LP_WGT_COLL = "Light Panel Widgets"
_KYSH_LP_WHEEL_MAT = "LP_ColorWheel"
_KYSH_LP_WHEEL_MESH = "LP_ColorWheel"
_KYSH_LP_ATTR = "LP_Color"
_KYSH_LP_RADIUS = 0.042
_KYSH_LP_SLIDE = 0.15
_KYSH_LP_SWITCH = 0.04
_KYSH_LP_REF_H = 1.186
_KYSH_LP_UNIT_PROP = "kysh_lp_unit"
#offset from the head bone to LP_Panel, lifted from Aria's rig
_KYSH_LP_OFFSET = (-0.7217, -0.0139, -0.185)
_KYSH_LP_WHEEL_Y = 0.215
_KYSH_LP_WHEELS = (
    ("Ambient", "AMBIENT", "Ambient Tint", -0.22),
    ("Lit", "LIT", "Lit Tint", -0.11),
    ("Shadow", "SHADOW", "Shadow Tint", 0.0),
    ("FakeSSS", "SSS", "Fake SSS Color", 0.11),
    ("RimLight", "RIM", "Rim Light Color", 0.22),
)
_KYSH_LP_SLIDERS = (
    ("SSSIntensity", "SSS INT", "Fake SSS Intensity", -0.17, 0.094),
    ("ShadowIntensity", "SHADOW", "Shadow Intensity", -0.17, 0.056),
    ("RimBrightness", "RIM BRT", "Rim Light Brightness", 0.10, 0.094),
    ("RimCoverage", "RIM COV", "Rim Light Coverage", 0.10, 0.056),
)
_KYSH_LP_TOGGLE = ("RimToggle", "Enable Rim Light", 0.06, 0.016)


def _kysh_lp_bone_names():
    names = [_KYSH_LP_PANEL]
    for key, _l, _s, _x in _KYSH_LP_WHEELS:
        names += ["LP_Anchor_" + key, "LP_" + key]
    names += ["LP_" + s[0] for s in _KYSH_LP_SLIDERS]
    names.append("LP_" + _KYSH_LP_TOGGLE[0])
    return names


def _kysh_lp_has(arm):
    return arm is not None and arm.type == 'ARMATURE' and _KYSH_LP_PANEL in arm.data.bones


def _kysh_lp_head_bone(arm):
    if "DEF-spine.006" in arm.data.bones:
        return "DEF-spine.006"
    return _kysh_find_head_bone(arm)


def _kysh_arm_scale(arm):
    s = arm.matrix_world.to_scale()
    s = (abs(s.x) + abs(s.y) + abs(s.z)) / 3.0
    return s if s > 1e-6 else 1.0


#some fbx come in at 0.01 scale w a 2cm tall billy, so the panel sizes off the rig's height instead of trusting meters
#weapon bones hang below the floor on half these rigs so we measure head to feet, not the whole bbox
def _kysh_lp_calc_unit(arm):
    mw = arm.matrix_world
    bones = arm.data.bones
    head = bones.get(_kysh_lp_head_bone(arm) or "")
    if head is None:
        return 1.0 / _kysh_arm_scale(arm)
    #toes first cuz seed's mech got its own "foot" bones way under the floor
    feet = ([b for b in bones if "toe" in b.name.lower()]
            or [b for b in bones if "foot" in b.name.lower()] or list(bones))
    zs = [(mw @ b.head_local).z for b in feet if not b.name.startswith("LP_")]
    h = (mw @ head.head_local).z - min(zs) if zs else 0.0
    size = h / _KYSH_LP_REF_H if h > 1e-6 else 1.0
    return size / _kysh_arm_scale(arm)


#armature units per panel unit, frozen on LP_Panel so rescaling the rig later dont desync the drivers
def _kysh_lp_unit(arm):
    pb = arm.pose.bones.get(_KYSH_LP_PANEL) if arm.pose is not None else None
    if pb is not None:
        return float(pb.get(_KYSH_LP_UNIT_PROP, 1.0))
    return _kysh_lp_calc_unit(arm)


def _kysh_lp_world(arm):
    return _kysh_lp_unit(arm) * _kysh_arm_scale(arm)


def _kysh_wire_add(V, E, pts, closed=True):
    base = len(V)
    V.extend((x, y, 0.0) for x, y in pts)
    n = len(pts)
    E.extend((base + i, base + (i + 1) % n) for i in range(n if closed else n - 1))


def _kysh_wire_circle(r, n=24, cx=0.0, cy=0.0):
    return [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _kysh_wire_rrect(cx, cy, w, h, r, seg=5):
    pts = []
    corners = ((cx + w / 2 - r, cy + h / 2 - r, 0), (cx - w / 2 + r, cy + h / 2 - r, 90),
               (cx - w / 2 + r, cy - h / 2 + r, 180), (cx + w / 2 - r, cy - h / 2 + r, 270))
    for qx, qy, a0 in corners:
        for i in range(seg + 1):
            a = math.radians(a0 + 90.0 * i / seg)
            pts.append((qx + r * math.cos(a), qy + r * math.sin(a)))
    return pts


#text outlines via blender's built in font, fill NONE so we only get the edges for a wire widget
def _kysh_wire_text(V, E, txt, x, y, size, align='CENTER'):
    cu = bpy.data.curves.new("kysh_lp_txt", 'FONT')
    cu.body = txt
    cu.size = size
    cu.align_x = align
    cu.align_y = 'CENTER'
    cu.fill_mode = 'NONE'
    cu.resolution_u = 2
    cu.space_character = 1.15
    ob = bpy.data.objects.new("kysh_lp_txt", cu)
    try:
        me = bpy.data.meshes.new_from_object(ob)
    except RuntimeError:
        me = None
    if me is not None:
        base = len(V)
        V.extend((v.co.x + x, v.co.y + y, 0.0) for v in me.vertices)
        E.extend((base + e.vertices[0], base + e.vertices[1]) for e in me.edges)
        bpy.data.meshes.remove(me)
    bpy.data.objects.remove(ob)
    bpy.data.curves.remove(cu)


def _kysh_lp_panel_wire():
    V, E = [], []
    _kysh_wire_add(V, E, (
        (-0.07, 0.30), (-0.056, 0.328), (0.056, 0.328), (0.07, 0.30), (0.265, 0.30), (0.285, 0.28),
        (0.285, 0.008), (0.265, -0.012), (-0.265, -0.012), (-0.285, 0.008), (-0.285, 0.28), (-0.265, 0.30)))
    _kysh_wire_text(V, E, "LIGHT", 0.0, 0.314, 0.019)
    for _k, label, _s, x in _KYSH_LP_WHEELS:
        _kysh_wire_add(V, E, _kysh_wire_circle(0.045, 48, x, _KYSH_LP_WHEEL_Y))
        for i in range(12):
            a = math.radians(i * 30)
            r0, r1 = (0.047, 0.056) if i % 3 == 0 else (0.049, 0.054)
            _kysh_wire_add(V, E, ((x + r0 * math.cos(a), _KYSH_LP_WHEEL_Y + r0 * math.sin(a)),
                                  (x + r1 * math.cos(a), _KYSH_LP_WHEEL_Y + r1 * math.sin(a))), closed=False)
        _kysh_wire_text(V, E, label, x, 0.151, 0.014)
    x = -0.265
    while x < 0.265:
        _kysh_wire_add(V, E, ((x, 0.1225), (min(x + 0.008, 0.265), 0.1225)), closed=False)
        x += 0.016
    for _k, label, _s, sx, sy in _KYSH_LP_SLIDERS:
        lx = -0.265 if sx < 0 else 0.015
        _kysh_wire_text(V, E, label, lx, sy, 0.014, align='LEFT')
        _kysh_wire_add(V, E, _kysh_wire_rrect(sx + 0.075, sy, 0.161, 0.0058, 0.0029))
    _key, _sock, tx, ty = _KYSH_LP_TOGGLE
    _kysh_wire_text(V, E, "RIM LIGHT", tx - 0.03, ty, 0.014, align='RIGHT')
    _kysh_wire_add(V, E, _kysh_wire_rrect(tx + 0.02, ty, 0.083, 0.0254, 0.005))
    _kysh_wire_add(V, E, ((tx + 0.02, ty + 0.0127), (tx + 0.02, ty - 0.0127)), closed=False)
    _kysh_wire_text(V, E, "OFF", tx, ty, 0.011)
    _kysh_wire_text(V, E, "ON", tx + 0.04, ty, 0.011)
    return V, E


def _kysh_lp_widget(name, builder):
    ob = bpy.data.objects.get(name)
    if ob is not None and ob.type == 'MESH':
        return ob
    V, E = builder()
    me = bpy.data.meshes.new(name)
    me.from_pydata(V, E, [])
    me.update()
    ob = bpy.data.objects.new(name, me)
    coll = bpy.data.collections.get(_KYSH_LP_WGT_COLL)
    if coll is None:
        coll = bpy.data.collections.new(_KYSH_LP_WGT_COLL)
        coll.hide_viewport = True
        coll.hide_render = True
    coll.objects.link(ob)
    return ob


def _kysh_lp_widgets():
    def single(pts):
        def build():
            V, E = [], []
            _kysh_wire_add(V, E, pts)
            return V, E
        return build
    return {
        "panel": _kysh_lp_widget("LP_WGT_Panel", _kysh_lp_panel_wire),
        "picker": _kysh_lp_widget("LP_WGT_Picker", single(_kysh_wire_circle(0.0055))),
        "knob": _kysh_lp_widget("LP_WGT_Knob", single(_kysh_wire_circle(0.0065))),
        "switch": _kysh_lp_widget("LP_WGT_Switch", single(_kysh_wire_rrect(0.0, 0.0, 0.036, 0.018, 0.009, 6))),
    }


def _kysh_lp_wheel_mesh():
    me = bpy.data.meshes.get(_KYSH_LP_WHEEL_MESH)
    if me is not None and _KYSH_LP_ATTR in me.color_attributes:
        return me
    rings, segs = 28, 48
    V, F, C = [(0.0, 0.0, 0.0)], [], [(1.0, 1.0, 1.0, 1.0)]
    for ri in range(1, rings + 1):
        s = ri / rings
        for si in range(segs):
            a = 2 * math.pi * si / segs
            V.append((s * _KYSH_LP_RADIUS * math.cos(a), s * _KYSH_LP_RADIUS * math.sin(a), 0.0))
            C.append(colorsys.hsv_to_rgb(si / segs, s, 1.0) + (1.0,))
    for si in range(segs):
        F.append((0, 1 + si, 1 + (si + 1) % segs))
    for ri in range(1, rings):
        a0, b0 = 1 + (ri - 1) * segs, 1 + ri * segs
        for si in range(segs):
            sn = (si + 1) % segs
            F.append((a0 + si, b0 + si, b0 + sn, a0 + sn))
    me = bpy.data.meshes.new(_KYSH_LP_WHEEL_MESH)
    me.from_pydata(V, [], F)
    attr = me.color_attributes.new(_KYSH_LP_ATTR, 'FLOAT_COLOR', 'POINT')
    attr.data.foreach_set("color", [c for col in C for c in col])
    me.update()
    me.materials.append(_kysh_lp_wheel_material())
    return me


def _kysh_lp_wheel_material():
    mat = bpy.data.materials.get(_KYSH_LP_WHEEL_MAT)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(_KYSH_LP_WHEEL_MAT)
    nt = _kysh_mat_tree(mat)
    nt.nodes.clear()
    at = _kysh_new_node(nt, 'ShaderNodeAttribute', (-400, 0))
    at.attribute_name = _KYSH_LP_ATTR
    em = _kysh_new_node(nt, 'ShaderNodeEmission', (-150, 0))
    out = _kysh_new_node(nt, 'ShaderNodeOutputMaterial', (100, 0))
    nt.links.new(at.outputs["Color"], em.inputs["Color"])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return mat


def _kysh_lp_in_edit(context, arm, fn):
    vl = context.view_layer
    if arm.name not in vl.objects or arm.library is not None or arm.data.library is not None:
        return False
    prev = vl.objects.active
    prev_mode = prev.mode if prev is not None else 'OBJECT'
    if prev is not None and prev.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    hidden, hide_vp = arm.hide_get(), arm.hide_viewport
    arm.hide_viewport = False
    arm.hide_set(False)
    vl.objects.active = arm
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        fn(arm.data.edit_bones)
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')
        arm.hide_set(hidden)
        arm.hide_viewport = hide_vp
        vl.objects.active = prev
        if prev is not None and prev_mode in ('POSE', 'EDIT') and prev == arm:
            try:
                bpy.ops.object.mode_set(mode=prev_mode)
            except RuntimeError:
                pass
    return True


def _kysh_lp_bones(arm, k):
    head = _kysh_lp_head_bone(arm)
    w = k * _kysh_arm_scale(arm)
    mw = arm.matrix_world
    inv = mw.inverted()
    origin = mw @ arm.data.bones[head].head_local + Vector(_KYSH_LP_OFFSET) * w
    up = (inv.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    back = inv.to_3x3() @ Vector((0.0, -1.0, 0.0))

    def make(ebs, name, x, y, length, parent):
        eb = ebs.get(name) or ebs.new(name)
        eb.head = inv @ (origin + Vector((x, 0.0, y)) * w)
        eb.tail = eb.head + up * length * k
        eb.align_roll(back)
        eb.use_deform = False
        eb.use_connect = False
        eb.parent = parent
        return eb

    def build(ebs):
        panel = make(ebs, _KYSH_LP_PANEL, 0.0, 0.0, 0.08, ebs.get(head))
        for key, _l, _s, x in _KYSH_LP_WHEELS:
            make(ebs, "LP_Anchor_" + key, x, _KYSH_LP_WHEEL_Y, 0.01, panel)
            make(ebs, "LP_" + key, x, _KYSH_LP_WHEEL_Y, 0.02, panel)
        for key, _l, _s, x, y in _KYSH_LP_SLIDERS:
            make(ebs, "LP_" + key, x, y, 0.02, panel)
        key, _s, x, y = _KYSH_LP_TOGGLE
        make(ebs, "LP_" + key, x, y, 0.02, panel)
    return build


def _kysh_lp_bcoll(arm, name, visible):
    bc = arm.data.collections_all.get(name)
    if bc is None:
        bc = arm.data.collections.new(name)
        bc.is_visible = visible
    return bc


def _kysh_lp_limit(pb, ctype, name, **kw):
    c = pb.constraints.get(name)
    if c is None or c.type != ctype:
        c = pb.constraints.new(ctype)
        c.name = name
    for key, val in kw.items():
        setattr(c, key, val)
    return c


def _kysh_lp_pose(arm, widgets):
    k = _kysh_lp_unit(arm)
    main = _kysh_lp_bcoll(arm, _KYSH_LP_BCOLL, True)
    extra = _kysh_lp_bcoll(arm, _KYSH_LP_BCOLL_EXTRA, False)
    pbs = arm.pose.bones

    def style(pb, shape, theme, coll):
        coll.assign(pb.bone)
        pb.custom_shape = shape
        pb.use_custom_shape_bone_size = False
        pb.custom_shape_scale_xyz = (k, k, k)
        if hasattr(pb, "custom_shape_wire_width"):
            pb.custom_shape_wire_width = 1.6
        pb.rotation_mode = 'XYZ'
        pb.lock_rotation = (True, True, True)
        if theme == 'CUSTOM':
            pb.color.palette = 'CUSTOM'
            pb.color.custom.normal = (0.851, 0.851, 0.851)
            pb.color.custom.select = (1.0, 1.0, 1.0)
            pb.color.custom.active = (1.0, 1.0, 1.0)
        elif theme:
            pb.color.palette = theme

    pb = pbs[_KYSH_LP_PANEL]
    style(pb, widgets["panel"], 'CUSTOM', main)
    pb.lock_location = pb.lock_scale = (True, True, True)
    pb.lock_rotation_w = True
    axes = dict(use_min_x=True, use_max_x=True, use_min_y=True, use_max_y=True, use_min_z=True, use_max_z=True,
                owner_space='LOCAL', use_transform_limit=True)
    _kysh_lp_limit(pb, 'LIMIT_LOCATION', "LP_PinLoc", **axes)
    _kysh_lp_limit(pb, 'LIMIT_SCALE', "LP_PinScale", min_x=1, max_x=1, min_y=1, max_y=1, min_z=1, max_z=1, **axes)
    _kysh_lp_limit(pb, 'LIMIT_ROTATION', "LP_PinRot", use_limit_x=True, use_limit_y=True, use_limit_z=True,
                   owner_space='LOCAL')

    for key, _l, _s, _x in _KYSH_LP_WHEELS:
        anchor = pbs["LP_Anchor_" + key]
        extra.assign(anchor.bone)
        main.unassign(anchor.bone)
        anchor.lock_location = (True, True, True)
        pb = pbs["LP_" + key]
        style(pb, widgets["picker"], 'THEME09', main)
        pb.lock_location = (False, False, True)
        _kysh_lp_limit(pb, 'LIMIT_DISTANCE', "Limit Distance", target=arm, subtarget=anchor.name,
                       distance=_KYSH_LP_RADIUS * _kysh_lp_world(arm), limit_mode='LIMITDIST_INSIDE',
                       use_transform_limit=True)
        _kysh_lp_limit(pb, 'LIMIT_SCALE', "Limit Scale", min_x=0, max_x=2, min_y=0, max_y=2, min_z=0, max_z=2,
                       use_min_x=True, use_max_x=True, use_min_y=True, use_max_y=True, use_min_z=True,
                       use_max_z=True, owner_space='LOCAL', use_transform_limit=True)
    sliders = [(s[0], widgets["knob"], 'THEME09', _KYSH_LP_SLIDE) for s in _KYSH_LP_SLIDERS]
    sliders.append((_KYSH_LP_TOGGLE[0], widgets["switch"], 'THEME01', _KYSH_LP_SWITCH))
    for key, shape, theme, reach in sliders:
        pb = pbs["LP_" + key]
        style(pb, shape, theme, main)
        pb.lock_location = (False, True, True)
        pb.lock_scale = (True, True, True)
        _kysh_lp_limit(pb, 'LIMIT_LOCATION', "Limit Location", use_min_x=True, use_max_x=True,
                       max_x=reach * k, owner_space='LOCAL', use_transform_limit=True)


def _kysh_lp_wheels(context, arm):
    me = _kysh_lp_wheel_mesh()
    k = _kysh_lp_unit(arm)
    coll = _kysh_lp_collection(context, arm)
    for key, _l, _s, _x in _KYSH_LP_WHEELS:
        bone = "LP_Anchor_" + key
        ob = next((o for o in arm.children if o.parent_type == 'BONE' and o.parent_bone == bone), None)
        if ob is None:
            ob = bpy.data.objects.new("LP_Wheel_" + key, me)
            coll.objects.link(ob)
            ob.parent = arm
            ob.parent_type = 'BONE'
            ob.parent_bone = bone
        ob.matrix_parent_inverse.identity()
        ob.location = (0.0, -0.01 * k, -0.004 * k)
        ob.rotation_euler = (0.0, 0.0, 0.0)
        ob.scale = (k, k, k)
        ob.hide_render = True
        ob.hide_select = True


def _kysh_lp_collection(context, arm):
    name = "%s Light Panel" % arm.name
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        parent = arm.users_collection[0] if arm.users_collection else context.scene.collection
        parent.children.link(coll)
    wgt = bpy.data.collections.get(_KYSH_LP_WGT_COLL)
    if wgt is not None and wgt.name not in coll.children:
        for c in bpy.data.collections:
            if wgt.name in c.children:
                break
        else:
            coll.children.link(wgt)
    return coll


def _kysh_lp_group(arm):
    for g in bpy.data.node_groups:
        if not g.name.startswith(_KYSH_LP_GROUP) or g.animation_data is None:
            continue
        for fc in g.animation_data.drivers:
            if any(t.id == arm for v in fc.driver.variables for t in v.targets):
                return g
    return None


def _kysh_lp_driver(g, path, idx, arm, expr, chans):
    fc = g.driver_add(path, idx) if idx >= 0 else g.driver_add(path)
    drv = fc.driver
    drv.type = 'SCRIPTED'
    for v in list(drv.variables):
        drv.variables.remove(v)
    for vname, bone, ttype in chans:
        var = drv.variables.new()
        var.name = vname
        var.type = 'TRANSFORMS'
        t = var.targets[0]
        t.id = arm
        t.bone_target = bone
        t.transform_type = ttype
        t.transform_space = 'LOCAL_SPACE'
    drv.expression = expr


def _kysh_lp_build_group(arm):
    k = _kysh_lp_unit(arm)
    name = _KYSH_LP_GROUP if bpy.data.node_groups.get(_KYSH_LP_GROUP) is None else "%s (%s)" % (_KYSH_LP_GROUP, arm.name)
    g = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    gout = _kysh_new_node(g, 'NodeGroupOutput', (400, 0))
    y = 300
    for key, _l, sock, _x in _KYSH_LP_WHEELS:
        g.interface.new_socket(sock, in_out='OUTPUT', socket_type='NodeSocketColor')
        n = _kysh_new_node(g, 'ShaderNodeCombineColor', (0, y))
        n.mode = 'HSV'
        n.name = "HSV_" + key
        n.label = sock
        g.links.new(n.outputs[0], gout.inputs[sock])
        bone = "LP_" + key
        xy = (("x", bone, 'LOC_X'), ("y", bone, 'LOC_Y'))
        path = 'nodes["%s"].inputs[%d].default_value'
        _kysh_lp_driver(g, path % (n.name, 0), -1, arm, "atan2(y, x) / (2 * pi) + 1.0", xy)
        _kysh_lp_driver(g, path % (n.name, 1), -1, arm,
                        "min(sqrt(x*x + y*y) / %.6f, 1.0)" % (_KYSH_LP_RADIUS * k), xy)
        _kysh_lp_driver(g, path % (n.name, 2), -1, arm, "max(s, 0.0)", (("s", bone, 'SCALE_AVG'),))
        y -= 180
    rows = [(key, sock, "clamp(x / %.6f, 0.0, 1.0)" % (_KYSH_LP_SLIDE * k)) for key, _l, sock, _x, _y in _KYSH_LP_SLIDERS]
    rows.append((_KYSH_LP_TOGGLE[0], _KYSH_LP_TOGGLE[1], "1.0 if x > %.6f else 0.0" % (_KYSH_LP_SWITCH * 0.5 * k)))
    for key, sock, expr in rows:
        g.interface.new_socket(sock, in_out='OUTPUT', socket_type='NodeSocketFloat')
        n = _kysh_new_node(g, 'ShaderNodeValue', (0, y))
        n.name = "VAL_" + key
        n.label = sock
        g.links.new(n.outputs[0], gout.inputs[sock])
        _kysh_lp_driver(g, 'nodes["%s"].outputs[0].default_value' % n.name, -1, arm, expr,
                        (("x", "LP_" + key, 'LOC_X'),))
        y -= 120
    return g


def _kysh_lp_sockets():
    return [w[2] for w in _KYSH_LP_WHEELS] + [s[2] for s in _KYSH_LP_SLIDERS] + [_KYSH_LP_TOGGLE[1]]


def _kysh_lp_main_node(mat):
    if mat is None or mat.node_tree is None:
        return None
    for n in mat.node_tree.nodes:
        if n.type == 'GROUP' and n.node_tree is not None and "_D Map" in n.inputs and "Ambient Tint" in n.inputs:
            return n
    return None


def _kysh_lp_is_target(mat):
    return (mat is not None and not mat.get(_KYSH_ROLE) and _kysh_is_kythera(mat)
            and _kysh_lp_main_node(mat) is not None)


def _kysh_lp_wire(mat, group):
    nt = mat.node_tree
    main = _kysh_lp_main_node(mat)
    node = next((n for n in nt.nodes if n.type == 'GROUP' and n.node_tree is not None
                 and n.node_tree.name.startswith(_KYSH_LP_GROUP)), None)
    if node is None:
        node = nt.nodes.new('ShaderNodeGroup')
        node.location = (main.location.x - 380, main.location.y + 260)
    node.node_tree = group
    node.name = node.label = _KYSH_LP_NODE
    for sock in _kysh_lp_sockets():
        if sock in node.outputs and sock in main.inputs:
            nt.links.new(node.outputs[sock], main.inputs[sock])


def _kysh_lp_seed(arm, mat):
    #start the panel where the shader already is so adding it doesnt change the look one bit
    main = _kysh_lp_main_node(mat)
    if main is None:
        return
    k = _kysh_lp_unit(arm)
    pbs = arm.pose.bones
    for key, _l, sock, _x in _KYSH_LP_WHEELS:
        inp = main.inputs.get(sock)
        if inp is None or inp.is_linked:
            continue
        r, g_, b = tuple(inp.default_value)[:3]
        h, s, v = colorsys.rgb_to_hsv(max(r, 0.0), max(g_, 0.0), max(b, 0.0))
        pb = pbs["LP_" + key]
        pb.location = (s * _KYSH_LP_RADIUS * k * math.cos(2 * math.pi * h),
                       s * _KYSH_LP_RADIUS * k * math.sin(2 * math.pi * h), 0.0)
        v = min(v, 2.0)
        pb.scale = (v, v, v)
    for key, _l, sock, _x, _y in _KYSH_LP_SLIDERS:
        inp = main.inputs.get(sock)
        if inp is not None and not inp.is_linked:
            pbs["LP_" + key].location = (min(max(float(inp.default_value), 0.0), 1.0) * _KYSH_LP_SLIDE * k, 0.0, 0.0)
    inp = main.inputs.get(_KYSH_LP_TOGGLE[1])
    if inp is not None and not inp.is_linked:
        pbs["LP_" + _KYSH_LP_TOGGLE[0]].location = (_KYSH_LP_SWITCH * k if inp.default_value else 0.0, 0.0, 0.0)


def _kysh_lp_arm_candidates(obj):
    arms = []
    for m in obj.modifiers:
        if m.type == 'ARMATURE' and m.object is not None and m.object.type == 'ARMATURE' and m.object not in arms:
            arms.append(m.object)
    p = obj.parent
    while p is not None:
        if p.type == 'ARMATURE' and p not in arms:
            arms.append(p)
        p = p.parent
    return arms


def _kysh_lp_arm_links(arm):
    out = set()
    p = arm.parent
    while p is not None:
        if p.type == 'ARMATURE':
            out.add(p)
        p = p.parent
    cons = list(arm.constraints)
    if arm.pose is not None:
        for pb in arm.pose.bones:
            cons.extend(pb.constraints)
    for c in cons:
        t = getattr(c, "target", None)
        if t is not None and t != arm and t.type == 'ARMATURE':
            out.add(t)
    return out


def _kysh_lp_char_map(objs):
    #face rig n body rig = same girl, they get glued by constraints so we union em into one char
    cands = {}
    counts = {}
    for obj in objs:
        if not any(_kysh_lp_is_target(s.material) for s in obj.material_slots):
            continue
        arms = _kysh_lp_arm_candidates(obj)
        if arms:
            cands[obj] = arms
        for a in arms:
            counts[a] = counts.get(a, 0) + 1
    root = {}

    def find(a):
        root.setdefault(a, a)
        while root[a] != a:
            root[a] = root[root[a]]
            a = root[a]
        return a

    def union(a, b):
        root[find(a)] = find(b)
    for arms in cands.values():
        for a in arms[1:]:
            union(arms[0], a)
    for a in list(counts):
        find(a)
        for b in _kysh_lp_arm_links(a):
            if b in counts or _kysh_lp_has(b):
                union(a, b)
    clusters = {}
    for a in list(root):
        clusters.setdefault(find(a), []).append(a)
    pick = {}
    for members in clusters.values():
        arm = next((a for a in members if _kysh_lp_has(a)), None)
        if arm is None:
            good = [a for a in members if _kysh_lp_head_bone(a)]
            arm = max(good, key=lambda a: (counts.get(a, 0), len(a.data.bones))) if good else None
        for a in members:
            pick[a] = arm
    out = {}
    for obj, arms in cands.items():
        arm = pick.get(find(arms[0])) or pick.get(arms[0])
        if arm is not None:
            out.setdefault(arm, []).append(obj)
    return out


def _kysh_lp_setup(context, objs, create=True):
    built = 0
    widgets = None
    for arm, members in _kysh_lp_char_map(objs).items():
        fresh = not _kysh_lp_has(arm)
        if fresh and not create:
            continue
        mats = []
        for obj in members:
            for s in obj.material_slots:
                if _kysh_lp_is_target(s.material) and s.material not in mats:
                    mats.append(s.material)
        if fresh:
            k = _kysh_lp_calc_unit(arm)
            if not _kysh_lp_in_edit(context, arm, _kysh_lp_bones(arm, k)):
                continue
            arm.pose.bones[_KYSH_LP_PANEL][_KYSH_LP_UNIT_PROP] = k
            widgets = widgets or _kysh_lp_widgets()
            _kysh_lp_pose(arm, widgets)
            body = next((m for m in mats if m.name.startswith(_KYSH_BODY_PREFIX)), mats[0] if mats else None)
            if body is not None:
                _kysh_lp_seed(arm, body)
            _kysh_lp_wheels(context, arm)
            built += 1
        group = _kysh_lp_group(arm) or _kysh_lp_build_group(arm)
        for m in mats:
            _kysh_lp_wire(m, group)
    return built


def _kysh_lp_rigs(context):
    return [o for o in context.scene.objects if _kysh_lp_has(o)]


def _kysh_lp_bake_values(arm):
    k = _kysh_lp_unit(arm)
    pbs = arm.pose.bones
    vals = {}
    for key, _l, sock, _x in _KYSH_LP_WHEELS:
        pb = pbs.get("LP_" + key)
        if pb is None:
            continue
        x, y = pb.location.x, pb.location.y
        h = (math.atan2(y, x) / (2 * math.pi)) % 1.0
        s = min(math.hypot(x, y) / (_KYSH_LP_RADIUS * k), 1.0)
        v = max(sum(pb.scale) / 3.0, 0.0)
        vals[sock] = colorsys.hsv_to_rgb(h, s, v) + (1.0,)
    for key, _l, sock, _x, _y in _KYSH_LP_SLIDERS:
        pb = pbs.get("LP_" + key)
        if pb is not None:
            vals[sock] = min(max(pb.location.x / (_KYSH_LP_SLIDE * k), 0.0), 1.0)
    pb = pbs.get("LP_" + _KYSH_LP_TOGGLE[0])
    if pb is not None:
        vals[_KYSH_LP_TOGGLE[1]] = pb.location.x > _KYSH_LP_SWITCH * 0.5 * k
    return vals


def _kysh_lp_remove(context, arm):
    group = _kysh_lp_group(arm)
    vals = _kysh_lp_bake_values(arm)
    if group is not None:
        for mat in bpy.data.materials:
            if mat.node_tree is None:
                continue
            nodes = [n for n in mat.node_tree.nodes if n.type == 'GROUP' and n.node_tree == group]
            if not nodes:
                continue
            main = _kysh_lp_main_node(mat)
            for n in nodes:
                mat.node_tree.nodes.remove(n)
            if main is not None:
                #baking the panel values into the mat so removing it dont reset ur lighting
                for sock, val in vals.items():
                    inp = main.inputs.get(sock)
                    if inp is not None:
                        try:
                            inp.default_value = val
                        except (TypeError, ValueError):
                            pass
        bpy.data.node_groups.remove(group)
    for ob in [o for o in arm.children if o.parent_type == 'BONE' and o.parent_bone.startswith("LP_")]:
        bpy.data.objects.remove(ob, do_unlink=True)
    names = set(_kysh_lp_bone_names())

    def strip(ebs):
        for eb in [eb for eb in ebs if eb.name in names]:
            ebs.remove(eb)
    _kysh_lp_in_edit(context, arm, strip)
    for nm in (_KYSH_LP_BCOLL, _KYSH_LP_BCOLL_EXTRA):
        bc = arm.data.collections_all.get(nm)
        if bc is not None and not len(bc.bones):
            arm.data.collections.remove(bc)
    coll = bpy.data.collections.get("%s Light Panel" % arm.name)
    if coll is not None and not len(coll.objects):
        bpy.data.collections.remove(coll)
    if not any(_kysh_lp_has(o) for o in bpy.data.objects):
        for nm in ("LP_WGT_Panel", "LP_WGT_Picker", "LP_WGT_Knob", "LP_WGT_Switch"):
            ob = bpy.data.objects.get(nm)
            if ob is not None:
                me = ob.data
                bpy.data.objects.remove(ob, do_unlink=True)
                if me is not None and me.users == 0:
                    bpy.data.meshes.remove(me)
        wgt = bpy.data.collections.get(_KYSH_LP_WGT_COLL)
        if wgt is not None and not len(wgt.objects):
            bpy.data.collections.remove(wgt)


def _kysh_lp_auto():
    prefs = _kysh_prefs()
    return prefs.auto_light_panel if prefs is not None else True


_KYSH_LAST = {"lp": 0, "lp_err": ""}


def _kysh_report(op, total, faces):
    msg = "Converted %d material slot(s)" % total
    if faces:
        msg += ", set up face vectors on %d object(s)" % faces
    if _KYSH_LAST["lp"]:
        msg += ", added %d light panel(s)" % _KYSH_LAST["lp"]
    op.report({'INFO'}, msg)
    if _KYSH_LAST["lp_err"]:
        op.report({'WARNING'}, "Light panel skipped: %s" % _KYSH_LAST["lp_err"])


#operators

class JIDEEH_OT_import_kythera_shader(Operator, ImportHelper):
    bl_idname = "jideeh.import_kythera_shader"
    bl_label = "Import Kythera's Shader"
    bl_description = "Apply Kythera's shader to every mesh in the scene (Setup-Wizard or raw ZZZ FBX materials)"
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".blend"
    filter_glob: StringProperty(default="*.blend", options={'HIDDEN'})

    def invoke(self, context, event):
        #already know where the blend is so skip the file browser entirely
        cached = _kysh_get_cached(context)
        if _kysh_cache_enabled() and cached:
            self.filepath = cached
            return self.execute(context)
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        path = self.filepath if self.filepath else _kysh_get_cached(context)
        total, faces, err = _kysh_apply_from_file(context, path)
        if err is not None:
            self.report({'ERROR'}, err)
            return {'CANCELLED'}
        _kysh_report(self, total, faces)
        return {'FINISHED'}


class JIDEEH_OT_kythera_import_fbx(Operator, ImportHelper):
    bl_idname = "jideeh.kythera_import_fbx"
    bl_label = "Import Raw ZZZ FBX"
    bl_description = ("Import a raw ZZZ character FBX and apply Kythera's shader, "
                      "pulling _D/_M/_A/_N maps and the face lightmap from the FBX folder")
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".fbx"
    filter_glob: StringProperty(default="*.fbx", options={'HIDDEN'})

    def execute(self, context):
        shader = _kysh_get_cached(context)
        if not shader:
            self.report({'ERROR'}, "Pick Kythera's shader .blend first (Import Kythera's Shader)")
            return {'CANCELLED'}
        before = set(bpy.data.objects)
        try:
            bpy.ops.import_scene.fbx(filepath=self.filepath)
        except RuntimeError as e:
            #blender's importer dies halfway on some rips n leaves a pile of half-built junk, sweep it
            _kysh_delete_objects([o for o in bpy.data.objects if o not in before])
            lines = [ln.strip() for ln in str(e).splitlines()
                     if ln.strip() and not ln.strip().startswith(("Location:", "File ", "~", "^"))]
            last = next((ln for ln in reversed(lines) if "Error" in ln), lines[-1] if lines else "unknown error")
            self.report({'ERROR'}, "Blender's FBX importer failed on this file (%s). "
                                   "Nothing was changed, try re-exporting the FBX" % last)
            return {'CANCELLED'}
        new_objs = [o for o in bpy.data.objects if o not in before and o.type == 'MESH']
        total, faces, err = _kysh_apply_from_file(context, shader, new_objs,
                                                  os.path.dirname(self.filepath))
        if err is not None:
            self.report({'ERROR'}, err)
            return {'CANCELLED'}
        _kysh_report(self, total, faces)
        return {'FINISHED'}


class JIDEEH_OT_kythera_reapply(Operator):
    bl_idname = "jideeh.kythera_reapply"
    bl_label = "Reapply To New Objects"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        total, faces, err = _kysh_apply_from_file(context, _kysh_get_cached(context))
        if err is not None:
            self.report({'ERROR'}, err)
            return {'CANCELLED'}
        _kysh_report(self, total, faces)
        return {'FINISHED'}


class JIDEEH_OT_kythera_setup_face(Operator):
    bl_idname = "jideeh.kythera_setup_face"
    bl_label = "Fix Face Lighting"
    bl_description = ("Add the sun, the Head Direction empty and the face-vector Geometry Nodes "
                      "to every object using Kythera's face shader")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sun = _kysh_ensure_sun(context)
        n = 0
        for obj in _kysh_targets(context):
            if any(_kysh_material_is_face(s.material) for s in obj.material_slots):
                _kysh_setup_face_object(context, obj, sun)
                n += 1
        self.report({'INFO'}, "Face vectors set up on %d object(s)" % n)
        return {'FINISHED'}

class JIDEEH_OT_kythera_add_outlines(Operator):
    bl_idname = "jideeh.kythera_add_outlines"
    bl_label = "Add Outlines"
    bl_options = {'REGISTER', 'UNDO'}

    fast: BoolProperty(name="Fast", default=False)

    @classmethod
    def description(cls, context, props):
        if props.fast:
            return ("Inverted-hull outlines on every converted mesh with a lightweight Geometry Nodes setup. "
                    "Seams are welded once at setup instead of every frame, so posing and playback stay smooth")
        return ("Inverted-hull outlines like the HoYoverse Setup Wizard: Geometry Nodes with Merge by Distance "
                "on body meshes and a Solidify modifier on the face")

    def execute(self, context):
        n = _kysh_add_outlines(context, self.fast)
        self.report({'INFO'}, "Added outlines to %d object(s)" % n)
        return {'FINISHED'}


class JIDEEH_OT_kythera_remove_outlines(Operator):
    bl_idname = "jideeh.kythera_remove_outlines"
    bl_label = "Remove Outlines"
    bl_description = "Remove the outline modifiers and outline material slots from every mesh"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        n = 0
        for obj in _kysh_targets(context):
            if any(_kysh_ol_is_mod(m) for m in obj.modifiers):
                n += 1
            _kysh_ol_remove(obj)
        for mat in list(bpy.data.materials):
            if mat.get(_KYSH_ROLE) == "outline" and mat.users == 0:
                bpy.data.materials.remove(mat)
        self.report({'INFO'}, "Removed outlines from %d object(s)" % n)
        return {'FINISHED'}


class JIDEEH_OT_kythera_clear_cache(Operator):
    bl_idname = "jideeh.kythera_clear_cache"
    bl_label = "Clear Cache"
    bl_description = ("Forget the cached shader .blend. Next Import Kythera's Shader opens the file browser "
                      "so you can pick a newer version")
    bl_options = {'REGISTER'}

    def execute(self, context):
        _kysh_clear_cached(context)
        self.report({'INFO'}, "Cleared cached shader file, next import will ask for it again")
        return {'FINISHED'}


class JIDEEH_OT_kythera_select_unconverted(Operator):
    bl_idname = "jideeh.kythera_select_unconverted"
    bl_label = "Select Unconverted"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for o in context.scene.objects:
            o.select_set(False)
        hits = 0
        last = None
        for obj in context.scene.objects:
            if obj.type != 'MESH' or not obj.visible_get():
                continue
            for slot in obj.material_slots:
                if slot.material is None:
                    continue
                base = _kysh_strip_dup(slot.material.name)
                if base in _KYSH_BODY_MATERIALS or base == _KYSH_FACE_MATERIAL or base.startswith("MAT_"):
                    obj.select_set(True)
                    last = obj
                    hits += 1
                    break
        if last is not None:
            context.view_layer.objects.active = last
        self.report({'INFO'}, "%d object(s) still using original ZZZ materials" % hits)
        return {'FINISHED'}


class JIDEEH_OT_kythera_purge_old(Operator):
    bl_idname = "jideeh.kythera_purge_old"
    bl_label = "Purge Old ZZZ Materials"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        removed = 0
        for mat in list(bpy.data.materials):
            base = _kysh_strip_dup(mat.name)
            if base in _KYSH_BODY_MATERIALS or base == _KYSH_FACE_MATERIAL or base.startswith("MAT_"):
                mat.use_fake_user = False
                if mat.users == 0:
                    bpy.data.materials.remove(mat)
                    removed += 1
        self.report({'INFO'}, "Removed %d unused material(s)" % removed)
        return {'FINISHED'}


class JIDEEH_OT_kythera_fix_colorspace(Operator):
    bl_idname = "jideeh.kythera_fix_colorspace"
    bl_label = "Fix Texture Color Spaces"
    bl_description = "Set every Body_M, Body_A and Body_N image texture to Non-Color"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        n = _kysh_fix_all_colorspaces()
        self.report({'INFO'}, "Set %d image(s) to Non-Color" % n)
        return {'FINISHED'}


class JIDEEH_OT_kythera_add_light_panel(Operator):
    bl_idname = "jideeh.kythera_add_light_panel"
    bl_label = "Add Light Panel"
    bl_description = ("Add the Light Panel rig next to each character's head: color wheels and sliders "
                      "that drive Ambient, Lit, Shadow, SSS and Rim on every Kythera material")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        n = _kysh_lp_setup(context, _kysh_targets(context), create=True)
        if not n and not _kysh_lp_rigs(context):
            self.report({'WARNING'}, "No armature with a head bone drives a Kythera-shaded mesh")
            return {'CANCELLED'}
        self.report({'INFO'}, "Added %d light panel(s), rewired the rest" % n)
        return {'FINISHED'}


class JIDEEH_OT_kythera_remove_light_panel(Operator):
    bl_idname = "jideeh.kythera_remove_light_panel"
    bl_label = "Remove Light Panel"
    bl_description = ("Remove the Light Panel bones, wheels and controls. "
                      "Current panel colors and sliders are baked into the materials first")
    bl_options = {'REGISTER', 'UNDO'}

    armature: StringProperty(default="", options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        rigs = [o for o in _kysh_lp_rigs(context) if not self.armature or o.name == self.armature]
        for arm in rigs:
            _kysh_lp_remove(context, arm)
        self.report({'INFO'}, "Removed %d light panel(s)" % len(rigs))
        return {'FINISHED'}


class JIDEEH_OT_kythera_pose_light_panel(Operator):
    bl_idname = "jideeh.kythera_pose_light_panel"
    bl_label = "Pose Light Panel"
    bl_description = "Jump into Pose Mode on the rig with only the Light Panel controls selected"
    bl_options = {'REGISTER', 'UNDO'}

    armature: StringProperty(default="", options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        arm = bpy.data.objects.get(self.armature) if self.armature else next(iter(_kysh_lp_rigs(context)), None)
        if not _kysh_lp_has(arm) or arm.name not in context.view_layer.objects:
            self.report({'WARNING'}, "No light panel rig found")
            return {'CANCELLED'}
        if context.object is not None and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for o in context.view_layer.objects:
            o.select_set(False)
        arm.hide_set(False)
        arm.select_set(True)
        context.view_layer.objects.active = arm
        bc = arm.data.collections_all.get(_KYSH_LP_BCOLL)
        if bc is not None:
            bc.is_visible = True
        bpy.ops.object.mode_set(mode='POSE')
        names = set(_kysh_lp_bone_names())
        for pb in arm.pose.bones:
            want = pb.name in names and pb.name != _KYSH_LP_PANEL and not pb.name.startswith("LP_Anchor_")
            #5.0 moved bone selection onto the pose bone, older blender still keeps it on Bone
            if hasattr(pb, "select"):
                pb.select = want
            else:
                pb.bone.select = want
        return {'FINISHED'}


#auto updater from github releases
#release format it understands, pick one per release
#  a py asset, thats just the addon file like kythera_shader.py
#  a zip asset w the addon py inside or a package folder
#  no asset at all, then it uses githubs source zip for the tag
#tag needs the version in it like v1.6.2 and it shud match bl_info version or itll keep nagging u

_KYSH_REPO = "Jideeh1/Kytheras-ZZZ-Shader"
_KYSH_API = "https://api.github.com/repos/%s/releases" % _KYSH_REPO
_KYSH_RELEASES_PAGE = "https://github.com/%s/releases" % _KYSH_REPO
_KYSH_UA = "Kythera-Shader-Updater"

#shared between worker thread n the ui, dont touch bpy from the thread ever or blender goes boom
_KYSH_UPD = {
    "busy": False,
    "status": "",
    "latest": None,        #version tuple
    "latest_tag": "",
    "notes": "",
    "release": None,       #raw release dict
    "installed": None,     #version tuple thats on disk waitin for a reload
    "error": "",
}


def _kysh_current_version():
    return tuple(bl_info.get("version", (0, 0, 0)))


def _kysh_parse_version(tag):
    nums = re.findall(r"\d+", tag or "")
    if not nums:
        return None
    v = tuple(int(n) for n in nums[:3])
    return v + (0,) * (3 - len(v))

def _kysh_vstr(v):
    return ".".join(str(x) for x in v) if v else "?"


#github pls dont rate limit me i only asked 60 times
def _kysh_http_get(url, accept="application/vnd.github+json", timeout=20):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": _KYSH_UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _kysh_fetch_latest(include_pre):
    data = json.loads(_kysh_http_get(_KYSH_API + "?per_page=20").decode("utf-8"))
    best = None
    best_v = None
    for rel in data:
        if rel.get("draft"):
            continue
        if rel.get("prerelease") and not include_pre:
            continue
        v = _kysh_parse_version(rel.get("tag_name") or rel.get("name"))
        if v is None:
            continue
        if best_v is None or v > best_v:
            best, best_v = rel, v
    return best, best_v


def _kysh_addon_target():
    #path and is_package of the installed addon
    path = os.path.abspath(__file__)
    is_pkg = os.path.basename(path) == "__init__.py"
    return (os.path.dirname(path) if is_pkg else path), is_pkg


#making sure we dont install a 404 page as python code lmfao
def _kysh_valid_addon_source(src_bytes):
    try:
        text = src_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if "bl_info" not in text or "def register" not in text:
        return False
    try:
        compile(text, "kythera_update", "exec")
    except SyntaxError:
        return False
    return True


def _kysh_pick_from_zip(zbytes):
    #gives back file plus bytes for a single py, or pkg plus zipfile plus prefix for a package
    zf = zipfile.ZipFile(io.BytesIO(zbytes))
    names = [n for n in zf.namelist() if not n.endswith("/")]
    my_name = os.path.basename(os.path.abspath(__file__))
    #first try a package folder w an __init__ that has bl_info
    inits = sorted((n for n in names if n.endswith("__init__.py")), key=lambda n: n.count("/"))
    for n in inits:
        data = zf.read(n)
        if _kysh_valid_addon_source(data):
            return ("pkg", zf, n[: -len("__init__.py")])
    # then a single file addon, prefer one w the same name as the installed one
    pys = sorted((n for n in names if n.endswith(".py")),
                 key=lambda n: (os.path.basename(n) != my_name, n.count("/")))
    for n in pys:
        data = zf.read(n)
        if _kysh_valid_addon_source(data):
            return ("file", data)
    return None


def _kysh_download_release(rel):
    assets = rel.get("assets") or []
    py_assets = [a for a in assets if a.get("name", "").lower().endswith(".py")]
    zip_assets = [a for a in assets if a.get("name", "").lower().endswith(".zip")]
    if py_assets:
        data = _kysh_http_get(py_assets[0]["browser_download_url"], accept="application/octet-stream")
        if _kysh_valid_addon_source(data):
            return ("file", data)
    for a in zip_assets:
        data = _kysh_http_get(a["browser_download_url"], accept="application/octet-stream")
        picked = _kysh_pick_from_zip(data)
        if picked:
            return picked
    if rel.get("zipball_url"):
        picked = _kysh_pick_from_zip(_kysh_http_get(rel["zipball_url"], accept="application/zip", timeout=60))
        if picked:
            return picked
    raise RuntimeError("Release has no usable add-on file")


def _kysh_install_payload(payload):
    target, is_pkg = _kysh_addon_target()
    if payload[0] == "file":
        data = payload[1]
        dest = os.path.join(target, "__init__.py") if is_pkg else target
        if os.path.isfile(dest):
            #backup just in case i push a broken release at 3am again
            shutil.copy2(dest, dest + ".bak")
        tmp = dest + ".new"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)
        return
    _kind, zf, prefix = payload
    if not is_pkg:
        #installed as single file but release is a package, just yoink its __init__ lol
        data = zf.read(prefix + "__init__.py")
        shutil.copy2(target, target + ".bak")
        with open(target + ".new", "wb") as fh:
            fh.write(data)
        os.replace(target + ".new", target)
        return
    for n in zf.namelist():
        if not n.startswith(prefix) or n.endswith("/"):
            continue
        rel_path = n[len(prefix):]
        #no escaping the addon folder thank u very much
        if not rel_path or ".." in rel_path.split("/"):
            continue
        dest = os.path.join(target, *rel_path.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isfile(dest) and rel_path == "__init__.py":
            shutil.copy2(dest, dest + ".bak")
        with open(dest, "wb") as fh:
            fh.write(zf.read(n))


def _kysh_worker(include_pre, install):
    st = _KYSH_UPD
    try:
        st["status"] = "Checking GitHub..."
        rel, v = _kysh_fetch_latest(include_pre)
        if rel is None:
            st["latest"], st["release"] = None, None
            st["status"] = "No releases published yet"
            return
        st["latest"], st["latest_tag"], st["release"] = v, rel.get("tag_name", ""), rel
        st["notes"] = (rel.get("body") or "").strip()
        current = st["installed"] or _kysh_current_version()
        if v <= current:
            st["status"] = "Up to date (v%s)" % _kysh_vstr(current)
            return
        if not install:
            st["status"] = "Update available: v%s" % _kysh_vstr(v)
            return
        st["status"] = "Downloading v%s..." % _kysh_vstr(v)
        payload = _kysh_download_release(rel)
        _kysh_install_payload(payload)
        st["installed"] = v
        st["status"] = "Installed v%s - restart Blender (or Reload) to finish" % _kysh_vstr(v)
    except Exception as e:  #network dying, rate limit, busted zip etc idk
        st["error"] = str(e)
        st["status"] = "Update failed: %s" % e
    finally:
        st["busy"] = False

def _kysh_prefs():
    addon = bpy.context.preferences.addons.get(__name__)
    return addon.preferences if addon is not None else None


def _kysh_start_update(include_pre, install):
    if _KYSH_UPD["busy"]:
        return False
    _KYSH_UPD["busy"] = True
    _KYSH_UPD["error"] = ""
    threading.Thread(target=_kysh_worker, args=(include_pre, install), daemon=True).start()
    bpy.app.timers.register(_kysh_redraw_while_busy, first_interval=0.5)
    return True


def _kysh_redraw_while_busy():
    try:
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type in ('VIEW_3D', 'PREFERENCES'):
                    area.tag_redraw()
    except (AttributeError, ReferenceError):
        pass
    return 0.5 if _KYSH_UPD["busy"] else None


def _kysh_startup_check():
    prefs = _kysh_prefs()
    if prefs is None or not prefs.auto_check:
        return None
    now = time.time()
    if now - prefs.last_check < prefs.check_interval_hours * 3600:
        return None
    prefs.last_check = now
    _kysh_start_update(prefs.include_prerelease, prefs.auto_install)
    return None


#turn it off and on again, the ancient IT ritual
def _kysh_reload_addon():
    import addon_utils
    import sys
    name = __name__
    #disabling an addon wipes its prefs so stash em first or the shader cache goes poof
    saved = {}
    prefs = _kysh_prefs()
    if prefs is not None:
        for key in ("shader_path", "use_shader_cache", "auto_light_panel", "auto_check", "auto_install",
                    "include_prerelease", "check_interval_hours", "last_check"):
            saved[key] = getattr(prefs, key)
    addon_utils.disable(name, default_set=True)  #brb
    sys.modules.pop(name, None)  #make sure we actually load the new file n not the old one in memory
    addon_utils.enable(name, default_set=True)  #reimports bc the file changed ngl
    addon = bpy.context.preferences.addons.get(name)
    if addon is not None and saved:
        for key, val in saved.items():
            try:
                setattr(addon.preferences, key, val)
            except (AttributeError, TypeError):
                pass
        try:
            bpy.context.preferences.is_dirty = True
            if not bpy.context.preferences.use_preferences_save:
                bpy.ops.wm.save_userpref()
        except RuntimeError:
            pass
    return None


class JIDEEH_OT_kythera_check_update(Operator):
    bl_idname = "jideeh.kythera_check_update"
    bl_label = "Check for Updates"
    bl_description = "Look for a newer Kythera Shader release on GitHub"

    def execute(self, context):
        prefs = _kysh_prefs()
        pre = prefs.include_prerelease if prefs else False
        if prefs:
            prefs.last_check = time.time()
        if not _kysh_start_update(pre, install=False):
            self.report({'WARNING'}, "Already checking")
        return {'FINISHED'}


class JIDEEH_OT_kythera_install_update(Operator):
    bl_idname = "jideeh.kythera_install_update"
    bl_label = "Install Update"
    bl_description = "Download the latest release from GitHub and replace this add-on (a .bak copy is kept)"

    def execute(self, context):
        prefs = _kysh_prefs()
        pre = prefs.include_prerelease if prefs else False
        if not _kysh_start_update(pre, install=True):
            self.report({'WARNING'}, "Updater is busy")
        return {'FINISHED'}


class JIDEEH_OT_kythera_reload_addon(Operator):
    bl_idname = "jideeh.kythera_reload_addon"
    bl_label = "Reload Add-on"
    bl_description = "Reload the add-on so the downloaded update takes effect without restarting Blender"

    def execute(self, context):
        bpy.app.timers.register(_kysh_reload_addon, first_interval=0.1)
        return {'FINISHED'}



class JIDEEH_OT_kythera_open_releases(Operator):
    bl_idname = "jideeh.kythera_open_releases"
    bl_label = "Open Releases Page"

    def execute(self, context):
        bpy.ops.wm.url_open(url=_KYSH_RELEASES_PAGE)
        return {'FINISHED'}


def _kysh_draw_updater(layout):
    st = _KYSH_UPD
    col = layout.column(align=True)
    col.label(text="Installed: v%s" % _kysh_vstr(_kysh_current_version()), icon='PLUGIN')
    if st["status"]:
        icon = 'ERROR' if st["error"] else ('SORTTIME' if st["busy"] else 'INFO')
        col.label(text=st["status"], icon=icon)
    row = col.row(align=True)
    row.enabled = not st["busy"]
    row.operator("jideeh.kythera_check_update", icon='FILE_REFRESH')
    current = st["installed"] or _kysh_current_version()
    if st["latest"] and st["latest"] > current:
        r = col.row(align=True)
        r.enabled = not st["busy"]
        r.scale_y = 1.3
        r.operator("jideeh.kythera_install_update", text="Install v%s" % _kysh_vstr(st["latest"]), icon='IMPORT')
    if st["installed"]:
        r = col.row(align=True)
        r.alert = True
        r.operator("jideeh.kythera_reload_addon", icon='FILE_REFRESH')
    col.operator("jideeh.kythera_open_releases", icon='URL')


class KytheraShaderPreferences(AddonPreferences):
    bl_idname = __name__

    auto_check: BoolProperty(
        name="Check for updates automatically",
        description="Check GitHub for a new release when Blender starts",
        default=True,
    )
    auto_install: BoolProperty(
        name="Install updates automatically",
        description="Download and install new releases as soon as they are found "
                    "(takes effect after restarting Blender)",
        default=True,
    )
    include_prerelease: BoolProperty(
        name="Include pre-releases",
        default=False,
    )
    check_interval_hours: IntProperty(
        name="Check every (hours)",
        default=12, min=0, max=24 * 30,
        description="0 = every time Blender starts",
    )
    last_check: FloatProperty(default=0.0, options={'HIDDEN'})
    shader_path: StringProperty(
        name="Shader .blend",
        description="Cached Kythera's shader file, used by every import without asking again",
        subtype='FILE_PATH',
        default="",
    )
    use_shader_cache: BoolProperty(
        name="Remember shader file",
        description="Skip the file browser on Import Kythera's Shader once a file was picked",
        default=True,
    )
    auto_light_panel: BoolProperty(
        name="Add Light Panel on import",
        description="Build the Light Panel rig next to the character's head whenever shaders are imported",
        default=True,
    )

    def draw(self, context):
        layout = self.layout
        sbox = layout.box()
        sbox.label(text="Shader file", icon='BLENDER')
        sbox.prop(self, "use_shader_cache")
        sbox.prop(self, "auto_light_panel")
        row = sbox.row(align=True)
        row.prop(self, "shader_path", text="")
        row.operator("jideeh.kythera_clear_cache", text="", icon='X')
        box = layout.box()
        box.label(text="Updates", icon='WORLD')
        box.prop(self, "auto_check")
        sub = box.column()
        sub.enabled = self.auto_check
        sub.prop(self, "auto_install")
        sub.prop(self, "check_interval_hours")
        box.prop(self, "include_prerelease")
        _kysh_draw_updater(box)


#ui

def _kysh_draw_subpanel(layout, data, prop_name, label, icon):
    box = layout.box()
    row = box.row()
    row.alignment = 'LEFT'
    row.prop(
        data,
        prop_name,
        icon='TRIA_DOWN' if getattr(data, prop_name) else 'TRIA_RIGHT',
        icon_only=True,
        emboss=False,
    )
    row.label(text=label, icon=icon)
    return box, getattr(data, prop_name)


class JIDEEH_PT_kythera_shader(Panel):
    bl_label = "Kythera Shader"
    bl_idname = "JIDEEH_PT_kythera_shader"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Kythera"

    def draw(self, context):
        layout = self.layout
        scn = context.scene
        menu, menu_open = _kysh_draw_subpanel(layout, scn, "kythera_shader_show_menu", "Kythera Shader", 'SHADING_RENDERED')
        if not menu_open:
            return
        st = _KYSH_UPD
        current = st["installed"] or _kysh_current_version()
        if st["installed"]:
            warn = menu.row()
            warn.alert = True
            warn.operator("jideeh.kythera_reload_addon",
                          text="v%s installed - Reload" % _kysh_vstr(st["installed"]), icon='FILE_REFRESH')
        elif st["latest"] and st["latest"] > current:
            menu.operator("jideeh.kythera_install_update",
                          text="Update to v%s" % _kysh_vstr(st["latest"]), icon='IMPORT')
        col = menu.column(align=True)
        row = col.row(align=True)
        row.scale_y = 1.5
        row.operator("jideeh.import_kythera_shader", icon='IMPORT')
        row = col.row(align=True)
        row.operator("jideeh.kythera_import_fbx", icon='ARMATURE_DATA')
        row = col.row(align=True)
        row.operator("jideeh.kythera_reapply", icon='FILE_REFRESH')
        cached = _kysh_get_cached(context)
        row = menu.row(align=True)
        if cached:
            row.label(text=os.path.basename(cached), icon='BLENDER')
            row.operator("jideeh.kythera_clear_cache", text="", icon='X')
        else:
            row.label(text="No shader cached yet", icon='QUESTION')

        box, expanded = _kysh_draw_subpanel(menu, scn, "kythera_shader_show_light", "Light", 'LIGHT_SUN')
        if expanded:
            box.prop(scn, "kythera_sun", text="Sun")
            sun = scn.kythera_sun
            if sun is not None and sun.type == 'LIGHT':
                box.prop(sun, "rotation_euler", text="Direction")
                box.prop(sun.data, "energy")
            box.operator("jideeh.kythera_setup_face", icon='FACESEL')
            lp = box.column(align=True)
            lp.label(text="Light Panel", icon='COLOR')
            rigs = _kysh_lp_rigs(context)
            for arm in rigs:
                row = lp.row(align=True)
                row.label(text=arm.name, icon='ARMATURE_DATA')
                bc = arm.data.collections_all.get(_KYSH_LP_BCOLL)
                if bc is not None:
                    row.prop(bc, "is_visible", text="", icon='HIDE_OFF' if bc.is_visible else 'HIDE_ON', emboss=False)
                op = row.operator("jideeh.kythera_pose_light_panel", text="", icon='POSE_HLT')
                op.armature = arm.name
                op = row.operator("jideeh.kythera_remove_light_panel", text="", icon='X')
                op.armature = arm.name
            lp.operator("jideeh.kythera_add_light_panel",
                        text="Rewire Light Panel" if rigs else "Add Light Panel", icon='ADD')
            prefs = _kysh_prefs()
            if prefs is not None:
                lp.prop(prefs, "auto_light_panel", text="Add on import")

        box, expanded = _kysh_draw_subpanel(menu, scn, "kythera_shader_show_outlines", "Outlines", 'MOD_SOLIDIFY')
        if expanded:
            col = box.column(align=True)
            op = col.operator("jideeh.kythera_add_outlines", text="Add Outlines", icon='MOD_SOLIDIFY')
            op.fast = False
            op = col.operator("jideeh.kythera_add_outlines", text="Add Fast Outlines", icon='FF')
            op.fast = True
            col.operator("jideeh.kythera_remove_outlines", icon='X')
            master, mmod = _kysh_ol_master(scn)
            if mmod is not None:
                sub = box.column()
                row = sub.row(align=True)
                row.label(text=master.name, icon='OUTLINER_OB_MESH')
                row.prop(mmod, "show_viewport", text="")
                row.prop(mmod, "show_render", text="")
                for name in ("Thickness", "Outline Color", "Flat Color", "Screen Space"):
                    data, prop, _p = _kysh_ol_input(mmod, name)
                    if data is not None:
                        sub.prop(data, prop, text=name)

        box, expanded = _kysh_draw_subpanel(menu, scn, "kythera_shader_show_tools", "Tools", 'TOOL_SETTINGS')
        if expanded:
            tools = box.column(align=True)
            tools.operator("jideeh.kythera_select_unconverted", icon='RESTRICT_SELECT_OFF')
            tools.operator("jideeh.kythera_purge_old", icon='TRASH')
            tools.operator("jideeh.kythera_fix_colorspace", icon='IMAGE_DATA')
            row = box.row(align=True)
            row.operator("jideeh.kythera_clear_cache", text="Clear Cache", icon='TRASH')
            prefs = _kysh_prefs()
            if prefs is not None:
                row.prop(prefs, "use_shader_cache", text="Cache")

        box, expanded = _kysh_draw_subpanel(menu, scn, "kythera_shader_show_update", "Updates", 'WORLD')
        if expanded:
            _kysh_draw_updater(box)
            prefs = _kysh_prefs()
            if prefs is not None:
                box.prop(prefs, "auto_check", text="Auto-check")
                box.prop(prefs, "auto_install", text="Auto-install")


_KYSH_CLASSES = (
    JIDEEH_OT_import_kythera_shader,
    JIDEEH_OT_kythera_import_fbx,
    JIDEEH_OT_kythera_reapply,
    JIDEEH_OT_kythera_setup_face,
    JIDEEH_OT_kythera_add_outlines,
    JIDEEH_OT_kythera_remove_outlines,
    JIDEEH_OT_kythera_clear_cache,
    JIDEEH_OT_kythera_select_unconverted,
    JIDEEH_OT_kythera_purge_old,
    JIDEEH_OT_kythera_fix_colorspace,
    JIDEEH_OT_kythera_add_light_panel,
    JIDEEH_OT_kythera_remove_light_panel,
    JIDEEH_OT_kythera_pose_light_panel,
    JIDEEH_OT_kythera_check_update,
    JIDEEH_OT_kythera_install_update,
    JIDEEH_OT_kythera_reload_addon,
    JIDEEH_OT_kythera_open_releases,
    KytheraShaderPreferences,
    JIDEEH_PT_kythera_shader,
)


def _kysh_poll_sun(self, obj):
    return obj.type == 'LIGHT'


def register():
    bpy.types.Scene.kythera_shader_last_file = StringProperty(
        name="Last Shader File",
        default="",
        subtype='FILE_PATH',
    )
    bpy.types.Scene.kythera_shader_use_cache = BoolProperty(
        name="Cache",
        default=True,
    )
    bpy.types.Scene.kythera_shader_show_menu = BoolProperty(
        name="Kythera Shader",
        default=True,
    )
    bpy.types.Scene.kythera_shader_show_tools = BoolProperty(
        name="Tools",
        default=False,
    )
    bpy.types.Scene.kythera_shader_show_light = BoolProperty(
        name="Light",
        default=True,
    )
    bpy.types.Scene.kythera_sun = PointerProperty(
        name="Kythera Sun",
        type=bpy.types.Object,
        poll=_kysh_poll_sun,
        description="Sun lamp that drives the toon shading and the face shadow direction",
    )
    bpy.types.Scene.kythera_shader_show_update = BoolProperty(
        name="Updates",
        default=False,
    )
    bpy.types.Scene.kythera_shader_show_outlines = BoolProperty(
        name="Outlines",
        default=True,
    )
    for cls in _KYSH_CLASSES:
        bpy.utils.register_class(cls)
    #delay it so prefs r loaded b4 we read em
    bpy.app.timers.register(_kysh_startup_check, first_interval=3.0, persistent=False)


def unregister():
    if bpy.app.timers.is_registered(_kysh_startup_check):
        bpy.app.timers.unregister(_kysh_startup_check)
    if bpy.app.timers.is_registered(_kysh_redraw_while_busy):
        bpy.app.timers.unregister(_kysh_redraw_while_busy)
    for cls in reversed(_KYSH_CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.kythera_shader_show_outlines
    del bpy.types.Scene.kythera_shader_show_update
    del bpy.types.Scene.kythera_sun
    del bpy.types.Scene.kythera_shader_show_light
    del bpy.types.Scene.kythera_shader_show_tools
    del bpy.types.Scene.kythera_shader_show_menu
    del bpy.types.Scene.kythera_shader_use_cache
    del bpy.types.Scene.kythera_shader_last_file


if __name__ == "__main__":
    register()