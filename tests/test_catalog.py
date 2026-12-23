"""Temporary synthetic data only. No submitted artwork or approval records."""
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

TOOL = Path(__file__).resolve().parents[1] / "tools/catalog.py"


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return sha256(data).hexdigest()


def fixture(root):
    license_text = b"Test-only license text for synthetic pixel fixtures.\n"
    (root / "LICENSES").mkdir()
    (root / "LICENSES/MIT.txt").write_bytes(license_text)
    items = []
    for i, (kind, folder, formats) in enumerate([
        ("brand", "brands/test", ["png", "svg", "eps"]),
        ("category", "categories/test/sub", ["jpg", "webp"]),
        ("object", "objects/audio/mic", ["jpeg", "avif"]),
    ]):
        files = []
        for j, suffix in enumerate(formats):
            role = "original" if suffix == "eps" else "import"
            if suffix == "svg":
                data = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2"><path d="M0 0h4v2z"/></svg>'
                mime = "image/svg+xml"
            elif suffix == "eps":
                data = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 4 2\n%%EOF\n"
                mime = "application/postscript"
            else:
                stream = BytesIO()
                fmt = "jpeg" if suffix == "jpg" else suffix
                Image.new("RGB", (4, 2), (80 * i, 50 * j, 20)).save(stream, fmt)
                data, mime = stream.getvalue(), "image/" + fmt
            path = f"assets/{folder}/" + ("original/" if role == "original" else "variants/")
            path += "sample" + ("" if suffix in ("eps", "svg") else "-4") + "." + suffix
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(data)
            files.append(dict(file_id=suffix, variant="sample", role=role, path=path, mime=mime,
                              width=4, height=2, bytes=len(data), sha256=digest(data)))
        asset = dict(schema=1, id=kind+"-1", kind=kind, slug=folder.split("/")[-1],
                     name="Tést "+kind, aliases=["Shared"], rights_id=kind+"-rights", files=files)
        if kind == "category":
            asset["ancestors"] = ["test"]
        if kind == "object":
            asset["tags"] = ["audio"]
        write(root / "assets" / folder / "asset.json", asset)
        rights = dict(schema=1, id=asset["rights_id"], author="Test author", rightsholder="Test holder",
                      source="Synthetic pixels", evidence="Test-only declaration", acquisition="Generated",
                      license="MIT", license_sha256=digest(license_text), credit="Synthetic credit",
                      modifications="Format conversion", trademark="No marks in fixture",
                      reviewer="Test reviewer", reviewed_on="2025-01-01", expires=None,
                      status="approved", restrictions=[], approved_sha256=[f["sha256"] for f in files],
                      acquisition_allowed=True, modification_allowed=True, redistribution_allowed=True,
                      downstream_allowed=True, trademark_reviewed=True, gpl_compatible=True,
                      acwt_allowed=True, public_allowed=True, storefront_credit_required=False)
        write(root / "rights" / (asset["rights_id"] + ".json"), rights)
        items.append({"id": asset["id"], "files": [f["file_id"] for f in files if f["role"] != "original"]})
    write(root / "collections/acwt.json", dict(schema=1, collection="acwt", items=items))
    write(root / "collections/withdrawn.json", dict(schema=1, assets=[], rights=[], sha256=[]))


