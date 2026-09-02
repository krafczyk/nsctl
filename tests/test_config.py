import os
import unittest
from unittest.mock import patch

from nsctl.config import get_ns_config_base_path


class ConfigPathTests(unittest.TestCase):
    def test_uses_xdg_state_home_when_set(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": "/state"}, clear=True):
            self.assertEqual(get_ns_config_base_path(), "/state/nsctl")

    def test_defaults_to_user_local_state_directory(self):
        with patch.dict(os.environ, {"HOME": "/home/test-user"}, clear=True):
            self.assertEqual(
                get_ns_config_base_path(),
                "/home/test-user/.local/state/nsctl",
            )


if __name__ == "__main__":
    unittest.main()
