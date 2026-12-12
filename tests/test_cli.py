"""Tests for tidesync.cli exit codes (slice B)."""

import contextlib
import io
import unittest

from tidesync import cli, sim


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def test_no_command_is_usage_error(self):
        code, _, _ = run_cli([])
        self.assertEqual(code, 2)

    def test_unknown_command_is_usage_error(self):
        code, _, _ = run_cli(["teleport"])
        self.assertEqual(code, 2)

    def test_unknown_scenario_is_usage_error(self):
        code, _, err = run_cli(["sim", "--scenario", "carrier-pigeon"])
        self.assertEqual(code, 2)
        self.assertIn("carrier-pigeon", err)

    def test_help_is_ok(self):
        code, out, _ = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("demo", out)

    @unittest.skipIf(sim.HAS_CORE, "core present: demo succeeds instead")
    def test_demo_without_core_is_error_not_crash(self):
        code, _, err = run_cli(["demo"])
        self.assertEqual(code, 1)
        self.assertIn("core", err)

    @unittest.skipUnless(sim.HAS_CORE, "core slice A not merged yet")
    def test_demo_and_sim_with_core(self):
        for argv in (["demo"], ["sim"], ["sim", "--scenario", "ship"]):
            code, out, _ = run_cli(argv)
            self.assertEqual(code, 0, argv)
            self.assertIn("synthetic", out)
            self.assertIn("tide", out)
            self.assertIn("naive", out)


if __name__ == "__main__":
    unittest.main()
