#!/usr/bin/env python3
"""The droplet check, run on the machine this is started on, beside the droplet until the two have agreed long enough.

The planning, the data-level merge, remote.py and the verdict are droplet_check's own. Nothing is written anywhere:
Checker runs dry, and what it would have said goes to the log and the job's summary, next to what the droplet said for
the same revision. remote.py, which handles the submitted data, gets an environment without any token.

One difference: only main's tools are ever built here, so a submitted file is only ever data. The droplet runs the tools
of an owner's branch that changes them; such a revision is shown, and not compared.

    hosted.py TARGET...          check `main:SHA` or `pr/N`
    hosted.py --event FILE       check what a finished `validate` run was about
    hosted.py --key SHA          print the key of the tools of this commit of main
    hosted.py --build SHA        build that commit's validator, ahead of any check, where no submitted file is
    hosted.py --compare FILE     read the rows from a run's log, and ask what the droplet says by now

A check needs the validator built. With --build-missing it builds what it needs itself, before it reads anything
submitted; without, it stops.

A merged pull request is replayed onto what main was then. --work and --toolchain say where to keep things.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys

import droplet_check as dc

SUMMARY_LIMIT = 900_000  # GitHub takes a mebibyte for one step's summary
MARK = "HOSTED-CHECK-RESULT "
# A row in a log: at the start of the line, or behind what `gh run view --log` puts there (job, step, time).
ROW = re.compile(r"(?:[^\t|]+\t[^\t|]*\t(?=\ufeff?\d{4}-))?(?:\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z )?" + MARK + r"(\{.*\})\s*$")


class Here:
    """Where remote.py runs, in place of a box: this machine."""
    metered = False

    def __init__(self, work, toolchain):
        self.work, self.toolchain = work, toolchain

    def reachable(self):
        return True

    def environment(self):
        base = os.path.join(self.work, "check")
        kept = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        return dict(kept,
                    DROPLET_CHECK_BASE=base,
                    DROPLET_CHECK_OUTPUT_BASES=os.path.join(base, "output"),
                    DROPLET_CHECK_DISK_CACHE=os.path.join(self.work, "bazel-disk"),
                    DROPLET_CHECK_TOOLCHAIN=self.toolchain)

    def run(self, script, bundle):
        job = os.path.join(self.work, "job")
        shutil.rmtree(job, ignore_errors=True)
        os.makedirs(job, mode=0o700)
        name = "remote-%s.py" % hashlib.sha256(script).hexdigest()
        for path, data in ((name, script), ("bundle.tar", bundle)):
            with open(os.path.join(job, path), "wb") as f:
                f.write(data)
        env = self.environment()
        for key in ("DROPLET_CHECK_BASE", "DROPLET_CHECK_OUTPUT_BASES", "DROPLET_CHECK_DISK_CACHE"):
            os.makedirs(env[key], mode=0o700, exist_ok=True)
        for sub in ("bin", "runs", "cache"):
            os.makedirs(os.path.join(env["DROPLET_CHECK_BASE"], sub), mode=0o700, exist_ok=True)
        try:
            p = subprocess.run([sys.executable, "-I", name, "run", "bundle.tar", hashlib.sha256(bundle).hexdigest()],
                               cwd=job, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=dc.BOX_TIME)
        finally:
            shutil.rmtree(job, ignore_errors=True)
        return dc.read_result(p.stdout, p.returncode, p.stderr)


def parse_target(text):
    """("main", sha) or ("pr", number), or ValueError."""
    kind, _, rest = text.partition(":" if text.startswith("main:") else "/")
    if kind == "main" and len(rest) == 40 and set(rest) <= set("0123456789abcdef"):
        return "main", rest
    if kind == "pr" and rest.isascii() and rest.isdigit() and len(rest) < 10:
        return "pr", int(rest)
    raise ValueError("not a target (main:SHA or pr/N): %r" % text)


def from_event(event, gh):
    """The targets of a finished `validate` run. The list of pull requests in the event is empty for a fork's, so the
    pull request is looked up by its head, which has to be that commit still."""
    run = event.get("workflow_run") or {}
    sha = run.get("head_sha") or ""
    if run.get("event") == "push" and run.get("head_branch") == "main":
        return [parse_target("main:" + sha)]
    if run.get("event") != "pull_request":
        return []
    owner = (((run.get("head_repository") or {}).get("owner")) or {}).get("login") or ""
    branch = run.get("head_branch") or ""
    query = dc.urllib.parse.urlencode({"state": "open", "base": "main", "head": "%s:%s" % (owner, branch)})
    return [("pr", pr["number"]) for pr in gh.pages("repos/%s/pulls?%s" % (dc.REPO, query))
            if ((pr.get("head") or {}).get("sha")) == sha]


def droplet_said(gh, sha):
    """(state, description) of the droplet's newest verdict on this commit, or None."""
    for status in gh.pages("repos/%s/commits/%s/statuses" % (dc.REPO, sha)):
        if status.get("context") == dc.CONTEXT and status.get("state") != "pending":
            return status.get("state"), status.get("description")
    return None


