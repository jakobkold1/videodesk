#!/usr/bin/env python3
"""Build a self-contained, zero-Terminal, zero-Homebrew macOS arm64 Release zip for Video Desk.

Outputs: dist/VideoDesk-macOS-arm64.zip containing:
  Video Desk/
    .instructions/       (rules, policies, Python runtime, MCP server, relocated bin/ & lib/, Danish Whisper model)
    Indbakke/            (OENSKER_EKSEMPEL.md)
    Opsæt Video Desk.app (native SwiftUI one-click Claude MCP installer — zero Terminal)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = REPO_ROOT / "dist"
STAGE_ROOT = DIST_DIR / "stage" / "Video Desk"
APP_NAME = "Opsæt Video Desk.app"
ZIP_NAME = "VideoDesk-macOS-arm64.zip"

MODEL_FILENAME = "ggml-large-v3-turbo-q5_0.bin"
MODEL_SEARCH = [
    Path.home() / "Library" / "Application Support" / "VideoDesk" / "models" / MODEL_FILENAME,
    REPO_ROOT / ".instructions" / "models" / MODEL_FILENAME,
]
PYTHON_SEARCH = [
    Path.home() / ".local" / "share" / "uv" / "python" / "cpython-3.12-macos-aarch64-none",
    Path.home() / ".local" / "share" / "uv" / "python" / "cpython-3.12.16-macos-aarch64-none",
]


def run(cmd: list[str], *, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr}\n{proc.stdout}")
    return proc.stdout


def otool_deps(path: Path) -> list[str]:
    out = run(["/usr/bin/otool", "-L", str(path)])
    deps: list[str] = []
    for line in out.splitlines()[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        dep = stripped.split(" ", 1)[0]
        deps.append(dep)
    return deps


def resolve_non_system_dep(dep: str, source_binary: Path) -> Path | None:
    if dep.startswith("/usr/lib/") or dep.startswith("/System/Library/"):
        return None
    if dep.startswith("/opt/homebrew/") or dep.startswith("/usr/local/"):
        p = Path(dep)
        return p.resolve() if p.exists() else None
    if dep.startswith("@rpath/") or dep.startswith("@loader_path/"):
        name = dep.split("/", 1)[1]
        search = [
            source_binary.parent / name,
            source_binary.parent.parent / "lib" / name,
            Path("/opt/homebrew/opt/whisper.cpp/lib") / name,
            Path("/opt/homebrew/opt/whisper-cpp/lib") / name,
            Path("/opt/homebrew/opt/ggml/lib") / name,
            Path("/opt/homebrew/lib") / name,
        ]
        for cand in search:
            if cand.exists():
                return cand.resolve()
    return None


def relocate_binaries(bin_dir: Path, lib_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)

    entry_bins = {
        "ffmpeg": Path("/opt/homebrew/bin/ffmpeg").resolve(),
        "ffprobe": Path("/opt/homebrew/bin/ffprobe").resolve(),
        "whisper-cli": Path("/opt/homebrew/bin/whisper-cli").resolve(),
    }
    for name, src in entry_bins.items():
        if not src.is_file():
            raise FileNotFoundError(f"Required Homebrew binary missing: {src}")

    # Collect all transitive dylibs + GGML backend plugins
    dylib_map: dict[str, Path] = {}  # basename -> resolved source path
    queue: list[Path] = list(entry_bins.values())
    ggml_lib_dir = Path("/opt/homebrew/opt/ggml/lib")
    if ggml_lib_dir.is_dir():
        for p in sorted(ggml_lib_dir.glob("*.dylib")):
            if not p.is_symlink():
                res = p.resolve()
                dylib_map[res.name] = res
                queue.append(res)

    visited: set[Path] = set()
    # Track original dep string -> canonical bundled basename (handles symlinks like libfoo.1.dylib -> libfoo.1.2.3.dylib)
    dep_to_bundled_name: dict[str, str] = {}

    while queue:
        cur = queue.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for dep in otool_deps(cur):
            resolved = resolve_non_system_dep(dep, cur)
            if resolved is None:
                continue
            bundled_name = Path(dep).name
            dep_to_bundled_name[dep] = bundled_name
            if bundled_name not in dylib_map:
                dylib_map[bundled_name] = resolved
            if resolved not in visited:
                queue.append(resolved)

    # Copy binaries and dylibs cleanly as writable copies
    copied_bins: list[Path] = []
    for name, src in entry_bins.items():
        dst = bin_dir / name
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        copied_bins.append(dst)

    copied_libs: list[Path] = []
    for bundled_name, src in sorted(dylib_map.items()):
        dst = lib_dir / bundled_name
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        copied_libs.append(dst)

    # Rewrite install names & rpaths on every dylib
    for lib_path in copied_libs:
        run(["/usr/bin/install_name_tool", "-id", f"@rpath/{lib_path.name}", str(lib_path)])
        for dep in otool_deps(lib_path):
            if dep in dep_to_bundled_name:
                new_ref = f"@rpath/{dep_to_bundled_name[dep]}"
                if dep != new_ref:
                    run(["/usr/bin/install_name_tool", "-change", dep, new_ref, str(lib_path)])
            elif dep.startswith("/opt/homebrew/") or dep.startswith("/usr/local/"):
                new_ref = f"@rpath/{Path(dep).name}"
                run(["/usr/bin/install_name_tool", "-change", dep, new_ref, str(lib_path)])
        # Ensure @loader_path is in rpath (ignore error if already present)
        subprocess.run(["/usr/bin/install_name_tool", "-add_rpath", "@loader_path", str(lib_path)], capture_output=True)

    # Rewrite install names & rpaths on every executable
    for bin_path in copied_bins:
        for dep in otool_deps(bin_path):
            if dep in dep_to_bundled_name:
                new_ref = f"@rpath/{dep_to_bundled_name[dep]}"
                if dep != new_ref:
                    run(["/usr/bin/install_name_tool", "-change", dep, new_ref, str(bin_path)])
            elif dep.startswith("/opt/homebrew/") or dep.startswith("/usr/local/"):
                new_ref = f"@rpath/{Path(dep).name}"
                run(["/usr/bin/install_name_tool", "-change", dep, new_ref, str(bin_path)])
        subprocess.run(["/usr/bin/install_name_tool", "-add_rpath", "@executable_path/../lib", str(bin_path)], capture_output=True)

    # Ad-hoc codesign all modified Mach-O binaries & dylibs (mandatory on Apple Silicon)
    for target in copied_libs + copied_bins:
        run(["/usr/bin/codesign", "--force", "--sign", "-", str(target)])

    # HARD GATE: Verify ZERO /opt/homebrew or /usr/local references remain anywhere!
    leaks: list[str] = []
    for target in copied_libs + copied_bins:
        for dep in otool_deps(target):
            if "/opt/homebrew" in dep or "/usr/local" in dep:
                leaks.append(f"{target.name} -> {dep}")
    if leaks:
        raise RuntimeError("Relocation leak detected (Homebrew/local path remained):\n  " + "\n  ".join(leaks))

    print(f"Relocated {len(copied_bins)} binaries + {len(copied_libs)} dylibs (0 Homebrew leaks verified).")


def bundle_standalone_python(dest_dir: Path) -> None:
    src = next((p.resolve() for p in PYTHON_SEARCH if p.exists()), None)
    if not src:
        raise FileNotFoundError("Standalone relocatable Python 3.12 not found under ~/.local/share/uv/python/")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(src, dest_dir, symlinks=True)

    # Strip heavy unused stdlib test/GUI suites so zip stays lean
    py_lib = dest_dir / "lib" / "python3.12"
    for trim in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "lib2to3"):
        t = py_lib / trim
        if t.exists():
            shutil.rmtree(t)
    for pycache in dest_dir.rglob("__pycache__"):
        shutil.rmtree(pycache, ignore_errors=True)
    # Remove any static libs or tcl/tk
    for extra in (dest_dir / "lib" / "libtcl8.6.dylib", dest_dir / "lib" / "libtk8.6.dylib"):
        if extra.exists():
            extra.unlink()
    print(f"Bundled stripped standalone Python 3.12 into {dest_dir}")


def build_setup_app(stage_root: Path) -> Path:
    app_dir = stage_root / APP_NAME
    macos_dir = app_dir / "Contents" / "MacOS"
    res_dir = app_dir / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    swift_src = REPO_ROOT / "setup-app" / "SetupVideoDesk.swift"
    bin_out = macos_dir / "VideoDeskSetup"
    run(
        [
            "/usr/bin/swiftc",
            "-O",
            "-parse-as-library",
            "-target",
            "arm64-apple-macos14.0",
            str(swift_src),
            "-o",
            str(bin_out),
        ]
    )
    plist = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>dk.videodesk.setup</string>
  <key>CFBundleName</key><string>Opsæt Video Desk</string>
  <key>CFBundleDisplayName</key><string>Opsæt Video Desk</string>
  <key>CFBundleExecutable</key><string>VideoDeskSetup</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.2.0</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
"""
    (app_dir / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")
    run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app_dir)])
    print(f"Built native arm64 setup app: {app_dir}")
    return app_dir


