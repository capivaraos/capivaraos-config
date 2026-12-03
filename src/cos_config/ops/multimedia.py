"""Complete multimedia support on the Fedora family.

Steps, always run in this order and each skipped when already done:

  rpmfusion  RPM Fusion free + nonfree release packages, each checked
             against its RPM Fusion key before anything is installed
  openh264   Cisco's OpenH264 repository (shipped with Fedora, may be off)
  codecs     full FFmpeg (swap of ffmpeg-free) + GStreamer plugins
  flathub    Flathub system remote, without Fedora's filter

Checked against Fedora 45 + RPM Fusion: only the FFmpeg swap uses
--allowerasing (it replaces the 8 "-free" libraries one for one). Every
other step fails instead of removing packages.
"""

import os
import subprocess
import tempfile

from . import common

STEPS = ("rpmfusion", "openh264", "codecs", "flathub")
NEEDS_RPMFUSION = ("codecs",)

RPMFUSION_URL = "https://mirrors.rpmfusion.org/{kind}/fedora/rpmfusion-{kind}-release-{rel}.noarch.rpm"
# RPM Fusion signing keys: the fingerprints published at
# https://rpmfusion.org/keys, the key files from Fedora's distribution-gpg-keys.
# Check both against a new Fedora release: if RPM Fusion moves to new keys,
# the step refuses to run until they are updated here.
RPMFUSION_KINDS = ("free", "nonfree")
RPMFUSION_FINGERPRINTS = {
    "free": "e9a491a3de247814e7e067eae06f8ecdd651ff2e",
    "nonfree": "79bdb88f9bbf73910fd4095b6a2af96194843c65",
}
RPMFUSION_KEYS_PACKAGE = "distribution-gpg-keys"
RPMFUSION_KEY_FILE = ("/usr/share/distribution-gpg-keys/rpmfusion/"
                      "RPM-GPG-KEY-rpmfusion-{kind}-fedora-2020")
# Where the helper downloads and checks the packages: root-only, and not
# taken from TMPDIR.
RPMFUSION_WORK_PARENT = "/run"
FLATHUB_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
OPENH264_REPO = "fedora-cisco-openh264"
GSTREAMER = (
    "gstreamer1-plugins-bad-freeworld",
    "gstreamer1-plugins-ugly",
    "gstreamer1-plugin-libav",
    "gstreamer1-plugin-openh264",
    "gstreamer1-plugin-dav1d",
)
CODEC_MARKERS = ("ffmpeg-libs", "gstreamer1-plugins-bad-freeworld", "gstreamer1-plugins-ugly")


# ---- parsing (pure) --------------------------------------------------------
def parse_enabled_repos(repo_list):
    """Repo ids from `dnf repo list --enabled` (first column, header skipped)."""
    ids = []
    for line in repo_list.splitlines():
        cols = line.split()
        if cols and cols[0] != "repo":
            ids.append(cols[0])
    return ids


def parse_flathub_filtered(remotes):
    """From `flatpak remotes --system --columns=name,filter`:
    None when there is no flathub remote, else whether it is filtered."""
    for line in remotes.splitlines():
        cols = line.split(None, 1)
        if cols and cols[0] == "flathub":
            return len(cols) > 1 and cols[1].strip() not in ("", "-")
    return None


def plan(requested, done):
    """Steps to run, in order: *requested* minus *done*, plus RPM Fusion when
    a step needs it and it is not there yet."""
    requested = set(requested)
    unknown = requested - set(STEPS)
    if unknown or not requested:
        raise common.ValidationError(f"steps must be among {', '.join(STEPS)}")
    if requested & set(NEEDS_RPMFUSION) and "rpmfusion" not in done:
        requested.add("rpmfusion")
    return [s for s in STEPS if s in requested and s not in done]


def rpmfusion_file(kind, release):
    return f"rpmfusion-{kind}-release-{release}.noarch.rpm"


