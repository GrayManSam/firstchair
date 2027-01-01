"""Doctor and run judge a provider CLI with the same fresh probe (issue #42).

Antigravity replaces its own binary in place when it updates (the old file
is kept beside it as ``agy.<timestamp>.old``), so the version on disk can
change between two commands. Doctor must report what run will see, and both
must name the versions Firstchair supports.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from firstchair.cli import main
from firstchair.versions import COMPATIBLE

FAKE_AGY = """#!{python}
import sys
from pathlib import Path

if "--version" in sys.argv[1:]:
    print(Path({version_file!r}).read_text(encoding="utf-8").strip())
    sys.exit(0)
sys.exit(3)  # A model turn must never start in these tests.
"""


def _dotted(parts: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in parts)


@unittest.skipUnless(os.name == "posix", "fake CLI is a POSIX script")
class DoctorRunAgreeTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "state"
        bin_dir = root / "bin"
        bin_dir.mkdir()
        self.version_file = root / "agy-version"
        agy = bin_dir / "agy"
        agy.write_text(FAKE_AGY.format(python=sys.executable, version_file=str(self.version_file)))
        agy.chmod(0o755)
        # Only the fake agy is on PATH, so no real provider CLI starts.
        self.enterContext(patch.dict(os.environ, {"PATH": str(bin_dir), "XDG_STATE_HOME": str(root / "xdg")}))
        low, high = COMPATIBLE["agy"]
        self.low, self.high = _dotted(low), _dotted(high)
        self.unsupported = f"{high[0]}.{high[1]}.{high[2] + 7}"  # 1.6.7 while agy's gate ends at 1.6.0

    def cli(self, *args: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["--state-dir", str(self.state), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def doctor_agy(self) -> dict[str, object]:
        code, stdout, stderr = self.cli("doctor")
        self.assertEqual(code, 0, stderr)
        agy = json.loads(stdout)["providers"]["agy"]
        self.assertIsInstance(agy, dict)
        return agy

    def test_doctor_sees_a_self_update_and_run_names_the_supported_range(self) -> None:
        self.version_file.write_text(self.low)
        before = self.doctor_agy()
        self.assertEqual((before["version"], before["readiness"], before["enabled"]), (self.low, "ready", True))
        self.assertEqual(before["supported"], f">={self.low}, <{self.high}")

        # agy updates itself in place. Nothing in Firstchair may keep the old answer.
        self.version_file.write_text(self.unsupported)
        after = self.doctor_agy()
        self.assertEqual(after["version"], self.unsupported)
        self.assertEqual(after["contract"], "unsupported_provider_version")
        self.assertIs(after["enabled"], False)
        self.assertNotEqual(after["readiness"], "ready")
        self.assertEqual(after["supported"], f">={self.low}, <{self.high}")
        self.assertIn(f"found {self.unsupported}", str(after["hint"]))

        code, _, stderr = self.cli("run", "--provider", "agy", "Reply OK")
        self.assertEqual(code, 1)
        error = json.loads(stderr)["error"]
        self.assertIn("agy is not ready: unsupported_provider_version", error)
        self.assertIn(f"found {self.unsupported}", error)
        self.assertIn(f"supported >={self.low}, <{self.high}", error)
        self.assertFalse((self.state / "runs").exists())

    def test_doctor_never_reports_ready_for_a_version_run_refuses(self) -> None:
        for version in (self.low, self.unsupported, "not a version"):
            with self.subTest(version=version):
                self.version_file.write_text(version)
                agy = self.doctor_agy()
                _, planned, _ = self.cli("run", "--provider", "agy", "--dry-run", "Reply OK")
                self.assertEqual(json.loads(planned)["roles"]["lead"]["contract"], agy["contract"])
                # A real run: the fake CLI fails any model turn, so only the gate decides "not ready".
                _, _, stderr = self.cli("run", "--provider", "agy", "Reply OK")
                refused = "is not ready" in stderr
                self.assertEqual(agy["enabled"], not refused, stderr)
                self.assertEqual(agy["readiness"] == "ready", not refused, stderr)


if __name__ == "__main__":
    unittest.main()
