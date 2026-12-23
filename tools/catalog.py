#!/usr/bin/env python3
"""Check public records and stage a deterministic, reviewable ACWT bundle."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image
from referencing import Registry, Resource


ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024
MAX_BUNDLE = 32 * MIB
MAX_CATALOG = 2 * MIB
MAX_FILES = 2000
MANAGED = ("assets", "rights", "LICENSES", "collections")
EMPTY_MARKERS = {"rights/.gitkeep", "LICENSES/.gitkeep",
                 *(f"assets/{k}/.gitkeep" for k in ("brands", "categories", "objects"))}
RASTERS = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp", "avif": "avif"}
MIME = {k: "image/" + v for k, v in RASTERS.items()}
MIME.update(svg="image/svg+xml", eps="application/postscript")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def check_text(obj, depth=0):
    require(depth <= 20, "JSON nesting limit exceeded")
    if isinstance(obj, dict):
        for key, value in obj.items():
            check_text(key, depth + 1)
            check_text(value, depth + 1)
    elif isinstance(obj, list):
        for value in obj:
            check_text(value, depth + 1)
    elif isinstance(obj, str):
        require(obj == obj.strip() and not re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", obj),
                "invalid text")
    elif isinstance(obj, float):
        raise ValueError("use integer metadata")


def parse(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    check_text(obj)
    return obj


def validators():
    # Always load the maintainer's schemas, even when checking a contributor's tree.
    schemas = {}
    registry = Registry()
    for path in sorted((ROOT / "schema/v1").glob("*.schema.json")):
        schema = json.loads(path.read_bytes())
        Draft202012Validator.check_schema(schema)
        registry = registry.with_resource(schema["$id"], Resource.from_contents(schema))
        schemas[path.name.split(".")[0]] = schema
    return {name: Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
            for name, schema in schemas.items()}


def validate(checks, kind, value, path):
    error = next(checks[kind].iter_errors(value), None)
    if error:
        reason = "duplicate entries" if error.validator == "uniqueItems" else error.validator
        raise ValueError(f"{path} {error.json_path}: {reason}")


def inventory(root):
    paths = {}
    def fail(error):
        raise error
    for folder in MANAGED:
        base = root / folder
        require(not base.is_symlink() and base.is_dir(), f"missing directory or symlink: {folder}")
        for current, dirs, files in os.walk(base, onerror=fail):
            for name in dirs + files:
                path = Path(current) / name
                rel = path.relative_to(root).as_posix()
                require(not path.is_symlink(), f"symlink: {rel}")
                require(len(path.relative_to(root).parts) <= 16 and len(rel) <= 240, "path too deep or long")
                if path.is_dir():
                    continue
                mode = path.stat().st_mode
                require(stat.S_ISREG(mode) and not mode & 0o111, f"not a regular data file: {rel}")
                if rel in EMPTY_MARKERS and not path.stat().st_size:
                    continue
                require(len(paths) < 10000, "too many repository files")
                paths[rel] = path
    return paths


def read_limited(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, f"invalid size: {path.name}")
    require(not re.search(rb"<\?php(?:\s|$)", raw, re.IGNORECASE)
            and not raw.startswith(b"version https://git-lfs.github.com/spec/"),
            f"executable marker or unresolved pointer: {path.name}")
    return raw


def check_svg(data, width, height):
    # Deliberately small passive vector profile. Never rasterize submitted vectors.
    require(b"<?" not in data and b"\0" not in data, "SVG processing instruction or encoding")
    root = ElementTree.fromstring(data.decode("utf-8"), forbid_dtd=True)
    ns = "{http://www.w3.org/2000/svg}"
    require(root.tag == ns + "svg" and root.get("viewBox", "").split() == ["0", "0", str(width), str(height)],
            "SVG viewBox mismatch")
    tags = {ns + t for t in ("g", "path", "rect", "circle", "ellipse", "line", "polygon", "polyline")}
    fields = {"x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry", "width", "height",
              "viewBox", "stroke-width", "opacity", "d", "points"}
    for i, element in enumerate(root.iter()):
        require(i < 10000 and (i == 0 or element.tag in tags), "unsupported SVG element")
        require(not (element.text or "").strip() and not (element.tail or "").strip(), "unexpected SVG text")
        for key, value in element.attrib.items():
            paint = key in ("fill", "stroke") and re.fullmatch(r"none|#[a-fA-F0-9]{3,8}", value)
            numeric = key in fields and re.fullmatch(r"[0-9eE+., \r\n\t-]+", value)
            path = key == "d" and re.fullmatch(r"[0-9eE+., \r\n\tMmZzLlHhVvCcSsQqTtAa-]+", value)
            require(paint or numeric or path, "unsupported SVG attribute")


def image_bytes(path, meta):
    w, h = meta["width"], meta["height"]
    require(w * h <= 16000000, "image pixel budget exceeded")
    suffix = path.suffix[1:]
    require(MIME[suffix] == meta["mime"], "MIME mismatch")
    data = read_limited(path, 5 * MIB)
    require(len(data) == meta["bytes"] and digest(data) == meta["sha256"], "size or digest mismatch")
    if suffix == "eps":
        require(meta["role"] == "original" and re.match(rb"%!PS-Adobe-\d\.\d EPSF-\d\.\d", data)
                and f"%%BoundingBox: 0 0 {w} {h}".encode() in data.splitlines(), "invalid EPS original")
    elif suffix == "svg":
        require(meta["role"] != "preview", "SVG cannot be a preview")
        check_svg(data, w, h)
    else:
        fmt = RASTERS[suffix].upper()
        with Image.open(BytesIO(data), formats=[fmt]) as img:
            require(img.size == (w, h) and img.format == fmt and getattr(img, "n_frames", 1) == 1,
                    "format, dimensions or frame count mismatch")
            img.verify()
        with Image.open(BytesIO(data), formats=[fmt]) as img:
            img.load()
    return data


def asset_folder(asset):
    kind, slug = asset["kind"], asset["slug"]
    if kind == "category":
        return "/".join(["assets/categories", *asset["ancestors"], slug])
    if kind == "brand":
        return "assets/brands/" + slug
    folder = asset["files"][0]["path"].split("/")[:-2]
    require(len(folder) == 4 and folder[:2] == ["assets", "objects"] and folder[-1] == slug,
            "object needs a group and slug")
    return "/".join(folder)


def acwt_notice(rights):
    lines = ["ACWT media credits", ""]
    for row in rights:
        lines.extend([row["id"], f'Author: {row["author"]}', f'Rightsholder: {row["rightsholder"]}',
                      f'Source: {row["source"]}', f'Credit: {row["credit"]}',
                      f'Modifications: {row["modifications"]}', f'License: LICENSES/{row["license"]}.txt', ""])
    return "\n".join(lines).encode()


class Catalog:
    def __init__(self, root):
        self.checks = validators()
        self.paths = inventory(root)
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.reserved = self.record("collections/withdrawn.json", "withdrawn")
        self.request = self.record("collections/acwt.json", "collection")
        self.rights, self.licenses, self.assets = {}, {}, {}
        self.used_ids, self.seen, self.payload = set(), set(), {}
        self.total = 0

    def record(self, name, kind):
        require(name in self.paths, f"missing {name}")
        try:
            value = parse(read_limited(self.paths.pop(name), 256 * 1024))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{name}: {exc}") from exc
        validate(self.checks, kind, value, name)
        return value

    def read_rights(self):
        for name in sorted(p for p in self.paths if p.startswith("rights/")):
            row = self.record(name, "rights")
            key = row["id"]
            require(name == f"rights/{key}.json" and key not in self.rights, "duplicate or mismatched rights ID")
            require(key not in self.reserved["rights"], "withdrawn rights ID")
            require(not (set(row["approved_sha256"]) & set(self.reserved["sha256"])),
                    "withdrawn file hash in rights record")
            require(row["reviewed_on"] <= self.today and (not row["expires"] or row["expires"] > self.today),
                    f"rights/{key}: expired or future review")
            text = f'LICENSES/{row["license"]}.txt'
            if text not in self.licenses:
                require(text in self.paths, f"missing rights license text: {text}")
                self.licenses[text] = read_limited(self.paths.pop(text), 256 * 1024)
                self.licenses[text].decode("utf-8")
            require(self.licenses[text].strip(), f"empty rights license: {text}")
            require(digest(self.licenses[text]) == row["license_sha256"], f"rights/{key}: license digest")
            self.rights[key] = row

    def permission(self, key, selected):
        require(key in self.rights, f"missing rights/{key}")
        row = self.rights[key]
        require(not selected or (row["acwt_allowed"] and row["gpl_compatible"]), f"rights/{key}: no ACWT approval")
        if selected:
            self.used_ids.add(key)
        return row

    def add(self, path, data):
        require(path not in self.payload and len(self.payload) < MAX_FILES, "duplicate path or file budget exceeded")
        self.total += len(data)
        require(self.total <= MAX_BUNDLE, "bundle exceeds 32 MiB")
        self.payload[path] = data

    def process_asset(self, asset, selected):
        aid = asset["id"]
        folder = asset_folder(asset)
        self.permission(asset["rights_id"], bool(selected))
        files, approved = {}, []
        for f in asset["files"]:
            fid, path, sha = f["file_id"], f["path"], f["sha256"]
            require(fid not in files and sha not in self.seen, f"duplicate file ID or bytes: {path}")
            files[fid] = f
            self.seen.add(sha)
            require(sha not in self.reserved["sha256"], "withdrawn file hash")
            require(path in self.paths, f"missing or reused file: {path}")
            actual = self.paths.pop(path)
            ext = actual.suffix[1:]
            size = "-" + str(max(f["width"], f["height"])) if ext in RASTERS else ""
            sub = "original" if f["role"] == "original" else "variants"
            require(path == f'{folder}/{sub}/{f["variant"]}{size}.{ext}', f"invalid variant path: {path}")
            rights = self.permission(f.get("rights_id", asset["rights_id"]), fid in selected)
            require(sha in rights["approved_sha256"], f"rights approval does not cover {path}")
            try:
                data = image_bytes(actual, f)
            except (ValueError, SyntaxError, OSError, Image.DecompressionBombError, DefusedXmlException,
                    ElementTree.ParseError, OverflowError) as exc:
                raise ValueError(f"{path}: {exc}") from exc
            if fid in selected:
                require(sub == "variants", "originals cannot ship")
                self.add(path, data)
                approved.append({k: v for k, v in f.items() if k != "derived_from"})
        for fid, f in files.items():
            if "derived_from" in f:
                source = files.get(f["derived_from"])
                require(source and source["role"] == "original" and f["role"] != "original", "bad derivative link")
        if not selected:
            return None
        require(selected <= files.keys(), f"unknown file ID for {aid}")
        imports = {f["variant"] for f in approved if f["role"] == "import"}
        previews = {f["variant"] for f in approved if f["mime"] in ("image/png", "image/jpeg", "image/webp")}
        require(imports == previews == {f["variant"] for f in approved}, f"{aid}: need an import and raster preview per variant")
        return {**asset, "files": sorted(approved, key=lambda x: x["file_id"])}

    def generate(self, revision):
        self.read_rights()
        requested = {}
        for entry in self.request["items"]:
            require(entry["id"] not in requested, "duplicate collection ID")
            requested[entry["id"]] = set(entry["files"])
        ordered = []
        for name in sorted(p for p in self.paths if p.endswith("/asset.json")):
            asset = self.record(name, "asset")
            aid = asset["id"]
            require(aid not in self.reserved["assets"], "withdrawn asset")
            require(aid not in self.assets, f"duplicate asset ID: {aid}")
            require(name == asset_folder(asset) + "/asset.json", f"wrong primary path for {aid}")
            self.assets[aid] = asset
        require(requested.keys() <= self.assets.keys(), "unknown collection asset")
        for aid, record in self.assets.items():
            asset = self.process_asset(record, requested.get(aid, set()))
            if asset:
                ordered.append(asset)
        require(not self.paths, f"unexpected input: {next(iter(self.paths), '')}")
        if not ordered:
            return None
        public = ("id", "license", "author", "rightsholder", "credit", "modifications", "source", "expires")
        rights = [{k: self.rights[key][k] for k in public} for key in sorted(self.used_ids)]
        documents = {f'LICENSES/{r["license"]}.txt' for r in rights}
        for path in sorted(documents):
            self.add(path, self.licenses[path])
        self.add("NOTICE.txt", acwt_notice(rights))
        docs = [dict(path=p, sha256=digest(self.payload[p]), bytes=len(self.payload[p]))
                for p in sorted(documents | {"NOTICE.txt"})]
        catalog = dict(schema=1, collection="acwt", revision=revision, rights=rights, documents=docs,
                       assets=sorted(ordered, key=lambda a: a["id"]))
        validate(self.checks, "catalog", catalog, "catalog-v1.json")
        data = encode(catalog)
        require(len(data) <= MAX_CATALOG, "catalog exceeds 2 MiB")
        self.add("catalog-v1.json", data)
        return dict(schema=1, collection="acwt", revision=revision, sha256=digest(data))


def clean_revision(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()
    require(Path(git("rev-parse", "--show-toplevel")).resolve() == root, "expected media repository root")
    flags = git("ls-files", "-v", "-z", "--", *MANAGED).split("\0")
    require(all(entry.startswith("H ") for entry in flags if entry),
            "clean export needs all catalog files tracked without skip-worktree or assume-unchanged")
    require(not git("status", "--porcelain", "--untracked-files=all") and
            not git("ls-files", "-o", "-i", "--exclude-standard", "--", *MANAGED),
            "export requires a clean checkout, including managed inputs")
    return git("rev-parse", "--verify", "HEAD")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--export", type=Path, help="New external directory for a candidate pin and media/")
    parser.add_argument("--previous", type=Path, help="Trusted earlier withdrawal register")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    revision = clean_revision(root) if args.export else "0" * 40
    catalog = Catalog(root)
    if args.previous:
        previous = parse(read_limited(args.previous, 256 * 1024))
        for key in ("assets", "rights", "sha256"):
            require(set(previous[key]) <= set(catalog.reserved[key]), "withdrawn entries cannot be removed")
    pin = catalog.generate(revision)
    if args.export:
        target = args.export.resolve()
        require(pin, "empty collections cannot be promoted")
        require(not target.is_relative_to(root) and not target.exists() and not args.export.is_symlink(),
                "choose a new export directory outside the media repository")
        require(revision == clean_revision(root), "checkout changed during validation")
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            candidate = Path(tmp) / "bundle"
            candidate.mkdir()
            for name, data in catalog.payload.items():
                dest = candidate / "media" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            (candidate / "media-lock.json").write_bytes(encode(pin))
            candidate.rename(target)
    print(f"Validated {len(catalog.assets)} subjects, {len(catalog.request['items'])} selected, "
          f"{len(catalog.payload)} output files, {catalog.total} bytes.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RecursionError, subprocess.CalledProcessError) as error:
        sys.exit(f"Invalid catalog: {error}")
