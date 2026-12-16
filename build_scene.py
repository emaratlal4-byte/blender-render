"""Build a hair-system test scene from scratch and render it with Cycles CPU.

Run inside Blender:
    blender -b --factory-startup --python build_scene.py -- \
        --samples 64 --res 1080x1920 --hair 60000 --children 8 --outdir out

The scene is generated here so the repo needs no .blend of anyone's project.
Prints a SMOKE_RESULT json line with wall-clock render seconds and peak RSS.
"""

import json
import os
import platform
import resource
import sys
import time

import bpy


def parse_args():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []

    def get(name, default=None):
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return default

    return {
        "samples": int(get("--samples", "64")),
        "res": get("--res", "1080x1920"),
        "hair": int(get("--hair", "60000")),
        "children": int(get("--children", "8")),
        "hair_length": float(get("--hair-length", "0.55")),
        "outdir": get("--outdir", "out"),
        "frame": int(get("--frame", "1")),
    }


def machine_info():
    info = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "blender": bpy.app.version_string,
        "cpu_count_logical": os.cpu_count(),
        "cpu_model": "unknown",
        "mem_total_mb": None,
    }
    try:
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    info["cpu_model"] = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    info["mem_total_mb"] = round(int(line.split()[1]) / 1024.0)
                    break
    except OSError:
        pass
    return info


def peak_rss_mb():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0)


def make_material(name, color, roughness=0.4, spec=0.3):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = roughness
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = spec
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = spec
    return mat


