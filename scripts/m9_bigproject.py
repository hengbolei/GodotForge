"""M9 G9-2 / A9-2: a deterministic sample Godot project with 1000+ resources, for measuring the project index.

Layout (counts with --scale 1):
- 300 scripts (res://scripts/<group>/s<i>.gd); each preloads one scene and one resource
- 400 scenes (res://scenes/<group>/n<i>.tscn); each has a script and instances up to 3 earlier scenes (by uid or path)
  and uses 2 resources; a few have broken references
- 400 .tres resources referencing one texture each
- 300 small PNG textures (with .import files, as Godot writes them)
- a few large binary files (audio-like, 1-4 MB) that the scanner must hash
Total about 1700 files under res:// (not counting .import files).

Usage: python m9_bigproject.py <dir> [--scale N]"""

from __future__ import annotations

import argparse
import random
import struct
import zlib
from pathlib import Path


def png(seed: int) -> bytes:
    w = h = 8
    rows = b"".join(b"\x00" + bytes(((seed * 37 + x * 11 + y * 7) % 256 for x in range(w * 3))) for y in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", type=Path)
    ap.add_argument("--scale", type=int, default=1)
    a = ap.parse_args()
    rnd = random.Random(9)
    root: Path = a.dir
    n_tex, n_res, n_scene, n_script = 300 * a.scale, 400 * a.scale, 400 * a.scale, 300 * a.scale

    def put(rel: str, data) -> None:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8", newline="\n")
        else:
            p.write_bytes(data)

    put("project.godot", "config_version=5\n\n[application]\n\nconfig/name=\"GodotForge Big Sample\"\n"
        "run/main_scene=\"res://scenes/g0/n0.tscn\"\nconfig/features=PackedStringArray(\"4.7\")\n")
    tex = [f"res://art/g{i % 15}/t{i}.png" for i in range(n_tex)]
    for i, t in enumerate(tex):
        put(t[6:], png(i))
    res = [f"res://data/g{i % 20}/r{i}.tres" for i in range(n_res)]
    for i, r in enumerate(res):
        put(r[6:], f'[gd_resource type="StyleBoxTexture" load_steps=2 format=3 uid="uid://bigres{i}"]\n\n'
                   f'[ext_resource type="Texture2D" path="{tex[i % n_tex]}" id="1"]\n\n[resource]\ntexture = ExtResource("1")\n')
    scenes = [f"res://scenes/g{i % 25}/n{i}.tscn" for i in range(n_scene)]
    scripts = [f"res://scripts/g{i % 20}/s{i}.gd" for i in range(n_script)]
    for i, s in enumerate(scenes):
        ext = [("Script", scripts[i % n_script], None)]
        for k in range(rnd.randint(0, 3) if i else 0):
            j = rnd.randrange(i)
            ext.append(("PackedScene", scenes[j], f"uid://bigscn{j}" if k % 2 else None))
        for _ in range(2):
            ext.append(("Resource", res[rnd.randrange(n_res)], None))
        if i % 97 == 5:
            ext.append(("Texture2D", f"res://art/missing/gone{i}.png", None))
        lines = [f'[gd_scene load_steps={len(ext) + 1} format=3 uid="uid://bigscn{i}"]', ""]
        for n, (typ, path, uid) in enumerate(ext, 1):
            u = f' uid="{uid}"' if uid else ""
            lines.append(f'[ext_resource type="{typ}"{u} path="{path}" id="{n}"]')
        lines += ["", f'[node name="N{i}" type="Node2D"]', 'script = ExtResource("1")']
        for n, (typ, _, _) in enumerate(ext, 1):
            if typ == "PackedScene":
                lines += ["", f'[node name="Child{n}" parent="." instance=ExtResource("{n}")]']
        put(s[6:], "\n".join(lines) + "\n")
    for i, s in enumerate(scripts):
        put(s[6:], f'extends Node2D\nclass_name Big{i}\n\nconst SCENE := preload("{scenes[(i * 7) % n_scene]}")\n'
                   f'var style = load("{res[(i * 3) % n_res]}")\n@export var speed := {i}\nsignal done\n\n'
                   f'func _ready() -> void:\n\tadd_child(SCENE.instantiate())\n\n'
                   f'func step(delta: float) -> void:\n\tposition.x += speed * delta\n\tif position.x > 1000:\n\t\tdone.emit()\n')
    for i in range(4):
        put(f"audio/track{i}.ogg", bytes(rnd.getrandbits(8) for _ in range(1024 * 1024 * (i + 1) // 4)) * 4)
    total = sum(1 for p in root.rglob("*") if p.is_file())
    print(f"{total} files in {root}")


if __name__ == "__main__":
    main()