def rpmfusion_description(release):
    """Shell commands equivalent to enable_rpmfusion(), shown before applying."""
    lines = [f"sudo dnf install -y {RPMFUSION_KEYS_PACKAGE}",
             "cd \"$(mktemp -d)\""]
    for kind in RPMFUSION_KINDS:
        rpm = rpmfusion_file(kind, release)
        lines += [
            f"curl -fL --proto =https -o {rpm} {RPMFUSION_URL.format(kind=kind, rel=release)}",
            f"rpmkeys --dbpath \"$PWD/{kind}\" --import {RPMFUSION_KEY_FILE.format(kind=kind)}",
            f"rpmkeys --dbpath \"$PWD/{kind}\" --list"
            f"   # exactly one line: {RPMFUSION_FINGERPRINTS[kind]} ...",
            f"rpmkeys --dbpath \"$PWD/{kind}\" -K {rpm}"
            f"   # {rpm}: digests signatures OK",
            f"rpm --dbpath \"$PWD/{kind}\" -qp --qf '%{{NAME}} %{{VERSION}} %{{ARCH}}\\n' {rpm}"
            f"   # rpmfusion-{kind}-release {release} noarch",
        ]
    lines.append("sudo dnf install -y "
                 + " ".join("./" + rpmfusion_file(k, release) for k in RPMFUSION_KINDS))
    return lines


def check_key_list(listing, fingerprint):
    """`rpmkeys --list` of a keyring must show exactly the key *fingerprint*."""
    lines = [line for line in listing.splitlines() if line.strip()]
    return len(lines) == 1 and lines[0].split()[0].lower() == fingerprint.lower()


def check_signature_output(output, path):
    """`rpmkeys -K` must report both digests and signatures OK for *path*."""
    return output.strip() == f"{path}: digests signatures OK"


def check_package_identity(nva, kind, release):
    """NAME VERSION ARCH of the file must be the release package for *kind*."""
    return nva.strip() == f"rpmfusion-{kind}-release {release} noarch"


def step_commands(step, release, installed):
    """Commands for the steps other than rpmfusion (see enable_rpmfusion)."""
    if step == "openh264":
        return [["dnf", "config-manager", "setopt", f"{OPENH264_REPO}.enabled=1"]]
    if step == "codecs":
        cmds = []
        if not installed("ffmpeg-libs"):
            # The one place --allowerasing is used: full FFmpeg replaces the
            # "-free" libraries one for one (RPM Fusion's documented step).
            if installed("ffmpeg-free"):
                cmds.append(["dnf", "swap", "-y", "ffmpeg-free", "ffmpeg", "--allowerasing"])
            else:
                cmds.append(["dnf", "install", "-y", "ffmpeg", "--allowerasing"])
        cmds.append(["dnf", "install", "-y", *GSTREAMER])
        return cmds
    if step == "flathub":
        return [["flatpak", "remote-add", "--system", "--if-not-exists", "flathub", FLATHUB_URL],
                ["flatpak", "remote-modify", "--system", "--no-filter", "--enable", "flathub"]]
    raise common.ValidationError(f"unknown step {step!r}")


