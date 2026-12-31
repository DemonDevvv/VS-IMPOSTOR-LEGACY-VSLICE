#!/usr/bin/env python3
"""Read-only image inventory and source-reference audit."""
import csv, hashlib, json, re, subprocess
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(".")
OUT = Path("image-audit")
OUT.mkdir(exist_ok=True)
IMAGE_EXTS = {".png",".jpg",".jpeg",".gif",".webp",".bmp",".tif",".tiff",".ico",".avif",".heic",".heif",".svg",".apng"}
SIGS = [
    ("PNG", b"\x89PNG\r\n\x1a\n"), ("JPEG", b"\xff\xd8\xff"),
    ("GIF87a/GIF89a", b"GIF8"), ("WEBP", b"RIFF", b"WEBP"),
    ("BMP", b"BM"), ("TIFF_LE", b"II*\x00"), ("TIFF_BE", b"MM\x00*"),
    ("ICO", b"\x00\x00\x01\x00"), ("AVIF/HEIF", b"\x00\x00\x00"),
]
def signature(data):
    for item in SIGS:
        name, start, *extra = item
        if data.startswith(start) and (not extra or extra[0] in data[:32]):
            return name
    if data.lstrip().startswith(b"<svg") or (data.lstrip().startswith(b"<?xml") and b"<svg" in data[:2048]):
        return "SVG"
    return "UNKNOWN"

try:
    from PIL import Image
    from PIL import UnidentifiedImageError
except Exception:
    Image = None

tracked = subprocess.check_output(["git","ls-files","-z"]).decode("utf-8","replace").split("\0")
files = [Path(p) for p in tracked if p and Path(p).is_file()]
assets = []
for p in files:
    try:
        with p.open("rb") as f: head = f.read(4096)
        ext = p.suffix.lower()
        sig = signature(head)
        if ext in IMAGE_EXTS or sig != "UNKNOWN":
            rec = {"path":p.as_posix(),"extension":ext,"signature":sig,"detected_format":"unknown",
                   "width":"","height":"","frames":"","mode":"","alpha":"","bytes":p.stat().st_size,
                   "sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"status":"unknown"}
            if Image:
                try:
                    with Image.open(p) as im:
                        rec.update(detected_format=im.format or "unknown",width=im.width,height=im.height,
                                   frames=getattr(im,"n_frames",1),mode=im.mode,
                                   alpha=("A" in im.getbands() or "transparency" in im.info),status="readable")
                except Exception as e:
                    rec["status"]="unreadable: "+type(e).__name__
            else:
                rec["status"]="Pillow unavailable; signature-only"
            assets.append(rec)
    except (OSError, ValueError):
        pass

# Search source/config text for exact asset paths and basenames.
text_files=[]
for p in files:
    if p.suffix.lower() in IMAGE_EXTS: continue
    try:
        raw=p.read_bytes()
        if len(raw) <= 8_000_000 and b"\x00" not in raw[:8192]:
            text_files.append((p.as_posix(),raw.decode("utf-8","ignore")))
    except OSError: pass

refs=defaultdict(list)
for a in assets:
    rel=a["path"].replace("\\","/")
    base=Path(rel).name
    stem=Path(rel).stem
    needles={rel, rel.removeprefix("images/"), rel.removeprefix("shared/images/"), base}
    for src, content in text_files:
        hits=[]
        for needle in needles:
            if needle and needle in content:
                hits.append(needle)
        if hits:
            refs[rel].append({"source":src,"matched":sorted(set(hits))[:5]})

for a in assets:
    a["reference_count"]=len(refs.get(a["path"],[]))
    a["referenced_by"]="; ".join(x["source"] for x in refs.get(a["path"],[])[:30])

with (OUT/"images.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(assets[0]) if assets else ["path"])
    w.writeheader(); w.writerows(assets)
with (OUT/"references.json").open("w",encoding="utf-8") as f:
    json.dump(refs,f,indent=2,ensure_ascii=False)

formats=Counter(a["detected_format"] for a in assets)
sigs=Counter(a["signature"] for a in assets)
exts=Counter(a["extension"] or "(sin extensión)" for a in assets)
mismatch=[a for a in assets if a["signature"]!="UNKNOWN" and a["detected_format"]!="unknown" and
          a["signature"] not in (a["detected_format"], "GIF87a/GIF89a") and
          not (a["signature"]=="WEBP" and a["detected_format"]=="WEBP")]
unread=[a for a in assets if a["status"].startswith("unreadable")]
unknown=[a for a in assets if a["signature"]=="UNKNOWN" and a["detected_format"]=="unknown"]
lines=["# Image asset audit","","> Read-only report. No assets or source files were modified.","",
       f"- Tracked files scanned: {len(files)}",f"- Image candidates: {len(assets)}",
       f"- Unreadable candidates: {len(unread)}",f"- Unknown format/signature: {len(unknown)}",
       f"- Extension/signature/decoder mismatches: {len(mismatch)}",
       f"- Source/config text files inspected: {len(text_files)}","",
       "## Detected formats"]
lines += [f"- {k}: {v}" for k,v in formats.most_common()]
lines += ["","## Extensions"]+[f"- {k}: {v}" for k,v in exts.most_common()]
lines += ["","## Binary signatures"]+[f"- {k}: {v}" for k,v in sigs.most_common()]
lines += ["","## Mismatches / unreadable files"]
for a in (mismatch+unread)[:300]:
    lines.append(f"- `{a['path']}`: extension {a['extension']}, signature {a['signature']}, decoder {a['detected_format']}, status {a['status']}")
lines += ["","## Files without detected image format"]
for a in unknown[:300]: lines.append(f"- `{a['path']}` (extension {a['extension']}, {a['bytes']} bytes)")
lines += ["","## Reference notes","The CSV includes approximate textual references by exact path variants and basename. Dynamic paths, generated names, runtime concatenation, and indirect asset loading may not be resolved; do not treat zero matches as proof that an asset is unused.",""]
(OUT/"SUMMARY.md").write_text("\n".join(lines),encoding="utf-8")
print(f"Audited {len(assets)} candidates; report generated in {OUT}/")
