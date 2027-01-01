#!/usr/bin/env python3
"""Lossless media optimizer. Replaces a source only after proving the output is smaller."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(".")
IMAGE_SIGS = [
    ("PNG", b"\x89PNG\r\n\x1a\n"),
    ("JPEG", b"\xff\xd8\xff"),
    ("GIF", b"GIF8"),
    ("WEBP", b"RIFF"),
]

def run(args, **kwargs):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kwargs)

def image_format(path):
    try:
        with path.open("rb") as f:
            head = f.read(32)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"): return "PNG"
    if head.startswith(b"\xff\xd8\xff"): return "JPEG"
    if head.startswith(b"GIF8"): return "GIF"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP": return "WEBP"
    return None

def optimize_image(path):
    fmt = image_format(path)
    if not fmt:
        return ("SKIP", str(path), 0, 0, "Unsupported or non-image signature")
    before = path.stat().st_size
    fd, name = tempfile.mkstemp(prefix=".lossless-", suffix=path.suffix, dir=path.parent)
    os.close(fd)
    temp = Path(name)
    temp.unlink(missing_ok=True)
    try:
        if fmt == "PNG":
            cmd = ["optipng", "-o1", "-quiet", "-out", str(temp), str(path)]
        elif fmt == "JPEG":
            cmd = ["jpegtran", "-copy", "all", "-optimize", "-progressive", "-outfile", str(temp), str(path)]
        elif fmt == "GIF":
            cmd = ["gifsicle", "-O3", str(path), "-o", str(temp)]
        else:
            cmd = ["cwebp", "-quiet", "-lossless", "-exact", "-metadata", "all", str(path), "-o", str(temp)]
        result = run(cmd)
        if result.returncode or not temp.exists() or temp.stat().st_size == 0:
            return ("ERROR", str(path), before, before, result.stdout[-1200:])
        after = temp.stat().st_size
        if after < before:
            os.chmod(temp, path.stat().st_mode)
            os.replace(temp, path)
            return ("REDUCED", str(path), before, after, fmt)
        return ("KEPT", str(path), before, before, f"{fmt}: lossless output not smaller")
    finally:
        temp.unlink(missing_ok=True)

def probe_video(path):
    result = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    if result.returncode:
        raise RuntimeError(result.stdout[-1200:])
    return json.loads(result.stdout)

def frame_hashes(path):
    result = run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "framemd5", "-"])
    if result.returncode:
        raise RuntimeError(result.stdout[-1200:])
    return [line.strip() for line in result.stdout.splitlines() if line.strip() and not line.startswith("#")]

def optimize_video(path):
    before = path.stat().st_size
    info = probe_video(path)
    video_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not video_streams:
        return ("SKIP", str(path), before, before, "No video stream")
    pix_fmt = video_streams[0].get("pix_fmt")
    if not pix_fmt:
        return ("SKIP", str(path), before, before, "Unknown pixel format; refusing unsafe conversion")
    fd, name = tempfile.mkstemp(prefix=".lossless-", suffix=".mp4", dir=path.parent)
    os.close(fd)
    temp = Path(name)
    temp.unlink(missing_ok=True)
    try:
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
            "-map", "0", "-map_metadata", "0", "-map_chapters", "0",
            "-c", "copy", "-c:v", "libx264", "-preset", "veryslow", "-qp", "0",
            "-pix_fmt", pix_fmt, "-movflags", "+faststart", str(temp)
        ]
        result = run(cmd)
        if result.returncode or not temp.exists() or temp.stat().st_size == 0:
            return ("KEPT", str(path), before, before, "Lossless H.264 encode unavailable/unsupported: " + result.stdout[-900:])
        # Verify decoded video frames are byte-identical before considering replacement.
        if frame_hashes(path) != frame_hashes(temp):
            return ("KEPT", str(path), before, before, "Frame hashes differ; original retained")
        after = temp.stat().st_size
        if after < before:
            os.chmod(temp, path.stat().st_mode)
            os.replace(temp, path)
            return ("REDUCED", str(path), before, after, "H.264 lossless; frame hashes verified")
        return ("KEPT", str(path), before, before, "Lossless encode not smaller")
    except Exception as exc:
        return ("KEPT", str(path), before, before, f"Verification/encode failed; original retained: {type(exc).__name__}: {exc}")
    finally:
        temp.unlink(missing_ok=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--images-only", action="store_true")
    parser.add_argument("--videos-only", action="store_true")
    parser.add_argument("--png-only", action="store_true", help="Process only PNG files")
    args = parser.parse_args()
    do_images = not args.videos_only
    do_videos = not args.images_only
    image_paths, video_paths = [], []
    tracked = run(["git", "ls-files", "-z"])
    if tracked.returncode:
        raise SystemExit(tracked.stdout)
    for raw in tracked.stdout.split("\0"):
        if not raw:
            continue
        p = Path(raw)
        if not p.is_file():
            continue
        if do_images and image_format(p):
            fmt = image_format(p)
            if not args.png_only or fmt == "PNG":
                image_paths.append(p)
        if do_videos and p.suffix.lower() == ".mp4" and p.parts and p.parts[0] == "videos":
            video_paths.append(p)

    results = []
    if image_paths:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(optimize_image, p) for p in image_paths]
            for f in as_completed(futures):
                item = f.result()
                results.append(item)
                print(f"{item[0]} {item[1]}: {item[2]} -> {item[3]} bytes | {item[4]}", flush=True)
    for p in sorted(video_paths):
        print(f"VIDEO START {p}", flush=True)
        results.append(optimize_video(p))

    saved = sum(before-after for status, _, before, after, _ in results if status == "REDUCED")
    reduced = sum(status == "REDUCED" for status, *_ in results)
    kept = sum(status == "KEPT" for status, *_ in results)
    skipped = sum(status == "SKIP" for status, *_ in results)
    errors = sum(status == "ERROR" for status, *_ in results)
    for status, path, before, after, note in results:
        print(f"{status} {path}: {before} -> {after} bytes | {note}", flush=True)
    print(f"SUMMARY images={len(image_paths)} videos={len(video_paths)} reduced={reduced} kept={kept} skipped={skipped} errors={errors} bytes_saved={saved}", flush=True)
    if errors:
        raise SystemExit(f"{errors} image optimization error(s); originals were retained.")

if __name__ == "__main__":
    main()