# ---- reading the machine (unprivileged) ------------------------------------
def _out(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def is_installed(package):
    try:
        return subprocess.run(["rpm", "-q", "--quiet", package], timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def fedora_release():
    rel = _out(["rpm", "-E", "%fedora"]).strip()
    if not rel.isdigit():
        raise RuntimeError(f"could not find the Fedora release (got {rel!r})")
    return rel


def state():
    """{step: done?} for this machine."""
    return {
        "rpmfusion": is_installed("rpmfusion-free-release") and is_installed("rpmfusion-nonfree-release"),
        "openh264": OPENH264_REPO in parse_enabled_repos(_out(["dnf", "repo", "list", "--enabled"])),
        "codecs": all(is_installed(p) for p in CODEC_MARKERS),
        "flathub": parse_flathub_filtered(
            _out(["flatpak", "remotes", "--system", "--columns=name,filter"])) is False,
    }


def describe(steps, installed=is_installed, release="$(rpm -E %fedora)"):
    """Equivalent shell commands for *steps*, shown before applying."""
    lines = []
    for step in steps:
        if step == "rpmfusion":
            lines += rpmfusion_description(release)
            continue
        for argv in step_commands(step, release, installed):
            lines.append("sudo " + " ".join(argv))
    return lines


# ---- RPM Fusion (root) -----------------------------------------------------
def _c_locale(argv):
    """run_cmd with the C locale, for output that is compared as text."""
    return common.run_cmd(argv, env={**os.environ, "LC_ALL": "C"})


def verify_release(kind, path, release, work, run=_c_locale):
    """Check the downloaded release package *path* for *kind*: signed by the
    RPM Fusion key with the pinned fingerprint, checked against a keyring
    that holds that key only, and named as expected. Raises RuntimeError."""
    db = os.path.join(work, f"keyring-{kind}")
    os.mkdir(db, 0o700)
    fingerprint = RPMFUSION_FINGERPRINTS[kind]
    run(["rpmkeys", "--dbpath", db, "--import", RPMFUSION_KEY_FILE.format(kind=kind)])
    if not check_key_list(run(["rpmkeys", "--dbpath", db, "--list"]), fingerprint):
        raise RuntimeError(f"the RPM Fusion {kind} key is not the expected one ({fingerprint})")
    try:
        signed = check_signature_output(run(["rpmkeys", "--dbpath", db, "-K", path]), path)
    except RuntimeError:  # rpmkeys exits 1 when the check fails
        signed = False
    if not signed:
        raise RuntimeError(f"the RPM Fusion {kind} package is not signed with its key")
    nva = run(["rpm", "--dbpath", db, "-qp", "--qf", "%{NAME} %{VERSION} %{ARCH}", path])
    if not check_package_identity(nva, kind, release):
        raise RuntimeError(f"the RPM Fusion {kind} package is not rpmfusion-{kind}-release "
                           f"for Fedora {release} (got {nva.strip()!r})")


def enable_rpmfusion(release, run=common.run_cmd, verify=verify_release,
                     parent=RPMFUSION_WORK_PARENT):
    """Download both release packages, verify each, then install them.
    Stops (RuntimeError) on the first failure; nothing is installed unless
    both packages pass."""
    try:
        run(["dnf", "install", "-y", RPMFUSION_KEYS_PACKAGE])
    except RuntimeError as exc:
        raise RuntimeError(f"could not get the RPM Fusion keys.\n{exc}") from None
    with tempfile.TemporaryDirectory(prefix="cos-config-rpmfusion-", dir=parent) as work:
        paths = {}
        for kind in RPMFUSION_KINDS:
            paths[kind] = os.path.join(work, rpmfusion_file(kind, release))
            try:
                run(["curl", "-fsSL", "--proto", "=https", "--connect-timeout", "30",
                     "--max-time", "300", "-o", paths[kind],
                     RPMFUSION_URL.format(kind=kind, rel=release)])
            except RuntimeError as exc:
                raise RuntimeError(
                    f"could not download the RPM Fusion packages.\n{exc}") from None
        for kind in RPMFUSION_KINDS:
            try:
                verify(kind, paths[kind], release, work)
            except (RuntimeError, OSError) as exc:
                raise RuntimeError(
                    f"the RPM Fusion packages could not be verified: {exc}") from None
        run(["dnf", "install", "-y", *(paths[k] for k in RPMFUSION_KINDS)])


# ---- helper entry point (root) ---------------------------------------------
def helper_main(argv):
    """argv: ["enable", STEP, ...]."""
    if len(argv) < 2 or argv[0] != "enable":
        raise common.ValidationError("usage: enable STEP...")
    current = state()
    done = {s for s, ok in current.items() if ok}
    steps = plan(argv[1:], done)
    release = fedora_release() if "rpmfusion" in steps else None
    for step in steps:
        if step == "rpmfusion":
            enable_rpmfusion(release)
        else:
            for cmd in step_commands(step, release, is_installed):
                common.run_cmd(cmd)
        print(f"step {step}: done", flush=True)
