"""Run the exact configured shell command against a disposable ./rereply fixture."""
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile
import unittest

import seed_job_frame as frame
import seed_job_output


WINDOW = "62d4ef95-cf82-4061-881d-e6baa21dd825"
OTHER = "fd49b0c6-771e-4f29-b727-29368c2476a8"
VOCABULARY = {(str(n), "read") for n in range(141)}


def payload():
    obj = {"version":1, "purpose":"seed_diagnostic", "writes":False,
           "diagnostic_only":True, "complete_visibility":True,
           "session_before_after_match":True, "session_disposed":True,
           "permissions":{"expected_count":141, "state":"clear", "missing":[]},
           "reseller":{**dict.fromkeys(seed_job_output.COUNTS,0), "platform_row_count":1, "state":"clear"}}
    return json.dumps(obj, separators=(",",":")).encode("ascii") + b"\n"


class ChildFrameTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scratch = self.directory / "scratch"
        self.scratch.mkdir()
        self.shell = "/bin/sh"
        if os.name == "nt":
            git = shutil.which("git")
            self.assertIsNotNone(git, "Git for Windows POSIX tools required")
            self.shell = str(Path(git).resolve().parents[1] / "usr/bin/sh.exe")
        self.assertTrue(Path(self.shell).is_file(), "POSIX shell required")

    def run_child(self, raw, end="exit 0", window=WINDOW, shell_argv=None):
        # Only the disposable executable reads these inputs. Neither is a supervisor argument.
        (self.directory / "synthetic").write_bytes(raw)
        child = self.directory / "rereply"
        child.write_bytes(("#!/bin/sh\n"
            "[ \"$#\" -eq 4 ] && [ \"$1\" = catalog-snapshot ] && [ \"$2\" = -seed-diff ] && "
            "[ \"$3\" = -mode ] && [ \"$4\" = json ] || exit 42\n"
            "printf called >child-ran\nprintf 'private stderr' >&2\n"
            "cat synthetic\n" + end + "\n").encode("ascii"))
        child.chmod(0o700)
        run = subprocess.run(shell_argv or [self.shell, "-c", frame.COMMAND], cwd=self.directory,
            env={**os.environ, frame.WINDOW_ENV:window, "TMPDIR":str(self.scratch)},
            capture_output=True, timeout=15)
        self.assertEqual(run.stderr,b"")
        self.assertEqual(list(self.scratch.iterdir()),[])
        return run

    def success(self, value):
        run=self.run_child(value)
        self.assertEqual(run.returncode,0)
        return run.stdout.splitlines(keepends=True)

    def test_real_shell_waits_and_checks_the_full_bytes(self):
        raw=payload()
        lines=self.success(raw)
        self.assertTrue(all(0<len(line)<=frame.MAX_LINE for line in lines))
        first,=frame.frames(lines,WINDOW,VOCABULARY)
        self.assertRegex(first.process,r"^[a-f0-9]{32}$")
        self.assertEqual(first.payload_sha256,hashlib.sha256(raw).hexdigest())
        self.assertEqual(first.aggregate,seed_job_output.aggregate(raw,VOCABULARY))
        self.assertNotEqual(first.aggregate["validated_payload_sha256"],first.payload_sha256)
        self.assertNotIn("seed_diagnostic",str(dataclasses.asdict(first)))
        next_report,=frame.frames(self.success(raw),WINDOW,VOCABULARY)
        self.assertNotEqual(first.process,next_report.process)

    def test_child_already_wrote_a_complete_report_but_failed_or_died(self):
        for action in ("exit 8","kill -TERM $$"):
            with self.subTest(action=action):
                run=self.run_child(payload(),end=action)
                self.assertNotEqual(run.returncode,0)
                self.assertEqual(run.stdout,b"")
                self.assertTrue((self.directory/"child-ran").exists())

    def test_fixed_shell_body_under_dash(self):
        # Ubuntu's /bin/sh uses dash. Git for Windows also ships a build of dash.
        shell, flag, script = shlex.split(frame.COMMAND)
        self.assertEqual((shell,flag),("/bin/sh","-c"))
        dash = Path(self.shell).with_name("dash.exe" if os.name=="nt" else "dash")
        self.assertTrue(dash.is_file(),"dash required to check Ubuntu shell semantics")
        run=self.run_child(payload(),shell_argv=[str(dash),flag,script])
        self.assertEqual(run.returncode,0)
        report,=frame.frames(run.stdout.splitlines(keepends=True),WINDOW,VOCABULARY)
        self.assertEqual(report.payload_sha256,hashlib.sha256(payload()).hexdigest())

    def test_bounds_include_lf_and_reject_overflow_without_logging(self):
        report=payload()
        padded=report[:-2]+b" "*(frame.MAX_PAYLOAD-len(report))+b"}\n"
        lines=self.success(padded)
        self.assertEqual(len(lines)-1,frame.MAX_CHUNKS)
        self.assertEqual(frame.frames(lines,WINDOW,VOCABULARY)[0].payload_sha256,hashlib.sha256(padded).hexdigest())
        for extra in (b" ",b"x"*200000):
            run=self.run_child(padded+extra)
            self.assertNotEqual(run.returncode,0)
            self.assertEqual(run.stdout,b"")

    def test_malformed_window_refused_before_the_command(self):
        for wid in ("nope",WINDOW.replace("2","-",1),WINDOW.upper()):
            with self.subTest(wid=wid):
                run=self.run_child(payload(),window=wid)
                self.assertNotEqual(run.returncode,0)
                self.assertEqual(run.stdout,b"")
                self.assertFalse((self.directory/"child-ran").exists())

    def test_incomplete_or_mixed_frames_cannot_complete_a_retry(self):
        a=self.success(payload())
        b=self.success(payload())
        self.assertEqual(frame.frames(a[:-1],WINDOW,VOCABULARY),[])
        retry,=frame.frames(a[:-1]+b,WINDOW,VOCABULARY)
        self.assertEqual(retry.process,b[-1].split()[2].decode())
        self.assertEqual(len(frame.frames(a+b,WINDOW,VOCABULARY)),2)
        wrong_digest=a[-1].split()
        wrong_digest[-1]=b"0"*64
        wrong_size=a[-1].split()
        wrong_size[-2]=b"2"
        for rows in (a[1:],a[:-1]+[b[-1]],a[:-1]+[b" ".join(wrong_digest)+b"\n"],
                     a[:-1]+[b" ".join(wrong_size)+b"\n"],a[:-1]+[a[-1].rstrip(b"\n")],
                     a+a,[a[0],a[0]],a[:-1]+[a[-1].replace(WINDOW.encode(),OTHER.encode())]):
            with self.subTest(shape=len(rows)),self.assertRaisesRegex(ValueError,"seed-frame-invalid"):
                frame.frames(rows,WINDOW,VOCABULARY)

    def test_only_the_existing_closed_diagnostic_is_accepted(self):
        for raw in (payload().rstrip(b"\n"), b'{"arbitrary":"private"}\n',payload()+payload()):
            with self.subTest(size=len(raw)),self.assertRaisesRegex(ValueError,"seed-frame-invalid"):
                frame.frames(self.success(raw),WINDOW,VOCABULARY)
        failed=self.run_child(b"REREPLY_SEED_V1 fake process OK 1 1 digest\n", end="exit 8")
        self.assertNotEqual(failed.returncode,0)
        self.assertEqual(failed.stdout,b"")


if __name__ == "__main__":
    unittest.main()
