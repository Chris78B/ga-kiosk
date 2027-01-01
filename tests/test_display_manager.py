"""Run with python3 -m unittest discover -s tests -v (Linux with Bash)."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "groupalarm-install.sh"


class DisplayManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.units = self.root / "units"
        self.units.mkdir()
        self.unit = self.units / "lightdm.service"
        self.unit.write_text("[Service]\nExecStart=/usr/sbin/lightdm\n")
        self.alias = self.units / "display-manager.service"
        self.alias.symlink_to(self.units / "gdm.service")
        self.default = self.root / "default-display-manager"
        self.default.write_text("/usr/sbin/gdm3\n")
        self.calls = self.root / "calls"
        self.selection = self.root / "selection"
        self.tool("lightdm", "exit 0")
        self.tool("systemctl", 'echo "$*" >> "$CALLS"\n'
                  'case "$1" in show) printf "%s\\n" "$UNIT";; '
                  'daemon-reload) exit 0;; *) exit 99;; esac')
        self.tool("debconf-set-selections", 'cat > "$SELECTION"')
        source = INSTALLER.read_text()
        self.function = source.split("configure_default_display_manager() {", 1)[1]
        self.function = "configure_default_display_manager() {" + self.function.split(
            "\nconfigure_sudoers()", 1)[0]
        self.function = self.function.replace(
            "/etc/X11/default-display-manager", str(self.default))

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def run_fix(self):
        env = dict(os.environ, PATH=f"{self.bin}:/usr/bin:/bin",
                   UNIT=str(self.unit), CALLS=str(self.calls),
                   SELECTION=str(self.selection))
        script = ('set -euo pipefail\n'
                  'log_error() { echo "$*" >&2; }\n'
                  'log_success() { :; }\nlog_warn() { :; }\n'
                  f'SYSTEMD_DIR="{self.units}"\n' + self.function +
                  '\nconfigure_default_display_manager\n')
        return subprocess.run(["bash", "-c", script], env=env,
                              capture_output=True, text=True)

    def test_replaces_gdm_and_is_idempotent_without_restarting_session(self):
        for _ in range(2):
            result = self.run_fix()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.alias.resolve(), self.unit)
            self.assertEqual(self.default.read_text(), str(self.bin / "lightdm") + "\n")
            self.assertEqual(self.selection.read_text(),
                             "lightdm shared/default-x-display-manager select lightdm\n")
        self.assertEqual(self.calls.read_text().splitlines(),
                         ["show lightdm.service --property=FragmentPath --value",
                          "daemon-reload"] * 2)

    def test_missing_unit_fails_before_changing_default(self):
        self.unit.unlink()
        self.assertNotEqual(self.run_fix().returncode, 0)
        self.assertEqual(self.default.read_text(), "/usr/sbin/gdm3\n")

    def test_mask_is_preserved(self):
        self.alias.unlink()
        self.alias.symlink_to("/dev/null")
        self.assertNotEqual(self.run_fix().returncode, 0)
        self.assertEqual(self.alias.resolve(), Path("/dev/null"))
        self.assertEqual(self.default.read_text(), "/usr/sbin/gdm3\n")

    def test_custom_unit_is_preserved(self):
        self.alias.unlink()
        self.alias.write_text("custom unit")
        self.assertNotEqual(self.run_fix().returncode, 0)
        self.assertEqual(self.alias.read_text(), "custom unit")

    def test_alias_mismatch_fails_verification(self):
        self.tool("ln", "exit 0")
        self.assertNotEqual(self.run_fix().returncode, 0)


if __name__ == "__main__":
    unittest.main()
