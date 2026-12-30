#!/bin/sh
# Add the Rattle Registry to a Bazel project.
#
#   sh install.sh                      # add the registry to .bazelrc
#   sh install.sh rattle_crypto        # ...and a bazel_dep for one module
#   sh install.sh rattle_crypto@0.3.0  # ...at a version you pick
#   sh install.sh --dry-run ...        # print what would change, change nothing
#
# This does two small, reversible things: it appends two `common --registry`
# lines to .bazelrc, and optionally a `bazel_dep` line per module you name. It
# never rewrites a line it did not write, and it is safe to run twice.
#
# You do not need this script. It is two lines in .bazelrc and one per
# dependency, and doing it by hand is a perfectly good idea --- piping a
# downloaded script into a shell is a habit worth not having. The two lines are
# printed at the end so you can just copy them.

set -eu

REGISTRY="https://rattle.onle.gs"
CENTRAL="https://bcr.bazel.build"
DRY_RUN=0
MODULES=""

say()  { printf '%s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|-n) DRY_RUN=1 ;;
    --registry)   shift; [ $# -gt 0 ] || die "--registry needs a URL"; REGISTRY="$1" ;;
    -h|--help)
      sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    -*) die "unknown option: $1" ;;
    *)  MODULES="$MODULES $1" ;;
  esac
  shift
done

[ -f MODULE.bazel ] || die "no MODULE.bazel here. Run this from the root of a Bazel project."

# --- .bazelrc -------------------------------------------------------------
#
# Order is lookup order, so this registry goes first and the central registry
# stays for rules_cc and friends. Bazel asks them in this order for each version
# by itself. An existing line for either is left alone.

touch .bazelrc
added_rc=0

add_rc_line() {
  line="$1"
  if grep -qF -- "$line" .bazelrc 2>/dev/null; then
    say "  already present  $line"
  elif [ "$DRY_RUN" -eq 1 ]; then
    say "  would add        $line"
    added_rc=1
  else
    printf '%s\n' "$line" >> .bazelrc
    say "  added            $line"
    added_rc=1
  fi
}

say ".bazelrc"
if ! grep -q -- "--registry" .bazelrc 2>/dev/null; then
  [ "$DRY_RUN" -eq 1 ] || printf '\n# Rattle Registry --- %s\n' "$REGISTRY" >> .bazelrc
fi
add_rc_line "common --registry=$REGISTRY"
add_rc_line "common --registry=$CENTRAL"

# --- the rattle override --------------------------------------------------
#
# Not added automatically: the path depends on where the reader keeps their
# Rattle checkout, and guessing it would produce a build that fails confusingly
# rather than one that fails clearly.

if ! grep -q 'module_name = "rattle"' MODULE.bazel 2>/dev/null; then
  say ""
  say "MODULE.bazel has no rattle override. Rattle is in no registry, and a fresh"
  say "clone has no compiler until ./bootstrap.sh has run, so it needs one. Add:"
  say ""
  say '    bazel_dep(name = "rattle")'
  say '    local_path_override('
  say '        module_name = "rattle",'
  say '        path = "../rattle/rattle",   # wherever your checkout is'
  say '    )'
  say ""
  say "It must be in YOUR MODULE.bazel: bzlmod honours overrides only from the"
  say "root module, so a dependency's own override of rattle is ignored."
fi

# --- bazel_dep lines ------------------------------------------------------

if [ -n "$MODULES" ]; then
  say ""
  say "MODULE.bazel"
  for spec in $MODULES; do
    name="${spec%@*}"
    version="${spec#*@}"
    [ "$version" = "$spec" ] && version=""

    if grep -q "bazel_dep(name = \"$name\"" MODULE.bazel 2>/dev/null; then
      say "  already present  $name"
      continue
    fi

    # Ask the registry which versions there are and which were yanked.
    meta="$REGISTRY/modules/$name/metadata.json"
    if command -v curl >/dev/null 2>&1; then
      body=$(curl -fsSL "$meta" 2>/dev/null) || body=""
    elif command -v wget >/dev/null 2>&1; then
      body=$(wget -qO- "$meta" 2>/dev/null) || body=""
    elif [ -z "$version" ]; then
      die "need curl or wget to look up a version, or name one as $name@<version>"
    else
      body=""
    fi
    if [ -z "$body" ] && [ -n "$version" ]; then
      say "  warning: couldn't read $meta, so couldn't check whether $name@$version was yanked"
    fi
    # Without spaces and line breaks, a yanked version is the one written `"V":`.
    flat=$(printf '%s' "$body" | tr -d ' \n\r\t')

    if [ -z "$version" ]; then
      [ -n "$body" ] || die "no module named $name in this registry. See $REGISTRY/"
      # The versions are in order; the newest one that wasn't yanked is meant.
      for v in $(printf '%s' "$flat" \
        | sed -n 's/.*"versions":\[\([^]]*\)\].*/\1/p' \
        | tr ',' '\n' | tr -d '"'); do
        case $flat in
          *"\"$v\":"*) ;;
          *) version=$v ;;
        esac
      done
      [ -n "$version" ] || die "$name has no published version that isn't yanked"
    else
      case $flat in
        *"\"$version\":"*)
          pattern=$(printf '%s' "$version" | sed 's/[.+]/\\&/g')
          why=$(printf '%s' "$body" | tr '\n' ' ' \
            | sed -nE "s/.*\"$pattern\"[[:space:]]*:[[:space:]]*\"(([^\"\\\\]|\\\\.)*)\".*/\1/p" | tr -d '[:cntrl:]')
          die "$name@$version was yanked: ${why:-see $REGISTRY/}
If a MODULE.bazel.lock from before the yank has it, Bazel still takes it; this says so:
    bazel mod deps --lockfile_mode=refresh" ;;
      esac
    fi

    line="bazel_dep(name = \"$name\", version = \"$version\")"
    if [ "$DRY_RUN" -eq 1 ]; then
      say "  would add        $line"
    else
      printf '%s\n' "$line" >> MODULE.bazel
      say "  added            $line"
    fi
  done
fi

say ""
if [ "$DRY_RUN" -eq 1 ]; then
  say "Dry run --- nothing was changed."
else
  say "Done. Run 'bazel build //...' to resolve."
fi
say ""
say "For reference, the whole of it is these two lines in .bazelrc:"
say ""
say "    common --registry=$REGISTRY"
say "    common --registry=$CENTRAL"