def droplet_comment(gh, number, sha):
    """The droplet's comment on the pull request, if it is about this revision."""
    for comment in gh.pages("repos/%s/issues/%d/comments" % (dc.REPO, number)):
        body = comment.get("body") or ""
        if (body.startswith(dc.MARKER) and "Revision `%s`" % sha[:7] in body
                and (comment.get("user") or {}).get("login") == dc.REPO.split("/")[0]):
            return body
    return None


def mains_tools(plan_pr):
    """plan_pr, but building main's tools whoever's pull request it is. `seen["branch_tools"]` says afterwards whether
    the droplet would have built the branch's own."""
    seen = {"branch_tools": False}

    def plan(pr, paths, main_sha, main_key, pr_key):
        out = plan_pr(pr, paths, main_sha, main_key, main_key)
        seen["branch_tools"] = dc.is_owner_pr(pr) and pr_key != main_key
        if out["trust"] == "owner":
            out["tools_sha"] = main_sha  # in no report of a merge, so the bytes stay the droplet's
            if seen["branch_tools"]:
                out["tools_label"] = "main's"
                out["notes"].insert(0, "This pull request changes the validator. Those changes were **not run** here.")
        return out

    return plan, seen


def names_heard(checker, said):
    """A name that the Bazel Central Registry has ends a check before there is any report to hear."""
    check_names, report = checker.check_names, dc.name_conflict_report

    def conflict_report(sha, conflicts):
        said["names"] = report(sha, conflicts)
        return said["names"]

    def names(target, sha, added, prev):
        said.pop("names", None)
        state = check_names(target, sha, added, prev)
        if state is not None:
            body = said.get("names")
            said.update(desc=dc.BCR_CONFLICT if body else dc.BCR_UNAVAILABLE, body=body)
        return state

    dc.name_conflict_report = conflict_report
    checker.check_names = names


def quoted(text):
    """A message with every line marked as one. It may hold submitted text, which must pass neither for a row nor for a
    command to the runner."""
    return "\n".join("| " + line for line in str(text).splitlines() or [""])


def named_base(comment, mirror):
    """The commit of main that the droplet's report says it merged onto, or None."""
    found = re.search(r"merge onto main \(`([0-9a-f]{7,40})`\)", comment or "")
    if not found:
        return None
    try:
        sha = mirror.rev(found.group(1))
    except dc.GitFailed:
        return None
    return sha if mirror.on_main(sha) else None


def verdict_of(here_state, here_desc, there):
    """Do the two say the same? None while the droplet has said nothing."""
    if there is None:
        return None
    return list(there) == [here_state, dc.ipv4_free(here_desc or "")[:140]]


def fingerprint(body):
    return hashlib.sha256(body.strip().encode("utf-8", "replace")).hexdigest()