def smoke_test_stage(stage_root: Path) -> None:
    inst = stage_root / ".instructions"
    py = inst / "python" / "bin" / "python3.12"
    cli = inst / "cli.py"
    # Clean minimal env with ZERO /opt/homebrew in PATH!
    clean_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
    }
    out = run([str(py), "-I", str(cli), "doctor"], env=clean_env)
    doc = json.loads(out)
    assert doc["ok"], f"doctor ok=False: {doc}"
    assert doc["danish_asr_ready"], f"danish_asr_ready=False: {doc}"
    assert doc["bundled_zero_homebrew"], f"bundled_zero_homebrew=False: {doc}"
    assert str(inst / "bin" / "ffmpeg") == doc["binaries"]["ffmpeg"], doc
    assert str(inst / "bin" / "whisper-cli") == doc["binaries"]["whisper_cli"], doc
    assert str(inst / "models" / MODEL_FILENAME) == doc["whisper_model_danish"], doc

    # Actually execute bundled ffmpeg, ffprobe, and whisper-cli in zero-Homebrew env
    run([str(inst / "bin" / "ffmpeg"), "-version"], env=clean_env)
    run([str(inst / "bin" / "ffprobe"), "-version"], env=clean_env)
    run([str(inst / "bin" / "whisper-cli"), "--help"], env={**clean_env, "GGML_BACKEND_SEARCH_PATH": str(inst / "lib")})
    print("Isolated zero-Homebrew smoke test PASSED (ffmpeg, ffprobe, whisper-cli, Python 3.12, Danish model).")


