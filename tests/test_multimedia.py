import os
import tempfile
import unittest
from unittest import mock

from cos_config.ops import common, multimedia as mm

def installed_set(*names):
    return lambda pkg: pkg in names


class ParseTest(unittest.TestCase):
    def test_enabled_repos(self):
        out = ("repo id                repo name\n"
               "fedora                 Fedora 45 - x86_64\n"
               "fedora-cisco-openh264  Fedora 45 openh264 (From Cisco) - x86_64\n")
        self.assertEqual(mm.parse_enabled_repos(out), ["fedora", "fedora-cisco-openh264"])

    def test_flathub_filter(self):
        self.assertTrue(mm.parse_flathub_filtered(
            "fedora\t-\nflathub\t/usr/share/flatpak/fedora-flathub.filter\n"))
        self.assertFalse(mm.parse_flathub_filtered("flathub\t-\n"))
        self.assertFalse(mm.parse_flathub_filtered("flathub\n"))
        self.assertIsNone(mm.parse_flathub_filtered("fedora\t-\n"))


class PlanTest(unittest.TestCase):
    def test_order_and_skip_done(self):
        self.assertEqual(mm.plan(["flathub", "openh264"], set()), ["openh264", "flathub"])
        self.assertEqual(mm.plan(["openh264", "flathub"], {"openh264"}), ["flathub"])

    def test_rpmfusion_added_when_needed(self):
        self.assertEqual(mm.plan(["codecs"], set()), ["rpmfusion", "codecs"])
        self.assertEqual(mm.plan(["codecs"], {"rpmfusion"}), ["codecs"])

    def test_rejects_unknown_or_empty(self):
        for bad in ([], ["codecs", "--allowerasing"], ["rm"], ["hwaccel"]):
            with self.assertRaises(common.ValidationError):
                mm.plan(bad, set())


class CommandsTest(unittest.TestCase):
    def test_allowerasing_only_for_ffmpeg(self):
        everything = installed_set()
        for step in mm.STEPS:
            if step == "rpmfusion":
                continue
            for cmd in mm.step_commands(step, "45", everything):
                if "--allowerasing" in cmd:
                    self.assertEqual(step, "codecs")
                    self.assertIn("ffmpeg", cmd)

    def test_codecs_swap_or_install(self):
        swap = mm.step_commands("codecs", "45", installed_set("ffmpeg-free"))[0]
        self.assertEqual(swap[:3], ["dnf", "swap", "-y"])
        fresh = mm.step_commands("codecs", "45", installed_set())[0]
        self.assertEqual(fresh[:4], ["dnf", "install", "-y", "ffmpeg"])
        done = mm.step_commands("codecs", "45", installed_set("ffmpeg-libs"))
        self.assertEqual(len(done), 1)  # only the GStreamer plugins
        self.assertEqual(done[0][:3], ["dnf", "install", "-y"])

    def test_rpmfusion_has_no_direct_command(self):
        # Installed only through enable_rpmfusion(), after verification.
        with self.assertRaises(common.ValidationError):
            mm.step_commands("rpmfusion", "45", installed_set())

    def test_rpmfusion_description(self):
        lines = mm.describe(["rpmfusion"], installed=installed_set(), release="45")
        text = "\n".join(lines)
        self.assertEqual(lines[0], "sudo dnf install -y distribution-gpg-keys")
        self.assertIn("https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-45.noarch.rpm", text)
        self.assertIn("https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-45.noarch.rpm", text)
        for kind, fpr in mm.RPMFUSION_FINGERPRINTS.items():
            self.assertIn(fpr, text)
            self.assertIn(f"-K rpmfusion-{kind}-release-45.noarch.rpm", text)
        self.assertEqual(lines[-1], "sudo dnf install -y ./rpmfusion-free-release-45.noarch.rpm "
                                    "./rpmfusion-nonfree-release-45.noarch.rpm")
        self.assertNotIn("https://", lines[-1])
        self.assertNotIn("/tmp/", text)
        self.assertIn("--proto =https", text)
        self.assertIn("# rpmfusion-free-release 45 noarch", text)

    def test_describe_prefixes_sudo(self):
        lines = mm.describe(["openh264", "flathub"], installed=installed_set())
        self.assertEqual(lines[0], "sudo dnf config-manager setopt fedora-cisco-openh264.enabled=1")
        self.assertTrue(all(line.startswith("sudo ") for line in lines))