def build_scene(args):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    # --- emitter: a head-sized sphere, hair only on the scalp vertex group ---
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=128, ring_count=64, radius=1.0, location=(0.0, 0.0, 0.0)
    )
    head = bpy.context.active_object
    head.name = "HairEmitter"
    bpy.ops.object.shade_smooth()

    scalp = head.vertex_groups.new(name="scalp")
    # hair over the whole crown and back; the face patch at the front stays bare
    scalp.add(
        [
            v.index
            for v in head.data.vertices
            if v.co.z > -0.15 and not (v.co.y < -0.55 and v.co.z < 0.30)
        ],
        1.0,
        "REPLACE",
    )

    head.data.materials.append(make_material("scalp", (0.07, 0.045, 0.030), 0.55, 0.15))

    sub = head.modifiers.new("Subdiv", "SUBSURF")
    sub.levels = 1
    sub.render_levels = 2

    # --- particle hair: parents x rendered children = the strand load ---
    head.modifiers.new("Hair", "PARTICLE_SYSTEM")
    psys = head.particle_systems[-1]
    psys.seed = 7
    psys.vertex_group_density = "scalp"
    ps = psys.settings
    ps.name = "HairSystem"
    ps.type = "HAIR"
    ps.count = args["hair"]
    ps.emit_from = "FACE"
    ps.use_emit_random = True
    ps.normal_factor = 0.50
    ps.factor_random = 0.30
    ps.object_align_factor = (0.0, 0.20, -0.35)
    ps.hair_step = 5
    ps.render_step = 6
    ps.display_step = 3
    ps.use_advanced_hair = True
    ps.hair_length = args["hair_length"]
    ps.child_type = "INTERPOLATED"
    ps.child_percent = 10
    ps.rendered_child_count = args["children"]
    for attr, val in (
        ("clump_factor", 0.20),
        ("clump_shape", 0.2),
        ("roughness_1", 0.004),
        ("roughness_1_size", 1.0),
        ("roughness_endpoint", 0.02),
        ("roughness_end_shape", 1.5),
        ("child_length", 0.9),
        ("child_length_threshold", 0.2),
        ("radius_scale", 0.020),
        ("use_close_tip", True),
    ):
        if hasattr(ps, attr):
            try:
                setattr(ps, attr, val)
            except (AttributeError, TypeError):
                pass

    hair_mat = make_material("hair", (0.10, 0.055, 0.030), 0.48, 0.12)
    if hasattr(ps, "material_slot") and len(head.material_slots) >= 1:
        head.data.materials.append(hair_mat)
        ps.material_slot = "hair"

    # --- floor ---
    bpy.ops.mesh.primitive_plane_add(size=40, location=(0.0, 0.0, -1.60))
    floor = bpy.context.active_object
    floor.name = "Floor"
    floor.data.materials.append(make_material("floor", (0.05, 0.048, 0.046), 0.8, 0.1))

    # --- lights ---
    def area_light(name, loc, size, energy, color=(1.0, 1.0, 1.0)):
        data = bpy.data.lights.new(name, "AREA")
        data.shape = "SQUARE"
        data.size = size
        data.energy = energy
        data.color = color
        obj = bpy.data.objects.new(name, data)
        obj.location = loc
        scene.collection.objects.link(obj)
        target = bpy.data.objects.new(name + "_target", None)
        target.location = (0.0, 0.0, 0.1)
        scene.collection.objects.link(target)
        con = obj.constraints.new("TRACK_TO")
        con.target = target
        con.track_axis = "TRACK_NEGATIVE_Z"
        con.up_axis = "UP_Y"
        return obj

    area_light("key", (-2.6, -3.0, 3.2), 3.0, 1600.0, (1.0, 0.96, 0.90))
    area_light("fill", (3.2, -2.0, 1.2), 4.0, 500.0, (0.90, 0.94, 1.0))
    area_light("rim", (0.6, 3.4, 2.4), 2.5, 1300.0, (1.0, 1.0, 1.0))

    world = bpy.data.worlds.new("World")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.055, 0.060, 0.070, 1.0)
    bg.inputs["Strength"].default_value = 1.0
    scene.world = world

    # --- camera: portrait framing, distance solved so the subject fits ---
    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = 60.0
    cam_data.sensor_fit = "VERTICAL"
    cam = bpy.data.objects.new("Camera", cam_data)
    cam.location = (0.0, -12.5, 0.70)
    scene.collection.objects.link(cam)
    target = bpy.data.objects.new("cam_target", None)
    target.location = (0.0, 0.0, 0.10)
    scene.collection.objects.link(target)
    con = cam.constraints.new("TRACK_TO")
    con.target = target
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"
    scene.camera = cam

    # --- render settings ---
    w, h = (int(x) for x in args["res"].lower().split("x"))
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = args["samples"]
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.01
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
    except TypeError:
        pass
    scene.cycles.max_bounces = 6
    scene.cycles.diffuse_bounces = 3
    scene.cycles.glossy_bounces = 3
    scene.cycles.transmission_bounces = 4
    scene.cycles.transparent_max_bounces = 8
    scene.cycles.sample_clamp_indirect = 8.0
    scene.cycles.use_light_tree = True
    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.compression = 15
    scene.render.filepath = os.path.join(args["outdir"], "frame_%04d.png" % args["frame"])
    scene.render.film_transparent = False
    scene.render.use_persistent_data = False

    # --- solve the camera distance so head + hair fit the frame with a margin ---
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    pad = args["hair_length"] * 1.25
    pts = []
    for corner in head.bound_box:
        v = head.matrix_world @ Vector(corner)
        pts.append(
            Vector(
                (
                    v.x + (pad if v.x > 0 else -pad),
                    v.y + (pad if v.y > 0 else -pad),
                    v.z + (pad if v.z > 0 else -pad),
                )
            )
        )
    tgt = Vector((0.0, 0.0, 0.10))
    margin = 0.03
    lo, hi = 3.0, 60.0
    for _ in range(28):
        mid = 0.5 * (lo + hi)
        cam.location = tgt + Vector((0.0, -mid, 0.30))
        bpy.context.view_layer.update()
        fits = True
        for p in pts:
            c = world_to_camera_view(scene, cam, p)
            if not (
                margin <= c.x <= 1.0 - margin
                and margin <= c.y <= 1.0 - margin
                and c.z > 0.0
            ):
                fits = False
                break
        if fits:
            hi = mid
        else:
            lo = mid
    cam.location = tgt + Vector((0.0, -hi, 0.30))
    bpy.context.view_layer.update()
    print("CAMERA_DISTANCE %.2f" % hi, flush=True)

    return scene


def main():
    args = parse_args()
    os.makedirs(args["outdir"], exist_ok=True)
    info = machine_info()
    print("MACHINE", json.dumps(info), flush=True)

    scene = build_scene(args)
    head = bpy.data.objects["HairEmitter"]
    psys = head.particle_systems[-1]

    t0 = time.time()
    bpy.ops.render.render(write_still=True)
    seconds = round(time.time() - t0, 1)

    result = {
        "render_seconds": seconds,
        "peak_rss_mb": peak_rss_mb(),
        "samples": args["samples"],
        "resolution": "%dx%d" % (scene.render.resolution_x, scene.render.resolution_y),
        "hair_parents": psys.settings.count,
        "rendered_children": psys.settings.rendered_child_count,
        "emitter_faces": len(head.data.polygons),
        "output": bpy.path.abspath(scene.render.filepath),
        "engine": scene.render.engine,
        "machine": info,
    }
    print("SMOKE_RESULT " + json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
