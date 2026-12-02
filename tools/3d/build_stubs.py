#!/usr/bin/env python3
"""
build_stubs.py — make the headless `bpy` (Blender-as-a-Python-module) wheel loadable
inside a sandbox that has no X11/GL runtime and no root.

Three problems, three fixes:

1. ABSENT SONAMES. `bpy/__init__.so` declares DT_NEEDED entries for libraries that do
   not exist here (libXrender.so.1, libXi.so.6, libxkbcommon.so.0, ...). We emit a stub
   shared object for each *absent* soname so the loader's dependency walk succeeds.

   We never stub a soname that exists anywhere reachable — not on the host and not in
   bpy's own `lib/` directory. Stubbing libexpat.so.1 or libtbb.so.12 would shadow the
   real thing and break Python (or Cycles) entirely.

2. MISSING SYMBOLS. Blender's bundled objects import symbols (glXGetProcAddress,
   xkb_state_update_mask, ...) from those absent libraries. For each stub we take the
   undefined symbols of every object that NEEDS it, subtract everything already defined
   by a reachable library, and define only the remainder as no-ops.

3. SYMBOL VERSIONING. References like `xkb_state_update_mask@V_0.5.0` are NOT satisfied
   by an unversioned definition. We read the required version from the ELF version
   tables and emit a matching linker version script.

No global LD_PRELOAD is used, so nothing in the interpreter can be shadowed. Every
stubbed entry point is a no-op returning 0 — safe because we render with Cycles on the
CPU: no GL context is ever created, so they are linked but never called.

Run:  .venv/bin/python tools/3d/build_stubs.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STUB_DIR = Path(__file__).resolve().parent / "libstubs"
STUB_DIR.mkdir(parents=True, exist_ok=True)
BPY_LIB = ROOT / ".venv/lib/python3.11/site-packages/bpy/lib"

# Sonames the loader may ask for. Only genuinely-absent ones get a stub.
CANDIDATE_SONAMES = [
    "libXrender.so.1", "libXi.so.6", "libSM.so.6", "libICE.so.6", "libGL.so.1",
    "libEGL.so.1", "libXxf86vm.so.1", "libXinerama.so.1", "libXrandr.so.2",
    "libXcursor.so.1", "libXfixes.so.3", "libGLU.so.1", "libxkbcommon.so.0",
    "libxkbcommon-x11.so.0", "libwayland-client.so.0", "libwayland-cursor.so.0",
    "libwayland-egl.so.1", "libdecor-0.so.0", "libdbus-1.so.3", "libxcb.so.1",
    "libX11-xcb.so.1", "libgudev-1.0.so.0", "libinput.so.10", "libts.so.0",
    "libxshmfence.so.1", "libdrm.so.2", "libgbm.so.1", "libgssapi_krb5.so.2",
]

SONAME_RE = re.compile(r"^lib[A-Za-z0-9_+.\-]*\.so\.[0-9]+$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# "  123: 0000...  0 FUNC GLOBAL DEFAULT UND symbol_name@VERSION"
DYN_UND_RE = re.compile(r"UND\s+([A-Za-z_][A-Za-z0-9_]*)(?:@([A-Za-z0-9_.]+))?(?:\s|$)")

HOST_LIBDIRS = ["/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/usr/lib", "/lib"]


def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def bpy_tree() -> list[Path]:
    base = ROOT / ".venv/lib/python3.11/site-packages/bpy"
    files = [p for p in base.rglob("*.so*") if p.is_file()]
    init = base / "__init__.so"
    if init.exists():
        files.append(init)
    return files


def elf_needs(path: Path) -> list[str]:
    return [m.group(1) for m in re.finditer(
        r"\(NEEDED\).*?\[(lib[^]]+\.so[^\]]*)\]", run(["readelf", "-d", str(path)]))]


def dyn_undefined(path: Path) -> dict[str, str | None]:
    """symbol -> required version (None when unversioned)."""
    out = run(["readelf", "-W", "--dyn-syms", str(path)])
    found: dict[str, str | None] = {}
    for line in out.splitlines():
        if " UND " not in line.replace("\t", " "):
            continue
        m = DYN_UND_RE.search(line)
        if m:
            name, ver = m.group(1), m.group(2)
            if name not in found or (found[name] is None and ver):
                found[name] = ver
    return found


def defined_symbols(paths: list[Path]) -> set[str]:
    syms: set[str] = set()
    for p in paths:
        for line in run(["nm", "-D", "--defined-only", str(p)]).splitlines():
            parts = line.split()
            if len(parts) >= 3:
                syms.add(parts[-1].split("@")[0])
    return syms


def available_sonames() -> set[str]:
    names = set()
    for d in HOST_LIBDIRS + [str(BPY_LIB)]:
        p = Path(d)
        if p.is_dir():
            for f in p.glob("*.so*"):
                if f.is_file():
                    names.add(f.name)
    return names


def compile_stub(soname: str, versioned: dict[str, str | None]) -> None:
    body = "\n".join(
        f"long {name}(void) {{ return 0; }}" for name in versioned if IDENT_RE.match(name)
    ) or "void __stub_entry(void) {}"
    src = STUB_DIR / (soname + ".c")
    src.write_text(f"/* no-op stub for absent soname {soname} */\n{body}\n", encoding="utf-8")

    cmd = ["gcc", "-shared", "-fPIC", "-O0", "-o", str(STUB_DIR / soname), str(src)]

    versions: dict[str, list[str]] = {}
    for name, ver in versioned.items():
        if ver and IDENT_RE.match(name):
            versions.setdefault(ver, []).append(name)
    if versions:
        script = STUB_DIR / (soname + ".map")
        # GNU ld: symbols inside global:/local: are separated by ";" (commas are a
        # syntax error), and nodes are NOT wrapped in `VERSION { ... }`.
        blocks = [f'{ver} {{ global: {"; ".join(sorted(names))}; }};'
                  for ver, names in sorted(versions.items())]
        # NOTE: GNU ld wants bare version nodes, NOT wrapped in `VERSION { ... }`.
        script.write_text("\n".join(blocks) + "\n", encoding="utf-8")
        cmd += [f"-Wl,--version-script={script}"]

    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"stub {soname} failed: {r.stderr[-800:]}")


def main() -> int:
    for p in STUB_DIR.glob("*"):
        if p.is_file():
            p.unlink()

    print("[1/4] scanning bpy ELF tree ...")
    tree = bpy_tree()
    und: dict[Path, dict[str, str | None]] = {p: dyn_undefined(p) for p in tree}

    needs: dict[str, set[Path]] = {}
    for p in tree:
        for soname in elf_needs(p):
            needs.setdefault(soname, set()).add(p)

    present = available_sonames()
    targets = sorted(s for s in set(needs) | set(CANDIDATE_SONAMES)
                     if SONAME_RE.match(s) and s not in present)
    print(f"      {len(tree)} objects | {len(targets)} absent sonames")

    print("[2/4] indexing symbols already defined by reachable libraries ...")
    libs = [Path(d) / n for d in HOST_LIBDIRS + [str(BPY_LIB)] for n in present
            if (Path(d) / n).exists()]
    have = defined_symbols(libs)
    print(f"      {len(libs)} libraries, {len(have)} defined symbols")

    print("[3/4] writing stubs ...")
    for soname in targets:
        gap: dict[str, str | None] = {}
        for p in needs.get(soname, ()):
            for name, ver in und[p].items():
                if name not in have:
                    gap[name] = ver
        compile_stub(soname, gap)
        print(f"      {soname:<24} {len(gap):>5} symbols")

    print("[4/4] done. Export before importing bpy:")
    print(f"      export LD_LIBRARY_PATH={STUB_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