FREE = mm.RPMFUSION_FINGERPRINTS["free"]
NONFREE = mm.RPMFUSION_FINGERPRINTS["nonfree"]


class ChecksTest(unittest.TestCase):
    def test_key_list(self):
        self.assertTrue(mm.check_key_list(f"{FREE} public key RPM Fusion free\n", FREE))
        self.assertTrue(mm.check_key_list(f"{FREE.upper()} RPM Fusion\n", FREE))
        self.assertFalse(mm.check_key_list("", FREE))
        self.assertFalse(mm.check_key_list(f"{NONFREE} RPM Fusion nonfree\n", FREE))
        self.assertFalse(mm.check_key_list(f"{FREE} a\n{NONFREE} b\n", FREE))
        self.assertFalse(mm.check_key_list(f"{FREE[-16:]} short id\n", FREE))

    def test_signature_output(self):
        path = "/w/rpmfusion-free-release-45.noarch.rpm"
        self.assertTrue(mm.check_signature_output(f"{path}: digests signatures OK\n", path))
        for bad in (f"{path}: digests OK\n", f"{path}: digests SIGNATURES NOT OK\n",
                    "/other.rpm: digests signatures OK\n", ""):
            self.assertFalse(mm.check_signature_output(bad, path), bad)

    def test_package_identity(self):
        self.assertTrue(mm.check_package_identity("rpmfusion-free-release 45 noarch", "free", "45"))
        for bad in ("rpmfusion-nonfree-release 45 noarch", "rpmfusion-free-release 44 noarch",
                    "rpmfusion-free-release 45 x86_64", "other-package 45 noarch", ""):
            self.assertFalse(mm.check_package_identity(bad, "free", "45"), bad)


class VerifyReleaseTest(unittest.TestCase):
    def run_verify(self, listing, check, nva, kind="free", fail_on=None):
        """*check* is the `rpmkeys -K` output, with {p} for the file path;
        the command containing *fail_on* exits non-zero."""
        calls = []
        with tempfile.TemporaryDirectory() as work:
            path = os.path.join(work, f"rpmfusion-{kind}-release-45.noarch.rpm")

            def fake(argv):
                calls.append(argv)
                if fail_on in argv:
                    raise RuntimeError(f"{fail_on} exited with 1")
                if "--list" in argv:
                    return listing
                if "-K" in argv:
                    return check.format(p=path)
                if "-qp" in argv:
                    return nva
                return ""

            mm.verify_release(kind, path, "45", work, run=fake)
        return calls

    def test_genuine_passes_with_isolated_keyring(self):
        calls = self.run_verify(f"{FREE} RPM Fusion free\n", "{p}: digests signatures OK\n",
                                "rpmfusion-free-release 45 noarch")
        dbs = {argv[argv.index("--dbpath") + 1] for argv in calls}
        self.assertEqual(len(dbs), 1)
        self.assertTrue(dbs.pop().endswith("keyring-free"))
        self.assertIn(mm.RPMFUSION_KEY_FILE.format(kind="free"), calls[0])

    def test_refusals(self):
        good_list = f"{FREE} RPM Fusion free\n"
        good_nva = "rpmfusion-free-release 45 noarch"
        cases = {
            "unsigned": (good_list, "{p}: digests OK", good_nva),
            "two keys": (good_list + f"{NONFREE} x\n", "{p}: digests signatures OK", good_nva),
            "wrong key": (f"{NONFREE} x\n", "{p}: digests signatures OK", good_nva),
            "wrong name": (good_list, "{p}: digests signatures OK", "rpmfusion-nonfree-release 45 noarch"),
            "old release": (good_list, "{p}: digests signatures OK", "rpmfusion-free-release 44 noarch"),
        }
        for name, (listing, check, nva) in cases.items():
            with self.subTest(name), self.assertRaises(RuntimeError):
                self.run_verify(listing, check, nva)

    def test_rpmkeys_failures(self):
        good = (f"{FREE} RPM Fusion free\n", "{p}: digests signatures OK", "rpmfusion-free-release 45 noarch")
        with self.assertRaisesRegex(RuntimeError, "not signed with its key"):
            self.run_verify(*good, fail_on="-K")  # wrong key: rpmkeys -K exits 1
        with self.assertRaises(RuntimeError):
            self.run_verify(*good, fail_on="--import")  # key file missing


