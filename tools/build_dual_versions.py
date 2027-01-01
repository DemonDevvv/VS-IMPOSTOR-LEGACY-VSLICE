#!/usr/bin/env python3
"""Build separate FNF V-Slice 0.8.8 and 0.8.9-preview mod packages.

The source tree is never modified. All migration work happens in dist/staging.
"""
from __future__ import annotations
import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
IMAGE_EXTS = (".png", ".xml", ".json", ".txt", ".atlas", ".bin")


def copy_tree(source: Path, destination: Path) -> None:
    shutil.copytree(
        source, destination,
        ignore=shutil.ignore_patterns(".git", ".github", "dist", "__pycache__", ".venv", "node_modules"),
        dirs_exist_ok=True,
    )


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def set_api_version(package: Path, version: str) -> None:
    meta_path = package / "_polymod_meta.json"
    if not meta_path.is_file():
        raise RuntimeError(f"Missing {meta_path.name}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["api_version"] = version
    write_json(meta_path, meta)


def copy_asset_family(image_roots: list[Path], old_asset_path: str, destination_root: Path, preserve_relative: bool = False) -> bool:
    """Copy an asset from the legacy image roots and preserve all sidecars/atlas files."""
    source_base = None
    for image_root in image_roots:
        candidate = image_root / old_asset_path
        if candidate.is_dir() or any(Path(str(candidate) + ext).is_file() for ext in IMAGE_EXTS):
            source_base = candidate
            break
    if source_base is None:
        return False
    copied = False
    destination_base = destination_root / old_asset_path if preserve_relative else destination_root / Path(old_asset_path).name
    destination_base.parent.mkdir(parents=True, exist_ok=True)

    for ext in IMAGE_EXTS:
        candidate = Path(str(source_base) + ext)
        if candidate.is_file():
            shutil.copy2(candidate, Path(str(destination_base) + ext))
            copied = True

    if source_base.is_dir():
        target_dir = destination_base
        shutil.copytree(source_base, target_dir, dirs_exist_ok=True)
        copied = True
    return copied


def migrate_character(package: Path, source_json: Path, report: dict) -> None:
    image_roots = [package / "images", package / "shared" / "images"]
    data = json.loads(source_json.read_text(encoding="utf-8"))
    char_id = source_json.stem
    old_path = data.get("assetPath")
    if not isinstance(old_path, str) or not old_path:
        report["warnings"].append(f"{source_json.relative_to(package)}: missing assetPath")
        return

    char_root = package / "gameplay" / "characters" / char_id
    if not copy_asset_family(image_roots, old_path, char_root):
        report["missing_character_assets"].append({"character": char_id, "assetPath": old_path})
        return

    data["assetPath"] = Path(old_path).name
    for animation in data.get("animations", []):
        extra_path = animation.get("assetPath")
        if isinstance(extra_path, str) and extra_path:
            if copy_asset_family(image_roots, extra_path, char_root):
                animation["assetPath"] = Path(extra_path).name
            else:
                report["warnings"].append(f"{char_id}: unresolved animation assetPath {extra_path}")
    write_json(char_root / f"{char_id}.json", data)

    # Character-specific HScript belongs beside its character in the reorganized layout.
    old_script = package / "scripts" / "characters" / f"{char_id}.hxc"
    if old_script.is_file():
        shutil.copy2(old_script, char_root / old_script.name)
    # New UI freeplay icon location. Preserve the legacy files as well.
    icon_id = data.get("healthIcon", {}).get("id", char_id)
    # 0.8.9 looks for freeplay character icons in ui/freeplay/characters.
    # Resolve icons from either legacy asset root, without relying on a removed variable.
    icon_candidates = []
    for image_root in image_roots:
        icon_candidates.extend([
            image_root / "icons" / f"icon-{icon_id}.png",
            image_root / "freeplay" / "icons" / f"{icon_id}pixel.png",
        ])
    ui_icon = package / "ui" / "freeplay" / "characters" / f"{icon_id}.png"
    for icon_source in icon_candidates:
        if icon_source.is_file():
            ui_icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(icon_source, ui_icon)
            break
    else:
        report["warnings"].append(f"{char_id}: no freeplay icon found for healthIcon id {icon_id}")
    report["characters_migrated"] += 1


def migrate_stage(package: Path, source_json: Path, report: dict) -> None:
    # Stage props are stored under shared/images in the legacy V-Slice layout.
    # Some mods also keep stage resources under images, so search both roots.
    image_roots = [package / "shared" / "images", package / "images"]
    data = json.loads(source_json.read_text(encoding="utf-8"))
    stage_id = source_json.stem
    stage_root = package / "gameplay" / "stages" / stage_id
    stage_assets = stage_root / "assets"
    unresolved = []

    for prop in data.get("props", []):
        old_path = prop.get("assetPath")
        if not isinstance(old_path, str) or not old_path or old_path.startswith("#"):
            continue
        if not copy_asset_family(image_roots, old_path, stage_assets, preserve_relative=True):
            unresolved.append(old_path)
            continue
        prop["assetPath"] = f"assets/{old_path}"
        for animation in prop.get("animations", []):
            extra_path = animation.get("assetPath")
            if isinstance(extra_path, str) and extra_path:
                if copy_asset_family(image_roots, extra_path, stage_assets, preserve_relative=True):
                    animation["assetPath"] = f"assets/{extra_path}"
                else:
                    report["warnings"].append(f"{stage_id}: unresolved animation assetPath {extra_path}")

    if unresolved:
        report["missing_stage_assets"].append({"stage": stage_id, "assetPaths": unresolved})

    write_json(stage_root / f"{stage_id}.json", data)

    old_script = package / "scripts" / "stages" / f"{stage_id}.hxc"
    if old_script.is_file():
        shutil.copy2(old_script, stage_root / old_script.name)
    report["stages_migrated"] += 1


def migrate_089(package: Path) -> dict:
    report = {
        "target_api": "0.8.9",
        "characters_migrated": 0,
        "stages_migrated": 0,
        "missing_character_assets": [],
        "missing_stage_assets": [],
        "warnings": [],
        "note": "Assets and JSON are reorganized into gameplay/. HScript logic is preserved; runtime compatibility still requires in-game testing.",
    }

    character_dir = package / "data" / "characters"
    if character_dir.is_dir():
        for source_json in sorted(character_dir.glob("*.json")):
            try:
                migrate_character(package, source_json, report)
            except (json.JSONDecodeError, OSError, ValueError) as exc:
                report["warnings"].append(f"{source_json.name}: {exc}")

    stage_dir = package / "data" / "stages"
    if stage_dir.is_dir():
        for source_json in sorted(stage_dir.glob("*.json")):
            try:
                migrate_stage(package, source_json, report)
            except (json.JSONDecodeError, OSError, ValueError) as exc:
                report["warnings"].append(f"{source_json.name}: {exc}")

    # Song scripts are colocated with their song in the reorganized gameplay tree.
    songs_script_dir = package / "scripts" / "songs"
    if songs_script_dir.is_dir():
        for song_script in sorted(songs_script_dir.glob("*.hxc")):
            song_id = song_script.stem
            song_root = package / "gameplay" / "songs" / song_id
            song_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(song_script, song_root / song_script.name)
            metadata = package / "data" / "songs" / song_id / f"{song_id}-metadata.json"
            if metadata.is_file():
                shutil.copy2(metadata, song_root / metadata.name)

    # Keep original script paths as well for backwards-compatibility fallbacks.
    report_path = package / "MIGRATION-REPORT-0.8.9.json"
    write_json(report_path, report)
    return report


def make_zip(package: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for path in sorted(package.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(package))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=DIST)
    args = parser.parse_args()
    source = args.source.resolve()
    output = args.output.resolve()
    if not (source / "_polymod_meta.json").is_file():
        raise SystemExit("Repository root does not contain _polymod_meta.json")

    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)

    reports = {}
    for version in ("0.8.8", "0.8.9"):
        package = output / f"VS-Impostor-Legacy-VSlice-{version}"
        copy_tree(source, package)
        set_api_version(package, version)
        if version == "0.8.9":
            reports[version] = migrate_089(package)
        make_zip(package, output / f"VS-Impostor-Legacy-VSlice-{version}.zip")

    summary = {
        "outputs": [
            "VS-Impostor-Legacy-VSlice-0.8.8.zip",
            "VS-Impostor-Legacy-VSlice-0.8.9.zip",
        ],
        "migration_0.8.9": reports["0.8.9"],
        "validation": "ZIP integrity checked; runtime compatibility is not claimed without launching both target game builds."
    }
    write_json(output / "BUILD-REPORT.json", summary)
    with zipfile.ZipFile(output / "VS-Impostor-Legacy-VSlice-0.8.8.zip") as z:
        bad = z.testzip()
        if bad:
            raise RuntimeError(f"0.8.8 ZIP integrity error: {bad}")
    with zipfile.ZipFile(output / "VS-Impostor-Legacy-VSlice-0.8.9.zip") as z:
        bad = z.testzip()
        if bad:
            raise RuntimeError(f"0.8.9 ZIP integrity error: {bad}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if reports["0.8.9"]["missing_character_assets"] or reports["0.8.9"]["missing_stage_assets"]:
        print("WARNING: some assets could not be migrated; inspect BUILD-REPORT.json", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
