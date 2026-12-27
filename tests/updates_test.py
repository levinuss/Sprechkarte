"""Offline update checks with fake GitHub responses and Anki task manager."""
from concurrent.futures import Future
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sprechkarte"))
import updates


class Updates(unittest.TestCase):
    def test_numeric_version_order(self):
        for tag, expected in (("v0.0.9", None), ("0.1.0", None), ("v0.10.0", "v0.10.0")):
            with patch.object(updates, "_fetch", return_value={"tag_name": tag}) as fetch:
                self.assertEqual(updates._available(), expected)
                fetch.assert_called_once_with(updates.API + "/latest")

    def test_model_release_is_ignored(self):
        releases = [{"tag_name": "model-v1"}, {"tag_name": "v9.0.0", "draft": True},
                    {"tag_name": "v8.0.0", "prerelease": True}, {"tag_name": "v7.0.0-beta"},
                    {"tag_name": "v6.0.0/../../other"}, {"tag_name": "v0.2.0"}]
        with patch.object(updates, "_fetch", side_effect=[releases[0], releases]) as fetch:
            self.assertEqual(updates._available(), "v0.2.0")
            self.assertEqual(fetch.call_args_list, [call(updates.API + "/latest"), call(updates.API)])

    def test_manual_check(self):
        for error, accept in ((True, False), (False, False), (False, True)):
            ui, mw = Mock(), Mock()
            ui.askUser.return_value = accept
            with patch.dict(sys.modules, {"aqt.utils": ui}):
                updates.check_updates(mw)
                submit = mw.taskman.run_in_background.call_args
                self.assertFalse(submit.kwargs["uses_collection"])
                self.assertIs(submit.args[0], updates._available)
                future = Future()
                if error:
                    future.set_exception(OSError("offline"))
                else:
                    future.set_result("v1.0.0")
                submit.args[1](future)
                self.assertEqual(ui.showWarning.called, error)
                if accept:
                    ui.openLink.assert_called_once_with("https://github.com/levinuss/Sprechkarte/releases/tag/v1.0.0")
                else:
                    ui.openLink.assert_not_called()


if __name__ == "__main__":
    unittest.main()