class EnableRpmfusionTest(unittest.TestCase):
    def run_enable(self, fail_on=None, bad_kind=None, ran=None):
        ran = [] if ran is None else ran

        def fake_run(argv):
            ran.append(argv)
            if fail_on and argv[0] == fail_on:
                raise RuntimeError(f"{fail_on} failed")
            return ""

        def fake_verify(kind, path, release, work):
            self.assertTrue(path.startswith(work))
            if kind == bad_kind:
                raise RuntimeError("not signed")

        with tempfile.TemporaryDirectory() as parent:
            mm.enable_rpmfusion("45", run=fake_run, verify=fake_verify, parent=parent)
        return ran

    def test_order(self):
        ran = self.run_enable()
        self.assertEqual(ran[0], ["dnf", "install", "-y", "distribution-gpg-keys"])
        self.assertEqual([a[0] for a in ran[1:3]], ["curl", "curl"])
        self.assertIn("=https", ran[1])
        self.assertEqual(ran[3][:3], ["dnf", "install", "-y"])
        self.assertEqual([os.path.basename(p) for p in ran[3][3:]],
                         ["rpmfusion-free-release-45.noarch.rpm",
                          "rpmfusion-nonfree-release-45.noarch.rpm"])

    def test_nothing_installed_on_failure(self):
        for kwargs in ({"bad_kind": "free"}, {"bad_kind": "nonfree"}, {"fail_on": "curl"}):
            with self.subTest(**kwargs):
                ran = []
                with self.assertRaises(RuntimeError):
                    self.run_enable(ran=ran, **kwargs)
                self.assertTrue(ran)
                installs = [a for a in ran if a[:2] == ["dnf", "install"] and len(a) > 4]
                self.assertEqual(installs, [])

    def test_no_keys_package(self):
        with self.assertRaisesRegex(RuntimeError, "keys"):
            self.run_enable(fail_on="dnf")


class HelperTest(unittest.TestCase):
    def test_argument_shapes(self):
        for bad in ([], ["enable"], ["install", "codecs"]):
            with self.assertRaises(common.ValidationError):
                mm.helper_main(bad)

    def test_runs_planned_steps_in_order(self):
        state = dict.fromkeys(mm.STEPS, False)
        state["openh264"] = True
        ran = []
        with mock.patch.object(mm, "state", return_value=state), \
                mock.patch.object(mm, "fedora_release", return_value="45"), \
                mock.patch.object(mm, "is_installed", return_value=False), \
                mock.patch.object(common, "run_cmd", side_effect=lambda c: ran.append(c)):
            mm.helper_main(["enable", "flathub", "openh264"])
        self.assertEqual(ran[0][:3], ["flatpak", "remote-add", "--system"])
        self.assertEqual(len(ran), 2)  # openh264 already on, flathub = 2 commands

    def test_rpmfusion_goes_through_verification(self):
        state = dict.fromkeys(mm.STEPS, False)
        enabled, ran = [], []
        with mock.patch.object(mm, "state", return_value=state), \
                mock.patch.object(mm, "fedora_release", return_value="45"), \
                mock.patch.object(mm, "is_installed", return_value=False), \
                mock.patch.object(mm, "enable_rpmfusion", side_effect=enabled.append), \
                mock.patch.object(common, "run_cmd", side_effect=lambda c: ran.append(c)):
            mm.helper_main(["enable", "codecs"])
        self.assertEqual(enabled, ["45"])
        self.assertFalse(any("rpmfusion" in " ".join(c) for c in ran))

    def test_rpmfusion_skipped_when_installed(self):
        state = dict.fromkeys(mm.STEPS, False)
        state["rpmfusion"] = True
        with mock.patch.object(mm, "state", return_value=state), \
                mock.patch.object(mm, "is_installed", return_value=False), \
                mock.patch.object(mm, "enable_rpmfusion") as enable, \
                mock.patch.object(common, "run_cmd"):
            mm.helper_main(["enable", "codecs"])
        enable.assert_not_called()


if __name__ == "__main__":
    unittest.main()
