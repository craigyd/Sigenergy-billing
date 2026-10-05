"""Check nothing personal is about to be published. Run before every push:

    python tools/check_public.py
    python tools/check_public.py --also yourname --also "your street"

It looks at the email your commits will carry, and at exactly what `git add -A`
would publish - tracked files plus new files that .gitignore does not exclude -
and reports:

- a commit email that is not a private GitHub "noreply" one - it is published
  on every commit and practically impossible to take back
- the same for every commit already in the history, on every branch - merging
  a pull request on GitHub's website signs the merge with your real email
  unless GitHub's "Keep my email addresses private" setting is on

- files that should never leave your machine: your settings (config.json), your
  readings (*.db), where you deploy to (deploy-linux.local.ps1), keys
- addresses on a home network, other than the placeholders the docs use
- email addresses and Windows user folders
- any extra words you pass with --also, such as your name - kept on the command
  line so the list of things to hide is not itself published

Exits 1 if it finds anything.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NEVER_PUBLISH = ["config.json", "config.json.bak", "config.json.tmp", "*.db", "*.db-wal",
                 "*.db-shm", "deploy-linux.local.ps1", ".env", "*.pem", "*.key", "id_rsa*",
                 "id_ed25519*", "*.keystore", "*.jks", "*.pfx"]

# Example addresses the README and code use on purpose.
PLACEHOLDER_ADDRESSES = {"192.168.1.100", "192.168.1.50", "10.0.0.1", "127.0.0.1", "0.0.0.0"}

LAN_ADDRESS = re.compile(
    r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3})\b")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
# Placeholders, private GitHub addresses, and GitHub's own address on web merges.
ALLOWED_EMAIL = re.compile(
    r"(?:@(?:example\.(?:com|org|net)|users\.noreply\.github\.com)|^noreply@github\.com)$", re.I)
WINDOWS_USER_FOLDER = re.compile(r"[A-Za-z]:\\+Users\\+[^\\\s\"']+", re.I)

# Third-party files bundled as-is; their own text is not ours to judge.
SKIP_CONTENT = ["static/vendor/*"]


def files_to_publish(root=HERE):
    """What `git add -A` would publish, as paths relative to the repo."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit("Not a git repository yet - run `git init` here first.")
    return sorted(p.decode("utf-8") for p in out.split(b"\0") if p)


def findings_for(path, text, also=()):
    """Every problem with one file, as readable strings."""
    found = []
    name = os.path.basename(path)
    if any(fnmatch.fnmatch(name, pattern) for pattern in NEVER_PUBLISH):
        found.append("%s: this file should never be published" % path)
        return found
    if text is None or any(fnmatch.fnmatch(path, p) for p in SKIP_CONTENT):
        return found
    for number, line in enumerate(text.splitlines(), start=1):
        for address in LAN_ADDRESS.findall(line):
            if address not in PLACEHOLDER_ADDRESSES:
                found.append("%s:%d: home network address %s" % (path, number, address))
        for email in EMAIL.findall(line):
            if not ALLOWED_EMAIL.search(email):
                found.append("%s:%d: email address %s" % (path, number, email))
        for folder in WINDOWS_USER_FOLDER.findall(line):
            found.append("%s:%d: Windows user folder %s" % (path, number, folder))
        lowered = line.lower()
        for word in also:
            if word.lower() in lowered:
                found.append("%s:%d: contains %r" % (path, number, word))
    return found


def read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except UnicodeDecodeError:
        return None          # binary - only its name is checked


def identity_problems(email):
    """The email every commit carries is published with the code - permanently.

    A scan of the files cannot see it: it lives in the commits, not in them. The
    first version of this check passed a repository whose commits would all have
    carried a work email address. Only an address GitHub hides is accepted.
    """
    if not email:
        return ["no git email is set - set this repository's to your GitHub "
                "noreply address before committing"]
    if not ALLOWED_EMAIL.search(email.strip()):
        return ["commits would be published as %s - set this repository's email to "
                "your GitHub noreply address: git config user.email "
                "<id>+<username>@users.noreply.github.com" % email.strip()]
    return []


def history_problems(root=HERE):
    """Every email already in the history - on every branch - not just the next one.

    Checking only the configured email let a commit through that GitHub itself
    made: merging a pull request on the website signs the merge with the
    account's primary email unless GitHub is told to keep it private.
    """
    try:
        out = subprocess.run(
            ["git", "log", "--all", "--format=%h%x09%an <%ae>%x09%cn <%ce>"],
            cwd=root, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []          # no commits yet
    problems = []
    for line in out.splitlines():
        commit, author, committer = line.split("\t")
        for role, who in (("author", author), ("committer", committer)):
            email = who[who.rfind("<") + 1:-1]
            if not ALLOWED_EMAIL.search(email):
                problems.append("commit %s: %s is %s - published with the history"
                                % (commit, role, who))
    return problems


def commit_email(root=HERE):
    try:
        return subprocess.run(["git", "config", "user.email"], cwd=root,
                              capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--also", action="append", default=[],
                        help="an extra word that must not appear, e.g. your name")
    args = parser.parse_args(argv)

    problems = identity_problems(commit_email()) + history_problems()
    paths = files_to_publish()
    for rel in paths:
        problems += findings_for(rel, read_text(os.path.join(HERE, rel)), args.also)

    if problems:
        print("NOT safe to publish - %d problem(s):" % len(problems))
        for problem in problems:
            print("  " + problem)
        return 1
    print("Safe to publish: checked %d files, nothing personal found." % len(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