def ask_droplet(row, gh):
    """Fill in a row's droplet side, as GitHub shows it now."""
    number = int(row["target"][3:]) if row["target"].startswith("pr/") else None
    there = droplet_said(gh, row["sha"])
    row["droplet"] = list(there) if there else None
    row["same_verdict"] = row["same_bytes"] = None
    if row["branch_tools"]:
        return row
    row["same_verdict"] = verdict_of(row["here"][0], row["here"][1], there)
    if number is not None and row["report_sha256"]:
        comment = droplet_comment(gh, number, row["sha"])
        if comment is not None:
            row["same_bytes"] = fingerprint(comment) == row["report_sha256"]
    return row


def built(work, key):
    """Is the validator of these tools where remote.py looks for it?"""
    return os.path.isfile(os.path.join(work, "check", "bin", key, "validate"))


def check(checker, gh, mirror, target, said, seen, need):
    """Check one target. Returns a row for the table."""
    kind, value = target
    if kind == "main":
        mirror.fetch({})
        if not mirror.on_main(value):
            raise ValueError("not a commit of main")  # its tools would be built
        name, sha, onto, item = "main", value, value, value
    else:
        item = gh.api("GET", "repos/%s/pulls/%d" % (dc.REPO, value))
        sha = item["head"]["sha"]
        mirror.fetch({value: sha})
        onto = named_base(droplet_comment(gh, value, sha), mirror)
        if onto is None and item.get("merged"):
            onto = mirror.rev(item["merge_commit_sha"] + "^1")
        if onto is None:
            onto = mirror.rev("refs/heads/main")
        name = "pr/%d" % value
    need(onto)
    said.clear()
    seen["branch_tools"] = False
    state = checker.check(name, item, onto, force=True)
    if state is None:
        raise RuntimeError("not checked: the head moved")
    body = said.get("body")
    row = {"target": name, "sha": sha, "onto": onto, "here": [state, said.get("desc")],
           "branch_tools": seen["branch_tools"], "report_sha256": fingerprint(body) if body else None}
    return ask_droplet(row, gh)


def table(rows):
    mark = {True: "yes", False: "**no**", None: "-"}
    lines = ["| target | revision | onto | here | droplet | verdict | report |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append("| %s | `%s` | `%s` | %s: %s | %s | %s | %s |" % (
            r["target"], r["sha"][:9], r["onto"][:9], r["here"][0], dc.printable(str(r["here"][1])).replace("|", "/"),
            "no verdict yet" if r["droplet"] is None else
            "%s: %s" % (r["droplet"][0], dc.printable(str(r["droplet"][1])).replace("|", "/")),
            "branch's tools" if r["branch_tools"] else mark[r["same_verdict"]], mark[r["same_bytes"]]))
    return "\n".join(lines) + "\n"


def rows_of(text):
    """The rows in a log, the last one for each target and revision."""
    out = {}
    for line in text.split("\n"):
        found = ROW.match(line)
        if found:
            row = json.loads(found.group(1))
            out[(row["target"], row["sha"])] = row
    return list(out.values())


def on_main(mirror, sha):
    mirror.fetch({})
    if not (re.fullmatch(r"[0-9a-f]{40}", sha) and mirror.on_main(sha)):
        raise ValueError("not a commit of main")  # its tools would be built
    return sha


