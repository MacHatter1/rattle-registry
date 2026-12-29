#!/usr/bin/env python3
"""Build every listed version with its proofs on, one at a time, and keep what came of it.

    proofs.py plan --results FILE [--limit N] [--only NAME@VERSION ...] [--all]
    proofs.py run NAME@VERSION --root REGISTRY --toolchain DIR --work DIR --out FILE [--disk-cache DIR]
    proofs.py merge --into FILE --from DIR [--failed NAME@VERSION ...]

In the compiler, building a target proves it, unless the target says `proved = False`. So a run is a plain build of a
version's libraries and programs, from a small project that depends on it through this registry. `run` handles
third-party code: the workflow gives it no token and no right to write, and one machine for one version.

A version that does not build is **not** written into the results by itself. Somebody looks first: it may be our fault.
`--failed` then enters it as not building with our compiler.
"""
import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

COMPILER = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
NAME = re.compile(r"[a-z]([a-z0-9._-]*[a-z0-9])?\Z")
VERSION = re.compile(r"[A-Za-z0-9._+-]+\Z")
CONTRACT = re.compile(rb"\b(ensures|requires)\b")
MARK = re.compile(rb"#!\[\s*(total|never_panics|never_overflows)\b")
# Comments, strings and characters, where the words above mean nothing.
TEXT = re.compile(rb'''//[^\n]*|/\*.*?\*/|\bb?r(#*)".*?"\1|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\\n])\'''', re.DOTALL)
# What the scan knows that a proof takes for granted.
HATCHES = ("hatch-axioms", "hatch-unproved", "hatch-proved-false", "hatch-ffi")
CAPABILITIES = ("unsafe", "dialect")
MAX_ARCHIVE = 64 << 20
BUILD_TIME = 80 * 60


def read_json(path, default=None):
    try:
        with open(path, "rb") as f:
            return json.load(f)
    except FileNotFoundError:
        if default is None:
            raise
        return default


def listed(root):
    """(name, version, integrity) of every listed version that is not yanked."""
    out = []
    for name in sorted(os.listdir(os.path.join(root, "modules"))):
        metadata = read_json(os.path.join(root, "modules", name, "metadata.json"), {})
        yanked = metadata.get("yanked_versions") or {}
        for version in metadata.get("versions") or []:
            if version in yanked or not (NAME.match(name) and VERSION.match(version)):
                continue
            source = read_json(os.path.join(root, "modules", name, version, "source.json"))
            out.append((name, version, source["integrity"]))
    return out


def due(results, name, version, integrity):
    """Is there nothing yet about these bytes and this compiler?"""
    old = ((results.get("results") or {}).get(name) or {}).get(version)
    return not old or old.get("integrity") != integrity or old.get("compiler") != COMPILER


def plan(root, results, limit, only=(), everything=False):
    out = []
    for name, version, integrity in listed(root):
        spec = "%s@%s" % (name, version)
        if only:
            if spec in only:
                out.append(spec)
        elif everything or due(results, name, version, integrity):
            out.append(spec)
    return out[:limit]


def assumptions(root, name, version):
    found = set()
    for entry in read_json(os.path.join(root, "security", "allowlist.json"), {}).get("entries", []):
        if entry.get("module") == name and entry.get("version") == version:
            finding = str(entry.get("finding", "")).split(":")[0]
            if finding in HATCHES:
                found.add(finding)
    caps = read_json(os.path.join(root, "security", "capabilities.json"), {})
    found.update(c for c in (caps.get(name) or {}).get(version, []) if c in CAPABILITIES)
    return sorted(found)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "rattle-registry-proofs/1"})
    with urllib.request.urlopen(request, timeout=120) as response:
        data = response.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError("archive larger than %d bytes" % MAX_ARCHIVE)
    return data


def claims(archive):
    """(contract clauses, crate marks) in the archive's Rattle files. Rust-dialect files carry none.
    Comments and strings are left out; tests are not told apart."""
    contracts, marks = 0, set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tar:
        for member in tar:
            if not (member.isfile() and member.name.endswith(".rt") and member.size < MAX_ARCHIVE):
                continue
            text = TEXT.sub(b" ", tar.extractfile(member).read())
            contracts += len(CONTRACT.findall(text))
            marks.update(m.decode() for m in MARK.findall(text))
    return contracts, sorted(marks)


def project(work, root, toolchain, name, version, disk_cache=None, user=None):
    """A project that depends on the one version, through this checkout as its registry."""
    os.makedirs(work)
    with open(os.path.join(work, "MODULE.bazel"), "w") as f:
        f.write('module(name = "proof_consumer")\n\nbazel_dep(name = "%s", version = "%s")\n\n' % (name, version))
        f.write('bazel_dep(name = "rattle")\nlocal_path_override(\n    module_name = "rattle",\n    path = %s,\n)\n'
                % json.dumps(os.path.abspath(toolchain)))
    with open(os.path.join(work, ".bazelrc"), "w") as f:
        f.write("common --registry=file://%s\ncommon --registry=https://bcr.bazel.build\n" % os.path.abspath(root))
        # Nothing that a build runs has a use for the network.
        f.write("build --sandbox_default_allow_network=false\n")
        if disk_cache:
            f.write("build --disk_cache=%s\n" % os.path.abspath(disk_cache))
    open(os.path.join(work, "BUILD.bazel"), "w").close()
    if user:
        # Bazel writes its lock file and links here. The folder is for this one build.
        os.chmod(work, 0o777)
        os.chmod(os.path.join(work, "MODULE.bazel"), 0o666)


