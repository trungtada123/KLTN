"""Offline checks for the research exports. No PDFs or provider credentials required."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import package_demo as demo


class DemoTests(unittest.TestCase):
    def test_pins_and_syntax(self):
        demo.sources()
        for name in demo.LOCK["sources"]:
            if name.endswith(".py"):
                compile((demo.HERE / name).read_bytes(), name, "exec")
        root = demo.HERE / "finagent_final"
        frozen = json.loads((root / "FINAL_PIPELINE_MANIFEST.json").read_bytes())
        for name, expected in frozen["package_hashes"].items():
            demo.check(root / name, expected)

    def test_layout(self):
        self.assertFalse(any(".runtime_cache" in name for name in demo.FILES))
        self.assertFalse(any(Path(k).suffix in {".py", ".ps1", ".ipynb", ".js"}
                             for k in demo.LOCK["data"]))
        for name in demo.LOCK["sources"]:
            if name.startswith("r2/"):
                self.assertIn(name, demo.LOCK["overrides"].values())
            elif name.startswith("revision/"):
                self.assertEqual(demo.FILES["worker/" + name], demo.LOCK["sources"][name])
            else:
                key = "build/" + ("workspace/" if name.startswith("finagent_") else "") + name
                self.assertEqual(demo.FILES[key], demo.LOCK["sources"][name])

    def test_refuse_corrupt_data_and_existing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "result"
            source = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(source, "w") as z:
                z.writestr(demo.LOCK["data"][0], b"changed")
            with patch.object(demo, "sources"):
                with self.assertRaisesRegex(ValueError, "changed file"):
                    demo.build(source, target)
                self.assertFalse(target.exists())
                target.mkdir()
                with self.assertRaises(FileExistsError):
                    demo.build(source, target)


if __name__ == "__main__":
    unittest.main()
