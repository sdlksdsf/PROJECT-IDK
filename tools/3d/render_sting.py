#!/usr/bin/env python3
"""
render_sting.py — real Blender (bpy 5.x, Cycles CPU) 3D title sting for vertical video.

Renders an animated, extruded 3D title card with studio lighting into a PNG sequence
that tools/render.py composites into the final 9:16 Short.

Headless-safe: builds the scene through the data API (no operators that need a UI
context), animates the camera with keyframes, renders with Cycles on the CPU and
denoises with the bundled OpenImageDenoise.

Environment: LD_LIBRARY_PATH must point at tools/3d/libstubs (see build_stubs.py).

Examples
  # one frame, to check framing/speed
  python tools/3d/render_sting.py --still --out videos/001/assets/3d/probe

  # 40-frame push-in title sting at 30 fps
  python tools/3d/render_sting.py --frames 40 --fps 30 --out videos/001/assets/3d/title
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--title", default="DOPAMINE")
    p.add_argument("--sub", default="ISN'T PLEASURE")
    p.add_argument("--frames", type=int, default=40)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--still", action="store_true", help="render only frame 1")
    p.add_argument("--samples", type=int, default=24)
    p.add_argument("--res", type=int, nargs=2, default=(1080, 1920))
    p.add_argument("--title-size", type=float, default=0.66)
    p.add_argument("--sub-size", type=float, default=0.36)
    p.add_argument("--cam-dist", type=float, default=10.6)
    p.add_argument("--push", type=float, default=1.25, help="how far the camera dollies in")
    p.add_argument("--orbit", type=float, default=7.0, help="degrees of camera orbit across the shot")
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=7)
    return p.parse_args(argv)


def clear_scene() -> None:
    import bpy
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for block in (bpy.data.meshes, bpy.data.curves, bpy.data.materials,
                  bpy.data.lights, bpy.data.cameras, bpy.data.images):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def make_material(name: str, color, metallic: float, roughness: float,
                  emission=None, emission_strength: float = 0.0):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        for n in mat.node_tree.nodes:
            if n.type == "BSDF_PRINCIPLED":
                bsdf = n
                break
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    if emission is not None:
        key = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
        bsdf.inputs[key].default_value = (*emission, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emission_strength
    return mat


def add_text(body: str, size: float, location, font, material,
             extrude: float = 0.09, bevel: float = 0.012, name: str = "Text",
             align_x: str = "CENTER", space_line: float = 1.0):
    curve = bpy.data.curves.new(name, type="FONT")
    curve.body = body
    curve.font = font
    curve.size = size
    curve.extrude = extrude
    curve.bevel_depth = bevel
    curve.bevel_resolution = 3
    curve.align_x = align_x
    curve.align_y = "CENTER"
    curve.space_line = space_line
    curve.materials.append(material)
    obj = bpy.data.objects.new(name, curve)
    obj.location = location
    # Blender's FONT curves lie in the local XY plane facing +Z, so a camera on -Y
    # sees them edge-on. Rotate 90° about X to stand the type up and face the lens.
    obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def add_area_light(name: str, location, energy: float, size: float, color, target=(0, 0, 0)):
    data = bpy.data.lights.new(name, type="AREA")
    data.energy = energy
    data.size = size
    data.color = color
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)

    # Aim the light at `target` without operators (track-to math by hand).
    from mathutils import Vector
    direction = Vector(target) - Vector(location)
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return obj


def aim(obj, target=(0, 0, 0)) -> None:
    from mathutils import Vector
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def build_scene(a: argparse.Namespace):
    import bpy

    clear_scene()
    sc = bpy.context.scene

    font = None
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            font = bpy.data.fonts.load(path)
            break
    if font is None:
        print("WARNING: no system font found, falling back to Blender builtin", file=sys.stderr)

    # ---- palette: amber/gold metal against a deep teal-black void -------------
    gold = make_material("Gold", (0.88, 0.56, 0.15), metallic=1.0, roughness=0.14)
    teal_glow = make_material("TealGlow", (0.01, 0.06, 0.08), metallic=0.0, roughness=0.5,
                              emission=(0.06, 0.62, 0.85), emission_strength=2.0)

    title = add_text(a.title, a.title_size, (0.0, 0.0, 0.44), font, gold, name="Title")
    sub = add_text(a.sub, a.sub_size, (0.0, 0.0, -0.62), font, teal_glow,
                   extrude=0.05, bevel=0.008, name="Sub")

    # Emissive softbox strips: invisible to camera, but they give the polished metal
    # those long specular streaks that make a render read as expensive instead of flat.
    for nm, loc, rot, sz, col, strength in (
        ("StripWarm", (-5.5, 2.0, 1.2), (math.radians(78), 0, math.radians(-32)), (1.1, 11.0), (1.0, 0.62, 0.22), 26.0),
        ("StripCool", (5.6, 2.4, 0.6), (math.radians(78), 0, math.radians(34)), (1.0, 11.0), (0.20, 0.70, 1.00), 22.0),
        ("StripTop", (0.0, 3.0, 6.0), (0, 0, 0), (7.0, 1.0), (1.0, 0.92, 0.80), 16.0),
    ):
        bpy.ops.mesh.primitive_plane_add(size=1.0, location=loc, rotation=rot)
        strip = bpy.context.object
        strip.name = nm
        strip.scale = (sz[0], sz[1], 1.0)
        emit = make_material(nm + "Mat", (0, 0, 0), metallic=0.0, roughness=1.0,
                             emission=col, emission_strength=strength)
        strip.data.materials.append(emit)
        strip.visible_camera = False
        strip.visible_shadow = False

    # ---- three-point studio lighting ----------------------------------------
    add_area_light("Key", (4.2, -5.0, 4.6), 1500.0, 3.0, (1.0, 0.78, 0.52), (0, 0, 0.2))
    add_area_light("Rim", (-5.0, 2.6, 2.2), 1900.0, 2.2, (0.30, 0.80, 1.00), (0, 0, 0.2))
    add_area_light("Top", (0.0, -1.0, 7.0), 520.0, 6.0, (1.0, 0.95, 0.88), (0, 0, 0))
    add_area_light("Bounce", (0.0, -7.5, -2.4), 300.0, 5.0, (1.0, 0.62, 0.30), (0, 0, -0.6))

    # ---- camera with an animated push-in + orbit -----------------------------
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 62.0
    cam_data.sensor_fit = "AUTO"
    cam = bpy.data.objects.new("Cam", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    sc.camera = cam

    frames = 1 if a.still else max(2, a.frames)
    end = frames - 1

    def place(frame: int) -> None:
        t = frame / end if end else 0.0
        # ease-in-out so the move starts and settles instead of feeling linear
        e = t * t * (3 - 2 * t)
        dist = a.cam_dist - a.push * e
        ang = math.radians(a.orbit) * (e - 0.5)
        # Straight-on, no downward tilt: keeps the extruded type crisp and legible.
        cam.location = (dist * math.sin(ang), -dist * math.cos(ang), 0.06 - 0.05 * e)
        aim(cam, (0.0, 0.0, 0.02))

    place(0)
    cam.keyframe_insert("location", frame=1)
    cam.keyframe_insert("rotation_euler", frame=1)
    place(end)
    cam.keyframe_insert("location", frame=frames)
    cam.keyframe_insert("rotation_euler", frame=frames)

    # ---- render settings -----------------------------------------------------
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = a.samples
    sc.cycles.use_adaptive_sampling = True
    sc.cycles.adaptive_threshold = 0.015
    sc.cycles.use_denoising = True
    try:
        sc.cycles.denoiser = "OPENIMAGEDENOISE"
    except Exception as exc:  # pragma: no cover - depends on build
        print(f"denoiser fallback: {exc}", file=sys.stderr)
    sc.cycles.seed = a.seed
    # Motion blur roughly doubles render time for a move this slow; the push-in reads
    # clean without it, so leave it off unless a shot specifically needs it.
    sc.render.use_motion_blur = False

    sc.render.resolution_x, sc.render.resolution_y = a.res
    sc.render.resolution_percentage = 100
    sc.render.fps = a.fps
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.film_transparent = False
    sc.frame_start, sc.frame_end = 1, frames

    try:
        sc.view_settings.view_transform = "AgX"
        sc.view_settings.look = "AgX - Medium High Contrast"
    except Exception:
        try:
            sc.view_settings.view_transform = "Filmic"
        except Exception:
            pass

    world = bpy.data.worlds.new("World") if sc.world is None else sc.world
    sc.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.004, 0.008, 0.014, 1.0)
        bg.inputs[1].default_value = 1.0

    return sc, title, sub


def main(argv: list[str]) -> int:
    a = parse_args(argv)
    import bpy  # imported here so --help works without the stub env

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    sc, title, sub = build_scene(a)
    print(f"title='{title.data.body}' sub='{sub.data.body}' "
          f"frames={sc.frame_end} res={a.res[0]}x{a.res[1]} samples={a.samples}")

    sc.render.filepath = str(out / "frame_")
    sc.render.use_file_extension = True

    if a.still:
        sc.frame_set(1)
        sc.render.filepath = str(out / "still.png")
        bpy.ops.render.render(write_still=True)
        print(f"wrote {out/'still.png'}")
        return 0

    bpy.ops.render.render(animation=True)
    print(f"wrote frames to {out}")
    return 0


if __name__ == "__main__":
    import bpy  # noqa: F401  (fails loudly here if the stub env is wrong)
    sys.exit(main(sys.argv[1:]))
