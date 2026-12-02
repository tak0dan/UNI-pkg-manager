import io, os, re, select, signal, struct, subprocess, sys, time, unittest
from pathlib import Path
from unittest import mock
from uni import sunshine_anim as a

HERE = Path(__file__).resolve().parent.parent
CSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
UI = Path(os.environ.get("SUNSHINE_UI", HERE.parent / "src/overlay/system/usr/local/lib/sunshine/ui.sh"))


class Tty(io.StringIO):
    encoding = "utf-8"
    def isatty(self): return True


class Cp1252(Tty):
    encoding = "cp1252"


def in_pty(code, cols=80, rows=24, interrupt_after=None):
    import fcntl, pty, termios
    pid, fd = pty.fork()
    if pid == 0:
        time.sleep(0.1)
        os.execve(sys.executable, [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE)!r})\nimport time\nfrom uni import sunshine_anim as a\n{code}"],
                  {"TERM": "xterm-256color", "LANG": "C.UTF-8"})
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    out, start, sent, hidden = b"", time.time(), False, None
    while time.time() - start < 20:
        if interrupt_after and hidden is None and b"\x1b[?25l" in out:
            hidden = time.time()        # timed from the animation, not from process start: a loaded machine starts slowly
        if hidden and not sent and time.time() - hidden > interrupt_after:
            os.write(fd, b"\x03"); sent = True
        if select.select([fd], [], [], 0.02)[0]:
            try: data = os.read(fd, 4096)
            except OSError: break
            if not data: break
            out += data
    else:
        os.kill(pid, signal.SIGKILL)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), out.decode().replace("\r\n", "\n")


@unittest.skipIf(os.name == "nt", "needs a pseudo terminal")
class Tests(unittest.TestCase):
    def test_windows_stays_plain_unless_vt_can_be_enabled(self):
        with mock.patch.object(a.os, "name", "nt"):
            for enabled in (True, False):
                with mock.patch.object(a, "_enable_vt", return_value=enabled):
                    self.assertEqual(a.fancy(Tty(), {}), enabled)
        self.assertFalse(a._enable_vt(io.StringIO()))       # no console behind it: never an exception

    def test_plain_cases_write_no_escapes(self):
        pipe = io.StringIO()
        with a.spin("x", pipe): pass
        a.success("done", pipe)
        self.assertEqual(pipe.getvalue(), "")
        for env in ({"NO_COLOR": "1", "TERM": "xterm"}, {"TERM": "dumb"}, {"TERM": "linux"}):
            self.assertFalse(a.fancy(Tty(), env))
        self.assertTrue(a.fancy(Tty(), {"TERM": "xterm"}))
        self.assertFalse(a.fancy(Cp1252(), {"TERM": "xterm"}))

    def test_line_never_reaches_the_last_column(self):
        for cols in range(1, 90):
            for seconds in (0, 12345):
                self.assertLess(len(a.line(7, "a long label " * 9, cols, seconds)), max(cols, 1))

    @unittest.skipUnless(UI.exists(), "ui.sh not found")
    def test_same_graph_frames_as_ui_sh(self):
        out = subprocess.run(["bash", "-c", f". '{UI}'; for i in $(seq 0 60); do _sun_graph_frame $i 12 auto; echo; done"],
                             capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": "/nonexistent", "LANG": "C.UTF-8"}).stdout.splitlines()
        self.assertEqual(out[:61], [a.graph(i) for i in range(61)])

    def test_errors_pass_and_cursor_returns(self):
        os.environ["TERM"] = "xterm"; os.environ.pop("NO_COLOR", None)
        s = Tty()
        with self.assertRaises(KeyError):
            with a.spin("x", s): raise KeyError("k")
        self.assertTrue(s.getvalue().endswith("\x1b[?25h"))

    def test_logo_ends_below_itself(self):
        rc, out = in_pty("a.success('System updated'); print('AFTER')", cols=40)
        self.assertEqual(rc, 0)
        height = int(re.findall(r"\x1b\[(\d+)A", out)[-1])
        drawn, after = out.rsplit(f"\x1b[{height}A", 1)[1].split("\x1b[?7h")
        self.assertEqual(drawn.count("\n"), height)
        self.assertIn("S Y S T E M   U P D A T E D", CSI.sub("", out))
        self.assertEqual([l.strip() for l in CSI.sub("", after).split("\n") if l.strip()], ["AFTER"])

    def test_signals_restore_the_cursor(self):
        for code in ("with a.spin('x'): time.sleep(9)", "a.success('x')"):
            rc, out = in_pty(code, interrupt_after=0.5)
            self.assertNotEqual(rc, 0)
            self.assertIn("KeyboardInterrupt", out)          # the traceback is not swallowed
            self.assertGreater(out.rfind("\x1b[?25h"), out.rfind("\x1b[?25l"))
        rc, out = in_pty("import os, signal, threading\nthreading.Timer(0.4, os.kill, (os.getpid(), signal.SIGTERM)).start()\nwith a.spin('x'): time.sleep(3)")
        self.assertEqual(rc, 143)
        self.assertTrue(out.endswith("\x1b[?25h"))


if __name__ == "__main__":
    unittest.main()