def commit_fixture(root):
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Fixture", "-c",
        "user.email=fixture@example.invalid", "commit", "-qm", "Synthetic catalog"]):
        subprocess.run(["git", "-C", str(root), *args], check=True)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "media"
        self.root.mkdir()
        fixture(self.root)
        self.asset = self.root / "assets/brands/test/asset.json"
        self.rights = self.root / "rights/brand-rights.json"
        self.collection = self.root / "collections/acwt.json"

    def cli(self, *args, error=None):
        p = subprocess.run([sys.executable, "-B", str(TOOL), "--root", str(self.root), *args],
                           capture_output=True, text=True)
        if error is None:
            self.assertEqual(p.returncode, 0, p.stderr)
        else:
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(error, p.stderr)
            self.assertNotIn("Traceback", p.stderr)
        return p.stdout

    def test_export_is_repeatable_and_only_ships_selected_variants(self):
        collection = read(self.collection)
        collection["items"][1]["files"].remove("webp")
        write(self.collection, collection)
        commit_fixture(self.root)
        a, b = [self.root.parent / d for d in ("first", "second")]
        for target in (a, b):
            self.cli("--export", target)
        def contents(d):
            return {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        self.assertEqual(contents(a), contents(b))
        lock = read(a / "media-lock.json")
        cat = a / "media/catalog-v1.json"
        self.assertEqual(lock["sha256"], digest(cat.read_bytes()))
        self.assertEqual([x["kind"] for x in read(cat)["assets"]], ["brand", "category", "object"])
        self.assertIn("Synthetic credit", (a / "media/NOTICE.txt").read_text())
        self.assertEqual(len(contents(a)), 9)  # five variants, license, notice, catalog, lock
        for path in contents(a):
            self.assertNotIn(path.suffix, (".eps", ".webp"))
        self.assertNotIn("original/", cat.read_text())
        self.assertNotIn("Test reviewer", cat.read_text())
        self.assertTrue(read(cat)["assets"][0]["aliases"])
        (self.root / "extra").write_text("dirty")
        self.cli("--export", self.root.parent / "third", error="clean")

    def test_rights_gate(self):
        good = read(self.rights)
        for key, value in [(k, False) for k, v in good.items() if v is True] + [
            ("storefront_credit_required", True), ("status", "pending"), ("status", "withdrawn"),
            ("expires", date.today().isoformat()), ("reviewed_on", str(date.today() + timedelta(days=2))),
            ("approved_sha256", ["b"*64]), ("license_sha256", "0"*64), ("license", "Unknown"),
            ("restrictions", ["limited"]), ("evidence", " "), ("reviewer", ""), ("secret", "private"),
        ]:
            with self.subTest(key=key):
                write(self.rights, {**good, key: value})
                self.cli(error="rights")
        self.rights.unlink()
        self.cli(error="rights")

    def test_reserved_identifiers_and_files(self):
        path = self.root / "collections/withdrawn.json"
        old = read(path)
        for key, item in (("rights", "brand-rights"), ("assets", "brand-1"),
                          ("sha256", read(self.asset)["files"][0]["sha256"])):
            write(path, {**old, key: [item]})
            self.cli(error="withdrawn")

    def test_denies_unsafe_and_mismatched_metadata(self):
        for key, value in [("path", p) for p in ["../bad.png", "assets/brands/test/variants/a%2fb.png",
                "https://example.invalid/x.png", "assets/brands/test/variants/A.png",
                "assets/brands/test/variants/x.php", "assets\\x.png"]] + [
                ("width", 3), ("height", 16001), ("bytes", 1), ("sha256", "f"*64),
                ("mime", "image/jpeg"), ("file_id", "svg"), ("rights_id", "missing")]:
            with self.subTest(key=key, value=value):
                obj = read(self.asset)
                original = self.asset.read_bytes()
                obj["files"][0][key] = value
                write(self.asset, obj)
                self.cli(error="Invalid")
                self.asset.write_bytes(original)

    def test_rejects_malicious_or_broken_bytes_even_with_matching_hashes(self):
        for idx, data in [(0, b"version https://git-lfs.github.com/spec/v1\n"),
                          (0, b"fake png"), (0, b"<?php echo 1;"),
                          (1, b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2"><script/></svg>'),
                          (1, b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2" onload="run()"/>'),
                          (1, b'<!DOCTYPE svg><svg/>')]:
            obj, rights = read(self.asset), read(self.rights)
            file = obj["files"][idx]
            original = (self.root / file["path"]).read_bytes()
            (self.root / file["path"]).write_bytes(data)
            file.update(bytes=len(data), sha256=digest(data))
            rights["approved_sha256"][idx] = digest(data)
            write(self.asset, obj)
            write(self.rights, rights)
            self.cli(error="Invalid")
            (self.root / file["path"]).write_bytes(original)
            file.update(bytes=len(original), sha256=digest(original))
            rights["approved_sha256"][idx] = digest(original)
            write(self.asset, obj)
            write(self.rights, rights)

    def test_collection_references_and_preview_required(self):
        good = read(self.collection)
        for values in [["eps"], ["svg"], ["missing"], ["png", "png"]]:
            good["items"][0]["files"] = values
            write(self.collection, good)
            self.cli(error="Invalid")
        good["items"][0]["files"] = ["png"]
        good["items"].append(good["items"][0])
        write(self.collection, good)
        self.cli(error="duplicate")

    def test_untracked_files_links_and_duplicate_keys(self):
        extra = self.asset.parent / "variants/unreviewed.png"
        extra.write_bytes(b"unreviewed")
        self.cli(error="unexpected")
        extra.unlink()
        extra.symlink_to(self.rights)
        self.cli(error="symlink")
        extra.unlink()
        self.asset.write_text('{"schema":1,"schema":1}')
        self.cli(error="duplicate")

    def test_binary_pixels_are_not_processing_instructions(self):
        from random import Random
        stream = BytesIO()
        Image.frombytes("RGB", (202, 202), Random(0).randbytes(202 * 202 * 3)).save(stream, "PNG")
        data = stream.getvalue()
        self.assertIn(b"<?", data)  # Coincidental compressed bytes in a valid PNG.
        obj, rights = read(self.asset), read(self.rights)
        entry = obj["files"][0]
        dest = entry["path"].replace("-4.png", "-202.png")
        (self.root / entry["path"]).rename(self.root / dest)
        (self.root / dest).write_bytes(data)
        entry.update(path=dest, bytes=len(data), sha256=digest(data), width=202, height=202)
        rights["approved_sha256"][0] = digest(data)
        write(self.asset, obj)
        write(self.rights, rights)
        self.cli()

    def test_independent_file_approval_and_collection_scope(self):
        item = read(self.asset)
        rights = read(self.rights)
        svg = item["files"][1]
        svg["rights_id"] = "svg-rights"
        override = dict(rights, id="svg-rights", acwt_allowed=False, approved_sha256=[svg["sha256"]])
        write(self.root / "rights/svg-rights.json", override)
        write(self.asset, item)
        self.cli(error="no ACWT approval")
        selected = read(self.collection)
        selected["items"][0]["files"] = ["png"]
        write(self.collection, selected)
        self.cli()
        override["public_allowed"] = False
        write(self.root / "rights/svg-rights.json", override)
        self.cli(error="rights")

    def test_rejects_duplicate_primary_and_size_excesses(self):
        good = read(self.asset)
        write(self.asset, dict(good, id="category-1"))
        self.cli(error="duplicate asset")
        for extra in [{"height": 4001, "width": 4000}, {"bytes": 5242881}]:
            obj = read(self.asset)
            obj["id"] = good["id"]
            obj["files"][0].update(extra)
            write(self.asset, obj)
            self.cli(error="Invalid")
        write(self.asset, good)
        target = self.root / good["files"][0]["path"]
        target.write_bytes(b"X" * 5242881)
        self.cli(error="size")

    def test_cannot_drop_withdrawal_or_reuse_rights(self):
        old = self.root.parent / "previous.json"
        write(old, dict(schema=1, assets=["retired"], rights=[], sha256=[]))
        self.cli("--previous", old, error="cannot be removed")
        write(self.root / "collections/withdrawn.json", read(old))
        self.cli("--previous", old)

    def test_export_rejects_hidden_local_changes(self):
        commit_fixture(self.root)
        subprocess.run(["git", "-C", str(self.root), "update-index", "--assume-unchanged",
                        "assets/brands/test/asset.json"], check=True)
        write(self.asset, dict(read(self.asset), name="Uncommitted rename"))
        self.cli("--export", self.root.parent / "unreviewed", error="clean")

    def test_empty_collection_validates_but_cannot_be_promoted(self):
        write(self.collection, {"schema": 1, "collection": "acwt", "items": []})
        self.cli()
        commit_fixture(self.root)
        self.cli("--export", self.root.parent / "release", error="empty")


if __name__ == "__main__":
    unittest.main()
