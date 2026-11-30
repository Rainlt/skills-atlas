"""Inspect a .blend opened in a fresh Blender process. Does not save the scene."""
import argparse
import json
import sys
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


def inspect(args):
    scene = bpy.context.scene
    if not bpy.data.filepath:
        raise ValueError("Open the saved .blend before running this check")
    objects = list(scene.objects)
    issues = []
    if args.collection:
        group = bpy.data.collections.get(args.collection)
        if group is None:
            raise ValueError(f"Unknown collection: {args.collection}")
        objects = [obj for obj in group.all_objects if obj.name in scene.objects]
    model = [obj for obj in objects if obj.type in {"MESH", "CURVE", "SURFACE", "FONT", "META"}]
    if not model:
        issues.append("No mesh, text, surface, metaball or curve found in scope")
    missing = [name for name in args.require if name not in {obj.name for obj in objects}]
    if missing:
        issues.append(f"Required objects missing: {missing}")
    camera = scene.camera
    bounds = None
    if args.check_frame:
        if not camera or camera.data.type not in {"PERSP", "ORTHO"}:
            issues.append("Frame check needs a perspective or orthographic camera")
        else:
            deps = bpy.context.evaluated_depsgraph_get()
            projected = []
            for obj in model:
                ev = obj.evaluated_get(deps)
                if obj.hide_render or ev.bound_box is None:
                    continue
                if obj.type == "MESH":
                    points = [Vector(corner) for corner in ev.bound_box]
                else:
                    # Blender 4.5 can include a curve's unscaled control-point
                    # radius in bound_box. Frame the visible, tessellated surface.
                    mesh = ev.to_mesh()
                    try:
                        points = [v.co.copy() for v in mesh.vertices] if mesh else []
                    finally:
                        ev.to_mesh_clear()
                projected.extend(world_to_camera_view(scene, camera, ev.matrix_world @ p) for p in points)
            if projected:
                bounds = [round(op(v[i] for v in projected), 5) for i, op in
                          [(0, min), (1, min), (0, max), (1, max)]]
                if min(v.z for v in projected) < camera.data.clip_start or max(v.z for v in projected) > camera.data.clip_end:
                    issues.append("Model bounds cross camera depth range")
                if min(bounds[:2]) < 0 or max(bounds[2:]) > 1:
                    issues.append("Model bounding boxes extend outside the camera frame")
            else:
                issues.append("No renderable model bounds found")
    materials = {slot.material.name for obj in model for slot in obj.material_slots if slot.material}
    result = dict(file=Path(bpy.data.filepath).name, blender=bpy.app.version_string,
                  collection=args.collection, model_objects=len(model),
                  meshes=sum(obj.type == "MESH" for obj in model),
                  materials=sorted(materials), camera=camera.name if camera else None,
                  camera_bounds_xyxy=bounds, issues=issues)
    data = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(data + "\n", encoding="utf-8")
    print(data)
    if issues:
        raise RuntimeError("Scene check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--collection", help="Use the model's collection to exclude staging")
    parser.add_argument("--require", action="append", default=[], help="Exact object name; repeatable")
    parser.add_argument("--check-frame", action="store_true")
    parser.add_argument("--report")
    inspect(parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else []))
