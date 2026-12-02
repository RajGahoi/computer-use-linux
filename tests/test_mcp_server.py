#!/usr/bin/env python3
"""Offline unit tests for the MCP adapter (adapters/mcp/server.py)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))

_SPEC = importlib.util.spec_from_file_location("cul_mcp_server", ROOT / "adapters" / "mcp" / "server.py")
assert _SPEC is not None and _SPEC.loader is not None
mcp_server = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mcp_server)


class _DummyImage:
    def to_image_content(self):
        return {"type": "image"}


class _CodedError(RuntimeError):
    code = "STALE_REF"


class _FakeWindow:
    def __init__(self, ref: str, focused: bool = False):
        self.ref = ref
        self.focused = focused

    def to_dict(self) -> dict:
        return {"ref": self.ref, "focused": self.focused}


class TestMcpServer(unittest.TestCase):
    def test_compact_formats_dicts_and_lists_and_preserves_media_and_primitives(self):
        self.assertEqual(mcp_server._compact({"a": 1, "b": [2, 3]}), '{"a":1,"b":[2,3]}')
        self.assertEqual(mcp_server._compact([1, "x"]), '[1,"x"]')
        self.assertEqual(mcp_server._compact("plain"), "plain")
        self.assertEqual(mcp_server._compact(b"raw"), b"raw")
        self.assertIsNone(mcp_server._compact(None))
        media = ["caption", _DummyImage()]
        self.assertIs(mcp_server._compact(media), media)

    def test_strip_titles_and_slim_schemas_preserve_title_property(self):
        schema = {
            "title": "Args",
            "type": "object",
            "properties": {
                "title": {"title": "Title", "type": "string"},
                "count": {"title": "Count", "type": "integer"},
            },
        }
        slim = mcp_server._strip_titles({k: v for k, v in schema.items() if k != "properties"})
        slim["properties"] = {name: mcp_server._strip_titles(spec) for name, spec in schema["properties"].items()}
        self.assertNotIn("title", slim)
        self.assertIn("title", slim["properties"])
        self.assertEqual(slim["properties"]["title"], {"type": "string"})
        self.assertEqual(slim["properties"]["count"], {"type": "integer"})

    def test_tool_errors_wraps_coded_exception_and_nested_depth_returns_raw(self):
        @mcp_server._tool_errors
        def inner():
            return {"raw": True}

        @mcp_server._tool_errors
        def outer():
            got = inner()
            self.assertIsInstance(got, dict)
            return {"nested": got}

        self.assertEqual(json.loads(outer()), {"nested": {"raw": True}})

        @mcp_server._tool_errors
        def boom():
            raise _CodedError("element disappeared")

        with self.assertRaises(mcp_server.ToolError) as cm:
            boom()
        self.assertEqual(getattr(cm.exception, "code", None), "STALE_REF")
        self.assertIn("STALE_REF", str(cm.exception))

    def test_cul_observe_partial_failure_resilience(self):
        fake_nr = mock.Mock()
        fake_nr.capabilities.return_value = {"gui": True}
        fake_nr.windows.side_effect = RuntimeError("kwin offline")
        fake_nr.terminals.return_value = [{"ref": "t:1"}]

        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            out = json.loads(mcp_server.cul_observe())
        self.assertEqual(out["capabilities"], {"gui": True})
        self.assertEqual(out["windows"], [])
        self.assertIn("kwin offline", out["windows_error"])
        self.assertEqual(out["terminals"], [{"ref": "t:1"}])

        fake_nr2 = mock.Mock()
        fake_nr2.capabilities.return_value = {"gui": True}
        fake_nr2.windows.return_value = [_FakeWindow("win:1", focused=True)]
        fake_nr2.terminals.side_effect = RuntimeError("no tmux")
        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr2):
            out2 = json.loads(mcp_server.cul_observe())
        self.assertEqual(out2["windows"], [{"ref": "win:1", "focused": True}])
        self.assertIn("no tmux", out2["terminals_error"])

    def test_cul_cursor_validation_and_hide(self):
        fake_nr = mock.Mock()
        fake_nr.cursor_hide.return_value = True
        fake_nr.screen_point.return_value = (120, 240)
        fake_nr.cursor.return_value = True

        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            self.assertEqual(json.loads(mcp_server.cul_cursor(hide=True)), {"hidden": True})
            self.assertEqual(
                json.loads(mcp_server.cul_cursor(x=60, y=120, from_screenshot=True)),
                {"ok": True, "at": [120, 240]},
            )
            with self.assertRaises(mcp_server.ToolError):
                mcp_server.cul_cursor(x=None, y=10, hide=False)

    def test_cul_batch_prefix_stripping_unknown_error_and_after(self):
        fake_nr = mock.Mock()
        fake_nr.windows.return_value = [_FakeWindow("win:1", focused=True)]
        fake_nr.type_text.return_value = True
        fake_nr.key.side_effect = _CodedError("key failed")
        fake_nr.after.return_value = "changed"

        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            ok_res = json.loads(
                mcp_server.cul_batch(
                    steps=[{"tool": "cul_type", "args": {"text": "hi"}}],
                    after=True,
                )
            )
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["skipped"], 0)
            self.assertEqual(ok_res["after"], "changed")

            err_res = json.loads(
                mcp_server.cul_batch(
                    steps=[
                        {"tool": "type", "args": {"text": "a"}},
                        {"tool": "key", "args": {"combo": "Return"}},
                        {"tool": "type", "args": {"text": "never"}},
                    ],
                    after=False,
                )
            )
            self.assertFalse(err_res["ok"])
            self.assertEqual(err_res["skipped"], 1)
            self.assertEqual(err_res["steps"][1]["code"], "STALE_REF")

            unk_res = json.loads(
                mcp_server.cul_batch(
                    steps=[{"tool": "cul_not_real", "args": {}}],
                    after=False,
                )
            )
            self.assertFalse(unk_res["ok"])
            self.assertIn("unknown", unk_res["steps"][0]["error"])

    def test_resource_tree_focused_and_empty_windows(self):
        fake_nr = mock.Mock()
        fake_nr.windows.return_value = [_FakeWindow("win:1", False), _FakeWindow("win:2", True)]
        fake_nr.tree.return_value = "TREE:win:2"
        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            self.assertEqual(mcp_server._resource_tree("focused"), "TREE:win:2")

        fake_nr.windows.return_value = []
        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            with self.assertRaises(ValueError):
                mcp_server._resource_tree("focused")

    def test_recover_session_env_fills_missing_without_overwriting(self):
        fake_env = {"DISPLAY": ":99"}
        completed = mock.Mock(stdout="WAYLAND_DISPLAY=wayland-1\nDISPLAY=:0\nXDG_SESSION_TYPE=wayland\n")
        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.dict(os.environ, fake_env, clear=True), \
             mock.patch("os.getuid", return_value=1000, create=True), \
             mock.patch("os.path.isdir", side_effect=lambda p: p == "/run/user/1000"), \
             mock.patch("os.path.exists", side_effect=lambda p: p == "/run/user/1000/bus"), \
             mock.patch("subprocess.run", return_value=completed):
            mcp_server._recover_session_env()
            self.assertEqual(os.environ["DISPLAY"], ":99")
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/run/user/1000")
            self.assertEqual(os.environ["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
            self.assertEqual(os.environ["WAYLAND_DISPLAY"], "wayland-1")

    def test_expected_tools_and_resources_registered(self):
        tools = set(mcp_server.mcp._tool_manager._tools.keys())
        for expected in ("cul_observe", "cul_windows", "cul_window_move", "cul_window_resize",
                         "cul_tree_page", "cul_click", "cul_move", "cul_cursor", "cul_batch", "cul_drag"):
            self.assertIn(expected, tools)

        res_uris = {str(u) for u in mcp_server.mcp._resource_manager._resources.keys()}
        tpl_uris = {str(u) for u in mcp_server.mcp._resource_manager._templates.keys()}
        self.assertIn("cul://windows", res_uris)
        self.assertIn("cul://terminals", res_uris)
        self.assertIn("cul://tree/{ref}", tpl_uris)

    def test_cul_move_and_batch_move_forward_translated_coordinates(self):
        fake_nr = mock.Mock()
        fake_nr.screen_point.side_effect = lambda x, y, fs: (int(x * 2), int(y * 2)) if fs else (int(x), int(y))
        fake_nr.move.return_value = True
        fake_nr.windows.return_value = []
        with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
            self.assertEqual(json.loads(mcp_server.cul_move(10.5, 20.0, from_screenshot=True)), True)
            fake_nr.screen_point.assert_called_with(10.5, 20.0, True)
            fake_nr.move.assert_called_with(21, 40)
            self.assertIn("move", mcp_server._BATCH_TOOLS)
            batch_res = json.loads(
                mcp_server.cul_batch([{"tool": "move", "args": {"x": 15, "y": 25, "from_screenshot": False}}], after=False)
            )
            self.assertTrue(batch_res["ok"])
            self.assertEqual(batch_res["steps"][0]["result"], True)
            fake_nr.move.assert_called_with(15, 25)

    def test_every_tool_has_valid_annotations(self):
        read_only = {
            "cul_capabilities", "cul_observe", "cul_windows", "cul_tree", "cul_tree_page",
            "cul_find", "cul_screenshot", "cul_terminals", "cul_terminal_read",
            "cul_read_screen", "cul_sessions", "cul_after", "cul_wait",
        }
        for name, tool in mcp_server.mcp._tool_manager._tools.items():
            self.assertIsNotNone(tool.annotations, f"{name} missing ToolAnnotations")
            if name in read_only:
                self.assertTrue(tool.annotations.read_only_hint, f"{name} should be read_only_hint=True")
                self.assertFalse(tool.annotations.destructive_hint, f"{name} should not be destructive")
            elif name == "cul_cursor":
                self.assertFalse(tool.annotations.destructive_hint)
            else:
                self.assertTrue(tool.annotations.destructive_hint, f"{name} should be destructive_hint=True")

    def test_new_mcp_tools_and_screenshot_save_path(self):
        import tempfile
        fake_nr = mock.Mock()
        fake_nr.tree_page.return_value = {"snapshot": "s1", "total": 1, "offset": 0, "limit": 80,
                                          "has_more": False, "nodes": [{"role": "button", "name": "OK"}]}
        fake_nr.window_move.return_value = True
        fake_nr.window_resize.return_value = True
        with tempfile.NamedTemporaryFile(suffix=".jpg") as tf:
            p = tf.name
        Path(p).write_bytes(b"jpegdata")
        try:
            fake_nr.screenshot.return_value = mock.Mock(
                path=p, width=800, height=600, scale=1.0, origin=(0, 0), screen="DP-3"
            )
            with mock.patch.object(mcp_server, "_get_desktop", return_value=fake_nr):
                tp = json.loads(mcp_server.cul_tree_page("s1", query="OK"))
                self.assertEqual(tp["total"], 1)
                self.assertTrue(json.loads(mcp_server.cul_window_move("win:1", 10, 20)))
                self.assertTrue(json.loads(mcp_server.cul_window_resize("win:1", 640, 480)))
                sc = json.loads(mcp_server.cul_screenshot(fmt="jpeg", save_path=p))
                self.assertEqual(sc["file_path"], p)
                self.assertEqual(sc["format"], "jpeg")
                self.assertEqual(sc["bytes"], 8)
        finally:
            try:
                os.unlink(p)
            except OSError:
                pass

    def test_version_flag_outputs_package_version_without_starting_server(self):
        import contextlib, io
        from computer_use_linux import __version__
        for flag in ("-V", "--version"):
            buf = io.StringIO()
            with mock.patch.object(mcp_server.mcp, "run") as mock_run, \
                 mock.patch.object(mcp_server, "_recover_session_env") as mock_rec:
                with contextlib.redirect_stdout(buf):
                    with self.assertRaises(SystemExit) as cm:
                        mcp_server.main([flag])
            self.assertEqual(cm.exception.code, 0)
            self.assertEqual(buf.getvalue().strip(), f"computer-use-linux-mcp {__version__}")
            mock_run.assert_not_called()
            mock_rec.assert_not_called()

    def test_main_no_args_recovers_env_and_runs_stdio(self):
        with mock.patch.object(mcp_server.mcp, "run") as mock_run, \
             mock.patch.object(mcp_server, "_recover_session_env") as mock_rec:
            mcp_server.main([])
        mock_rec.assert_called_once_with()
        mock_run.assert_called_once_with(transport="stdio")


if __name__ == "__main__":
    unittest.main()
