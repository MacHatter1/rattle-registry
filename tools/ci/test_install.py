"""site/install.sh against a made-up registry folder, under dash: what it adds for yanked versions.

    python3 -I tools/ci/test_install.py
"""

import json
import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "site", "install.sh")
MODULE = 'module(name = "w")\n'
REASON = "Leaks a key. Use 0.1.0."


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry, self.project = os.path.join(tmp.name, "registry"), os.path.join(tmp.name, "project")
        os.makedirs(self.project)
        with open(os.path.join(self.project, "MODULE.bazel"), "w") as f:
            f.write(MODULE)

    def publish(self, versions, yanked):
        os.makedirs(os.path.join(self.registry, "modules", "made"))
        with open(os.path.join(self.registry, "modules", "made", "metadata.json"), "w") as f:
            json.dump({"versions": versions, "yanked_versions": yanked}, f, indent=2)

    def install(self, spec):
        """(exit status, output, errors, MODULE.bazel afterwards)"""
        p = subprocess.run(["dash", os.path.abspath(SCRIPT), "--registry", "file://" + self.registry, spec],
                           cwd=self.project, capture_output=True, text=True, timeout=60)
        with open(os.path.join(self.project, "MODULE.bazel")) as f:
            return p.returncode, p.stdout, p.stderr, f.read()

    def added(self, version):
        return MODULE + 'bazel_dep(name = "made", version = "%s")\n' % version

    def test_the_newest_version_is_yanked(self):
        self.publish(["0.1.0", "0.2.0"], {"0.2.0": REASON})
        status, _, errors, module = self.install("made")
        self.assertEqual((status, module), (0, self.added("0.1.0")), errors)

    def test_a_named_version_is_yanked(self):
        self.publish(["0.1.0", "0.2.0"], {"0.2.0": REASON})
        status, _, errors, module = self.install("made@0.2.0")
        self.assertEqual((status, module), (1, MODULE), errors)
        self.assertIn("error: made@0.2.0 was yanked: " + REASON, errors)
        self.assertIn("bazel mod deps --lockfile_mode=refresh", errors)

    def test_a_named_version_that_stands(self):
        self.publish(["0.1.0", "0.2.0"], {"0.2.0": REASON})
        status, _, errors, module = self.install("made@0.1.0")
        self.assertEqual((status, module), (0, self.added("0.1.0")), errors)

    def test_every_version_is_yanked(self):
        self.publish(["0.1.0", "0.2.0"], {"0.1.0": REASON, "0.2.0": REASON})
        status, _, errors, module = self.install("made")
        self.assertEqual((status, module), (1, MODULE), errors)
        self.assertIn("no published version that isn't yanked", errors)

    def test_metadata_cannot_be_read(self):
        status, _, errors, module = self.install("made")
        self.assertEqual((status, module), (1, MODULE), errors)
        status, output, errors, module = self.install("made@0.2.0")
        self.assertEqual((status, module), (0, self.added("0.2.0")), errors)
        self.assertIn("couldn't check whether made@0.2.0 was yanked", output)


if __name__ == "__main__":
    unittest.main()
