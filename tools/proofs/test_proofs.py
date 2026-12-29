import io
import json
import os
import tarfile
import tempfile
import unittest

import proofs


def put(root, path, value):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        json.dump(value, f)


def registry(root):
    put(root, "modules/a/metadata.json", {"versions": ["1.0.0", "1.1.0"], "yanked_versions": {"1.0.0": "x"}})
    for version in ("1.0.0", "1.1.0"):
        put(root, "modules/a/%s/source.json" % version, {"url": "u", "integrity": "sha256-" + version})
    put(root, "modules/b/metadata.json", {"versions": ["0.1.0"]})
    put(root, "modules/b/0.1.0/source.json", {"url": "u", "integrity": "sha256-b"})
    put(root, "security/allowlist.json", {"entries": [
        {"module": "a", "version": "1.1.0", "finding": "hatch-ffi:src/x.rt"},
        {"module": "a", "version": "1.1.0", "finding": "cap-net"},
        {"module": "b", "version": "0.1.0", "finding": "hatch-axioms:BUILD"}]})
    put(root, "security/capabilities.json", {"a": {"1.1.0": ["dialect", "net"]}})


class Plan(unittest.TestCase):
    def test_takes_what_is_new_or_changed_and_no_yanked_version(self):
        with tempfile.TemporaryDirectory() as root:
            registry(root)
            self.assertEqual(proofs.plan(root, {}, 10), ["a@1.1.0", "b@0.1.0"])
            done = {"results": {"a": {"1.1.0": {"integrity": "sha256-1.1.0", "compiler": proofs.COMPILER}},
                                "b": {"0.1.0": {"integrity": "sha256-b", "compiler": "older"}}}}
            self.assertEqual(proofs.plan(root, done, 10), ["b@0.1.0"])
            self.assertEqual(proofs.plan(root, done, 10, everything=True), ["a@1.1.0", "b@0.1.0"])
            self.assertEqual(proofs.plan(root, done, 10, only=["a@1.1.0", "a@1.0.0", "x@1"]), ["a@1.1.0"])
            self.assertEqual(proofs.plan(root, {}, 1), ["a@1.1.0"])

    def test_assumptions_are_what_the_scan_knows(self):
        with tempfile.TemporaryDirectory() as root:
            registry(root)
            self.assertEqual(proofs.assumptions(root, "a", "1.1.0"), ["dialect", "hatch-ffi"])
            self.assertEqual(proofs.assumptions(root, "b", "0.1.0"), ["hatch-axioms"])


class Claims(unittest.TestCase):
    def test_counts_contracts_and_marks_outside_comments(self):
        source = b'/* requires */ let a = "requires \\" ensures"; let c = \'"\'; let r = r#"ensures"#;\n' b"#![total]\n// ensures nothing\nfn f() ensures { true } {}\nfn g() requires { true } {}\n"
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            info = tarfile.TarInfo("x-1/src/lib.rt")
            info.size = len(source)
            tar.addfile(info, io.BytesIO(source))
            other = tarfile.TarInfo("x-1/src/lib.rs")
            other.size = len(source)
            tar.addfile(other, io.BytesIO(source))
        self.assertEqual(proofs.claims(out.getvalue()), (2, ["total"]))


class Project(unittest.TestCase):
    def test_depends_on_the_version_through_the_checkout_without_network(self):
        with tempfile.TemporaryDirectory() as top:
            work = os.path.join(top, "w")
            proofs.project(work, top, "/t", "a", "1.1.0", "/c")
            module = open(os.path.join(work, "MODULE.bazel")).read()
            rc = open(os.path.join(work, ".bazelrc")).read()
            self.assertIn('bazel_dep(name = "a", version = "1.1.0")', module)
            self.assertIn("common --registry=file://%s\n" % top, rc)
            self.assertIn("--sandbox_default_allow_network=false", rc)

    def test_refuses_a_name_that_is_not_one(self):
        for spec in ('a")\nx@1', "a@1\n", "../a@1", "a@", "@1"):
            with self.assertRaises(ValueError, msg=spec):
                proofs.run(spec, "/nowhere", "/t", "/w")


class Query(unittest.TestCase):
    def test_hand_run_targets_are_left_out_and_unproved_ones_counted(self):
        built = proofs.targets_query("a")
        self.assertIn("@a//...", built)
        self.assertIn(r"attr(tags, '\bmanual\b', $all)", built)
        self.assertIn("attr(proves_on_build, 0, ($all except", proofs.targets_query("a", unproved=True))


class Merge(unittest.TestCase):
    def row(self, folder, module, result):
        put(folder, module + ".json", {"module": module, "version": "1", "result": result, "integrity": "i",
                                       "compiler": "c", "date": "d", "log": "secret of the log", "run": "u"})

    def test_a_failure_waits_until_somebody_has_looked(self):
        with tempfile.TemporaryDirectory() as top:
            folder, into = os.path.join(top, "rows"), os.path.join(top, "proofs.json")
            os.makedirs(folder)
            self.row(folder, "good", "proved")
            self.row(folder, "bad", "failed")
            self.assertEqual(proofs.merge(into, folder), (["good@1"], ["bad@1"]))
            self.assertNotIn("bad", json.load(open(into))["results"])
            self.assertNotIn("log", json.load(open(into))["results"]["good"]["1"])
            proofs.merge(into, folder, failed=["bad@1"])
            self.assertEqual(json.load(open(into))["results"]["bad"]["1"]["result"], "not-with-this-compiler")


if __name__ == "__main__":
    unittest.main()
