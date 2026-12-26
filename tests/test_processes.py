"""Mocked command wrapping checks; no privilege or namespace entry is performed."""

import subprocess
import unittest
from unittest.mock import patch

from nsctl import processes


class ProcessWrappingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("No detach expected")))
        self.run = self.enterContext(patch(
            "subprocess.run", return_value=subprocess.CompletedProcess([], 19),
        ))
        self.enterContext(patch("nsctl.processes.os.getcwd", return_value="/work"))

    def test_escalation_precedes_nsenter_and_as_user_preserves_argument_boundaries(self):
        for escalate in ("sudo", "pkexec"):
            with self.subTest(escalate=escalate), patch(
                "nsctl.processes.shutil.which", return_value=f"/mock/{escalate}"
            ), patch("nsctl.processes.get_uid", return_value=123), patch(
                "nsctl.processes.get_gid", return_value=456
            ):
                self.run.reset_mock()
                result = processes._exec_cmd(
                    ["printf", "%s", "two words", "--flag"],
                    ns_pid=42, working_dir="/work", escalate=escalate,
                    as_user="alice", passthrough=True,
                )
                self.assertEqual(result.returncode, 19)
                self.run.assert_called_once_with(
                    [f"/mock/{escalate}", "-n", "nsenter", "-t", "42", "--all",
                     "--wd=/work", "--setuid=123", "--setgid=456", "--",
                     "printf", "%s", "two words", "--flag"],
                    text=True, stdin=None, stdout=None, stderr=None,
                    capture_output=False, env=None, check=False,
                )

    def test_plain_string_command_is_split_without_shell(self):
        result = processes.run_code_passthrough("printf '%s' 'two words'")
        self.assertEqual(result, 19)
        self.assertEqual(self.run.call_args.args, (["printf", "%s", "two words"],))
        self.assertFalse(self.run.call_args.kwargs["check"])
        self.assertFalse(self.run.call_args.kwargs["capture_output"])

    def test_missing_escalation_helper_fails_before_subprocess(self):
        with patch("nsctl.processes.shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "sudo not found"):
                processes._exec_cmd(["true"], escalate="sudo")
        self.run.assert_not_called()

    def test_incompatible_execution_modes_fail_before_subprocess(self):
        with self.assertRaises(ValueError):
            processes._exec_cmd(["true"], detach=True, capture_output=True)
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