def bazel(work, *words, timeout=BUILD_TIME, user=None):
    # The build handles third-party files, so the workflow runs it as a user with no rights over this one.
    command = (["sudo", "-n", "-H", "-u", user, "--"] if user else []) + ["bazel", *words]
    try:
        p = subprocess.run(command, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "", "no end after %d minutes" % (timeout // 60)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def targets_query(name, unproved=False):
    """The libraries and programs of the version, without the hand-run ones (tests and editing helpers)."""
    kinds = 'kind("^(_library|_binary) rule$", @%s//...)' % name
    hand_run = "attr(tags, '\\bmanual\\b', $all)"
    built = "($all except %s)" % hand_run
    if unproved:
        # `proves_on_build = False` leaves the proofs to a test or a theorem that this run doesn't build.
        built = "attr(proved, 0, {0}) + attr(proves_on_build, 0, {0})".format(built)
    return "let all = %s in %s" % (kinds, built)


def run(spec, root, toolchain, work, disk_cache=None, user=None):
    name, _, version = spec.partition("@")
    if not (NAME.match(name) and VERSION.match(version)):
        raise ValueError("not a NAME@VERSION: %r" % spec)
    source = read_json(os.path.join(root, "modules", name, version, "source.json"))
    out = {"module": name, "version": version, "integrity": source["integrity"], "compiler": COMPILER,
           "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
           "assumptions": assumptions(root, name, version)}
    archive = fetch(source["url"])
    algorithm, _, wanted = source["integrity"].partition("-")
    if algorithm not in ("sha256", "sha384", "sha512") or base64.b64encode(
            hashlib.new(algorithm, archive).digest()).decode() != wanted:
        raise ValueError("the archive is not the one the registry records")
    out["contracts"], out["marks"] = claims(archive)

    shutil.rmtree(work, ignore_errors=True)
    project(work, root, toolchain, name, version, disk_cache, user)
    # If the compiler's own library doesn't load here, that is our fault, and says nothing about this version.
    code, _, errors = bazel(work, "build", "--nobuild", "@rattle//library/std", user=user)
    if code != 0:
        raise RuntimeError("the toolchain doesn't load here:\n" + "\n".join(errors.rstrip().split("\n")[-20:]))
    code, said, errors = bazel(work, "query", targets_query(name), timeout=600, user=user)
    targets = said.split() if code == 0 else []
    if code == 0 and targets:
        unproved_code, unproved, _ = bazel(work, "query", targets_query(name, unproved=True), timeout=600,
                                        user=user)
        out["targets"] = len(targets)
        out["unproved_targets"] = len(unproved.split()) if unproved_code == 0 else None
        code, _, errors = bazel(work, "build", "--color=no", "--curses=no", "--keep_going", "--", *targets,
                                 user=user)
    if code != 0 or not targets:
        out["result"] = "failed"
        out["log"] = "\n".join(errors.rstrip().split("\n")[-40:]) if errors else "no library or program found"
        return out
    some_proved = out["unproved_targets"] is not None and out["unproved_targets"] < out["targets"]
    out["result"] = "proved" if some_proved and (out["contracts"] or out["marks"]) else "builds"
    return out


def merge(into, folder, failed=()):
    """Put the new results into the file. A failure goes in only when somebody has looked and names it."""
    results = read_json(into, {})
    results.setdefault("results", {})
    kept, held = [], []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        row = read_json(os.path.join(folder, name))
        spec = "%s@%s" % (row["module"], row["version"])
        if row["result"] == "failed":
            if spec not in failed:
                held.append(spec)
                continue
            row["result"] = "not-with-this-compiler"
        entry = {k: row[k] for k in ("result", "integrity", "compiler", "date", "assumptions", "contracts", "marks",
                                     "targets", "unproved_targets") if k in row}
        entry["run"] = row.get("run")
        results["results"].setdefault(row["module"], {})[row["version"]] = entry
        kept.append(spec)
    with open(into, "w") as f:
        json.dump(results, f, indent=1, sort_keys=True)
        f.write("\n")
    return kept, held


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--root", default=".")
    p.add_argument("--results", default="site/proofs.json")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--only", default="", help="NAME@VERSION, several separated by spaces")
    p.add_argument("--all", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("spec")
    for flag in ("--root", "--toolchain", "--work", "--out"):
        r.add_argument(flag, required=True)
    r.add_argument("--disk-cache")
    r.add_argument("--run-url")
    r.add_argument("--build-user", help="run Bazel as this user, through sudo")
    m = sub.add_parser("merge")
    m.add_argument("--into", default="site/proofs.json")
    m.add_argument("--from", dest="folder", required=True)
    m.add_argument("--failed", nargs="*", default=[], help="failures that somebody has looked at")
    a = ap.parse_args(argv[1:])
    if a.command == "plan":
        results = read_json(os.path.join(a.root, a.results), {})
        print(json.dumps(plan(a.root, results, min(a.limit, 250), a.only.split(), a.all)))
    elif a.command == "run":
        row = run(a.spec, a.root, a.toolchain, a.work, a.disk_cache, a.build_user)
        row["run"] = a.run_url
        with open(a.out, "w") as f:
            json.dump(row, f, indent=1, sort_keys=True)
        print("%s: %s" % (a.spec, row["result"]))
    else:
        kept, held = merge(a.into, a.folder, a.failed)
        print("entered %d; failed and held back for a look: %s" % (len(kept), ", ".join(held) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
