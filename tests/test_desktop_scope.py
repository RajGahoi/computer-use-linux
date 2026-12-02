import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))

from computer_use_linux.desktop import ComputerUseLinux
from computer_use_linux.models import Screenshot


class TestDesktopScope(unittest.TestCase):
    def test_check_button_and_screen_point(self):
        cul = ComputerUseLinux.__new__(ComputerUseLinux)
        for btn in ("left", "right", "middle"):
            cul._check_button(btn)
        with self.assertRaises(ValueError):
            cul._check_button("side")

        self.assertEqual(cul.screen_point(10.6, -2.4, from_shot=False), (11, -2))
        cul.last_screenshot = lambda: None
        with self.assertRaises(RuntimeError):
            cul.screen_point(10, 20, from_shot=True)

        shot = Screenshot(path="/tmp/x.png", width=200, height=100, scale=2.0, origin=(10, 20))
        cul.last_screenshot = lambda: shot
        self.assertEqual(cul.screen_point(100, 50, from_shot=True), (60, 45))

    def test_scope_memoizes_and_forgets(self):
        cul = ComputerUseLinux.__new__(ComputerUseLinux)
        calls = 0

        def compute():
            nonlocal calls
            calls += 1
            return calls

        self.assertEqual(cul._m("k", compute), 1)
        self.assertEqual(cul._m("k", compute), 2)

        with cul._scope():
            self.assertEqual(cul._m("k", compute), 3)
            with cul._scope():
                self.assertEqual(cul._m("k", compute), 3)
            cul._forget()
            self.assertEqual(cul._m("k", compute), 4)
        self.assertIsNone(cul._memo)


    def test_drag_rejects_invalid_button(self):
        cul = ComputerUseLinux.__new__(ComputerUseLinux)
        with self.assertRaises(ValueError):
            cul.drag(0, 0, 10, 10, button="side", steps=5)


    def test_move_from_shot_translates_and_errors_without_screenshot(self):
        import contextlib
        cul = ComputerUseLinux.__new__(ComputerUseLinux); moved = []
        class FakeDesktop:
            def move(self, x, y): moved.append((x, y))
        cul.desktop = FakeDesktop(); cul._lease = lambda: contextlib.nullcontext(); cul.last_screenshot = lambda: None
        with self.assertRaises(RuntimeError): cul.move(10.5, 20.5, from_shot=True)
        cul.last_screenshot = lambda: Screenshot(path="/tmp/x.png", width=200, height=100, scale=2.0, origin=(10, 20))
        self.assertTrue(cul.move(100.0, 50.0, from_shot=True)); self.assertEqual(moved[-1], (60, 45))
        self.assertTrue(cul.move(12.8, 34.2)); self.assertEqual(moved[-1], (13, 34))


    def test_move_enters_scope_and_forgets_memoized_state(self):
        import contextlib

        cul = ComputerUseLinux.__new__(ComputerUseLinux)
        moved = []
        pumped = []

        class FakeDesktop:
            def move(self, x, y):
                moved.append((x, y))

        cul.desktop = FakeDesktop()
        cul._lease = lambda: contextlib.nullcontext()
        cul._pump = lambda: pumped.append(True)

        self.assertTrue(cul.move(10, 20))
        self.assertEqual(moved, [(10, 20)])
        self.assertEqual(len(pumped), 1)
        self.assertIsNone(cul._memo)

        calls = 0

        def compute():
            nonlocal calls
            calls += 1
            return calls

        with cul._scope():
            self.assertEqual(cul._m("k", compute), 1)
            self.assertEqual(cul._m("k", compute), 1)
            self.assertTrue(cul.move(30, 40))
            self.assertEqual(cul._m("k", compute), 2)
        self.assertIsNone(cul._memo)


if __name__ == "__main__":
    unittest.main()