def main() -> int:
    if STAGE_ROOT.parent.exists():
        subprocess.run(["/bin/chmod", "-R", "u+w", str(STAGE_ROOT.parent)], capture_output=True)
        shutil.rmtree(STAGE_ROOT.parent)
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    STAGE_ROOT.mkdir(parents=True, exist_ok=True)

    # Copy core files
    shutil.copytree(REPO_ROOT / ".instructions", STAGE_ROOT / ".instructions", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "bin", "lib", "models", "python"))
    shutil.copytree(REPO_ROOT / "Indbakke", STAGE_ROOT / "Indbakke")
    shutil.copyfile(REPO_ROOT / "README.md", STAGE_ROOT / "LÆS_MIG.md")
    shutil.copyfile(REPO_ROOT / "CLAUDE.md", STAGE_ROOT / "CLAUDE.md")

    inst_stage = STAGE_ROOT / ".instructions"
    relocate_binaries(inst_stage / "bin", inst_stage / "lib")
    bundle_standalone_python(inst_stage / "python")

    # Bundle Danish-capable multilingual Whisper model
    model_src = next((p for p in MODEL_SEARCH if p.is_file()), None)
    if not model_src:
        raise FileNotFoundError(f"Danish Whisper model {MODEL_FILENAME} not found in {MODEL_SEARCH}")
    (inst_stage / "models").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(model_src, inst_stage / "models" / MODEL_FILENAME)
    print(f"Bundled Danish Whisper model: {model_src.name} ({model_src.stat().st_size / 1e6:.1f} MB)")

    build_setup_app(STAGE_ROOT)
    smoke_test_stage(STAGE_ROOT)

    # Create macOS-native zip preserving UTF-8 Danish names & executable bits
    zip_path = DIST_DIR / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()
    run(["/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(STAGE_ROOT), str(zip_path)])
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"Built Release archive: {zip_path} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