def build(work, toolchain, mirror, sha):
    """Build the validator of a commit of main where remote.py looks for it, so that a check finds it built. A first
    build proves what it depends on and can take far longer than remote.py allows one."""
    key = mirror.tools_key(sha)
    os.environ.update(Here(work, toolchain).environment())  # remote reads its folders when imported
    import remote
    run = remote.sh

    def untimed(cmd, cwd=None, env=None, timeout=1800):
        return run(cmd, cwd=cwd, env=env, timeout=None if cmd[0] == "bazel" else timeout)

    remote.sh = untimed
    try:
        got = remote.build(mirror.archive(sha), key, os.path.join(remote.BASE, "src-main"),
                           os.path.join(remote.OUTPUT_BASES, "registry-check"))
    finally:
        remote.sh = run
    print(quoted(got["log"] or "validator of main %s ready (%s)" % (sha[:7], key)), flush=True)
    return got["ok"]


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("targets", nargs="*")
    ap.add_argument("--event", help="the event file of a finished `validate` run")
    ap.add_argument("--key", metavar="SHA", help="print the key of the tools of this commit of main")
    ap.add_argument("--build", metavar="SHA", help="build that commit's validator")
    ap.add_argument("--build-missing", action="store_true", help="build a validator that a check needs and lacks")
    ap.add_argument("--compare", help="a log with rows of earlier runs")
    ap.add_argument("--work", default=os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "hosted-check"))
    ap.add_argument("--toolchain", default=os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "rattle", "rattle"))
    a = ap.parse_args(argv[1:])
    os.umask(0o077)
    gh = dc.GitHub()
    if a.compare:
        with open(a.compare, encoding="utf-8", errors="replace") as f:
            rows = [ask_droplet(r, gh) for r in rows_of(f.read())]
        print(table(rows), end="")
        return 1 if differs(rows) else 0
    os.makedirs(a.work, mode=0o700, exist_ok=True)
    mirror = dc.Mirror(os.path.join(a.work, "repo.git"))
    if a.key:
        print(mirror.tools_key(on_main(mirror, a.key)))
        return 0
    if a.build:
        return 0 if build(a.work, a.toolchain, mirror, on_main(mirror, a.build)) else 1
    if a.event:
        with open(a.event, "rb") as f:
            targets = from_event(json.load(f), gh)
    else:
        targets = [parse_target(t) for word in a.targets for t in word.split()]
    if not targets:
        print("nothing to check")
        return 0

    said, reports = {}, []
    real = dc.comment_body

    def heard(plan, state, desc, notes, blocks, sections=None):
        body = real(plan, state, desc, notes, blocks, sections)
        said.update(desc=desc, body=body)
        return body

    def log(text):
        print(quoted(text), flush=True)

    def need(sha):
        if built(a.work, mirror.tools_key(sha)):
            return
        if not a.build_missing:
            raise RuntimeError("the validator of main %s isn't built yet (workflow `hosted validator`); "
                               "run this again once it is" % sha[:7])
        if not build(a.work, a.toolchain, mirror, sha):
            raise RuntimeError("the validator of main %s did not build" % sha[:7])

    dc.comment_body = heard
    dc.plan_pr, seen = mains_tools(dc.plan_pr)
    db = dc.open_db(os.path.join(a.work, "state", "check.db"))
    checker = dc.Checker(gh, Here(a.work, a.toolchain), mirror, db, log=log, dry_run=True)
    names_heard(checker, said)
    rows, failed = [], False
    # The runner takes commands from a step's output, some from anywhere in a line. Submitted text is in this output.
    stop = secrets.token_hex(16) if os.environ.get("GITHUB_ACTIONS") == "true" else None
    if stop:
        print("::stop-commands::" + stop, flush=True)
    try:
        for target in targets:
            try:
                row = check(checker, gh, mirror, target, said, seen, need)
            except Exception as e:  # noqa: BLE001 - one target must not stop the others
                log("%s %s: %s: %s" % (target[0], target[1], type(e).__name__, dc.printable(str(e))))
                failed = True
                continue
            rows.append(row)
            reports.append(said.get("body") or "")
            print(MARK + json.dumps(row, sort_keys=True), flush=True)
    finally:
        if stop:
            print("::%s::" % stop, flush=True)
    text = table(rows) + "\n" + "\n\n".join(reports)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text.encode("utf-8", "replace")[:SUMMARY_LIMIT].decode("utf-8", "ignore"))
    # A difference is the finding this is here to make, so it turns the run red.
    return 1 if failed or differs(rows) else 0


def differs(rows):
    return any(r["same_verdict"] is False or r["same_bytes"] is False for r in rows)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
