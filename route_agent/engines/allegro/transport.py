"""How requests reach the SKILL bridge.

``BridgeTransport`` is the seam: ``request(command, *args)`` returns the decoded result or raises
``BridgeError``. Three implementations:

* ``FifoTransport`` — starts ``allegro -nograph`` on the board with a script that loads
  ``skill/ra_bridge.il`` and serves requests over two named pipes (POSIX), or attaches to an
  Allegro session in which the bridge was started by hand;
* ``FileTransport`` — the same conversation through request / reply files in a spool directory.
  Works wherever both sides see one directory, so it is the transport for Windows;
* ``InProcessTransport`` — hands the encoded line to a Python object speaking the same protocol
  (``fake.FakeAllegro``): the driver is tested through the real encoder and decoder.

``default_transport()`` picks ``file`` on Windows and ``fifo`` elsewhere.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path

from route_agent.engines.allegro.protocol import BridgeError, decode_reply, encode_request

BRIDGE_IL = Path(__file__).resolve().parent / "skill" / "ra_bridge.il"


class BridgeTransport(ABC):
    def __init__(self) -> None:
        self._next = 1

    def request(self, command: str, *args, timeout_s: float | None = None):
        """One command. ``timeout_s`` overrides the transport's default wait for this request
        (a router run needs more than a query)."""
        rid = self._next
        self._next += 1
        return decode_reply(self._exchange(encode_request(rid, command, args), timeout_s), rid)

    @abstractmethod
    def _exchange(self, line: str, timeout_s: float | None = None) -> str:
        """Send one request line, return the reply line. Raises ``BridgeError`` on any failure."""

    def close(self) -> None:
        """End the conversation and release what the transport holds. Idempotent."""


class InProcessTransport(BridgeTransport):
    def __init__(self, server) -> None:
        super().__init__()
        self.server = server

    def _exchange(self, line: str, timeout_s: float | None = None) -> str:
        return self.server.handle_line(line)


def find_allegro(executable: str | None = None) -> str | None:
    return executable or os.environ.get("ROUTEAGENT_ALLEGRO") or shutil.which("allegro")


def default_transport() -> str:
    """``$ROUTEAGENT_ALLEGRO_TRANSPORT``, else ``file`` on Windows and ``fifo`` elsewhere."""
    return os.environ.get("ROUTEAGENT_ALLEGRO_TRANSPORT") or ("file" if os.name == "nt" else "fifo")


def default_launch() -> bool:
    """``$ROUTEAGENT_ALLEGRO_LAUNCH=0`` attaches to an Allegro the user started."""
    return os.environ.get("ROUTEAGENT_ALLEGRO_LAUNCH", "1").strip().lower() not in ("0", "no", "false", "off")


def _extra_args(extra_args: tuple[str, ...]) -> list[str]:
    """Arguments for the Allegro command line: the caller's, then ``$ROUTEAGENT_ALLEGRO_ARGS``."""
    return [*extra_args, *shlex.split(os.environ.get("ROUTEAGENT_ALLEGRO_ARGS", ""), posix=os.name != "nt")]


def _skill_path(p) -> str:
    """A path as a SKILL string literal understands it on every platform: forward slashes."""
    return Path(p).resolve().as_posix()


def _stop_process(proc, dead: bool) -> None:
    """Make sure an Allegro we started is gone: wait, then terminate, then kill."""
    for step, wait in ((None, 0.0 if dead else 30.0), (proc.terminate, 10.0), (proc.kill, 10.0)):
        if proc.poll() is not None:
            return
        if step is not None:
            step()
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue


class FifoTransport(BridgeTransport):
    """Named-pipe conversation with a bridge inside Allegro.

    ``launch=True`` (default) runs ``<allegro> -nograph -s <script> <board>``; the script loads
    the bridge and calls ``RAServe(req, rsp)``. With ``launch=False`` the two pipes are created in
    ``workdir`` and the transport waits for a bridge started by hand in a running session::

        skill load "…/ra_bridge.il"
        skill RAServe("<workdir>/req.fifo" "<workdir>/rsp.fifo")
    """

    def __init__(self, board_path: str, *, executable: str | None = None, launch: bool = True,
                 workdir: str | None = None, startup_timeout_s: float = 300.0, request_timeout_s: float = 600.0,
                 extra_args: tuple[str, ...] = ()) -> None:
        super().__init__()
        if not hasattr(os, "mkfifo"):
            raise BridgeError("FifoTransport needs named pipes (POSIX); use another BridgeTransport on this platform")
        self.board_path = str(board_path)
        self.request_timeout_s = float(request_timeout_s)
        self.workdir = Path(workdir or tempfile.mkdtemp(prefix="routeagent_allegro_"))
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.req_path, self.rsp_path = self.workdir / "req.fifo", self.workdir / "rsp.fifo"
        for p in (self.req_path, self.rsp_path):
            if not p.exists():
                os.mkfifo(p)
        self.proc = None
        self._req = self._rsp = None
        self._log = None
        self._dead = ""                           # why the conversation can no longer be trusted
        if launch:
            exe = find_allegro(executable)
            if not exe:
                raise BridgeError("Allegro executable not found: set ROUTEAGENT_ALLEGRO or pass executable=")
            script = self.workdir / "routeagent.scr"
            script.write_text(f'skill load "{BRIDGE_IL}"\n'
                              f'skill RAServe("{self.req_path}" "{self.rsp_path}")\nexit\n')
            self.log_path = self.workdir / "allegro.log"
            self._log = open(self.log_path, "w")
            self.proc = subprocess.Popen([exe, "-nograph", "-s", str(script), *_extra_args(extra_args), self.board_path],
                                         cwd=str(self.workdir), stdin=subprocess.DEVNULL, stdout=self._log,
                                         stderr=subprocess.STDOUT,
                                         env=dict(os.environ, ROUTEAGENT_WORKDIR=str(self.workdir)))
        try:
            self._open(startup_timeout_s)
        except BaseException:
            self._dead = "never connected"
            self._stop_process()                  # never leave an Allegro (and its license) behind
            raise

    def _open(self, timeout_s: float) -> None:
        """Opening a pipe blocks until the bridge opens the other end: do it under a timeout."""
        done: dict = {}

        def opener():
            try:
                done["req"] = open(self.req_path, "w", buffering=1)      # the bridge opens req first …
                done["rsp"] = open(self.rsp_path)                   # … then rsp
            except OSError as ex:
                done["error"] = ex
        t = threading.Thread(target=opener, daemon=True)
        t.start()
        t.join(timeout_s)
        if t.is_alive() or "error" in done or "rsp" not in done:
            died = self.proc is not None and self.proc.poll() is not None
            raise BridgeError(f"the Allegro bridge did not connect within {timeout_s:.0f}s"
                              + (f" (Allegro exited with {self.proc.returncode}; see {self.log_path})" if died else "")
                              + (f": {done['error']}" if "error" in done else ""))
        self._req, self._rsp = done["req"], done["rsp"]

    def _exchange(self, line: str, timeout_s: float | None = None) -> str:
        if self._req is None:
            raise BridgeError("transport is closed")
        if self._dead:
            raise BridgeError(f"the Allegro bridge is no longer usable: {self._dead}")
        wait = float(timeout_s) if timeout_s is not None else self.request_timeout_s
        try:
            self._req.write(line + "\n")
            self._req.flush()
        except (OSError, ValueError) as ex:
            self._dead = f"write failed ({type(ex).__name__}: {ex})"
            raise BridgeError(f"the Allegro bridge is gone: {self._dead}") from ex
        out: dict = {}

        def read():
            try:
                out["line"] = self._rsp.readline()
            except (OSError, ValueError) as ex:
                out["error"] = ex
        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(wait)
        if t.is_alive():
            # the reply may still arrive later and would answer the wrong request: stop here for good
            self._dead = f"no reply within {wait:.0f}s"
            raise BridgeError(f"no reply from the Allegro bridge within {wait:.0f}s")
        if not out.get("line"):
            self._dead = "the bridge closed the conversation"
            raise BridgeError("the Allegro bridge closed the conversation")
        return out["line"]

    def _stop_process(self) -> None:
        """Make sure the Allegro we started is gone: wait, then terminate, then kill."""
        if self.proc is not None:
            _stop_process(self.proc, bool(self._dead))
            self.proc = None
        if self._log is not None:
            self._log.close()
            self._log = None

    def close(self) -> None:
        req, rsp, self._req, self._rsp = self._req, self._rsp, None, None
        if req is not None and not self._dead:
            try:                                      # ask the bridge to leave, and read its answer
                req.write(encode_request(self._next, "quit", ()) + "\n")
                req.flush()
                t = threading.Thread(target=rsp.readline, daemon=True)
                t.start()
                t.join(10.0)
                if t.is_alive():
                    self._dead = "no answer to quit"
            except (OSError, ValueError):
                self._dead = "write failed on quit"
        if self._dead:
            self._stop_process()                      # ends a reader still blocked on the pipe
        for f in (req, rsp):
            if f is not None:
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
        self._stop_process()


class FileTransport(BridgeTransport):
    """Request / reply files in a spool directory (``RAServeFiles`` in the bridge).

    Request ``k`` is written complete as ``req_k.txt``; the bridge answers with ``rsp_k.txt`` and
    then creates ``rsp_k.ok``, so a reply is never read half-written. ``ready`` appears when the
    bridge serves; a file ``stop`` ends its loop.

    ``launch=True`` (default) runs ``<allegro> -nograph -s <script> <board>``. With
    ``launch=False`` the transport prints the two lines to type in an Allegro that has the board
    open, and waits for them::

        skill load "…/ra_bridge.il"
        skill RAServeFiles("<workdir>/spool_…")
    """

    def __init__(self, board_path: str, *, executable: str | None = None, launch: bool = True,
                 workdir: str | None = None, startup_timeout_s: float = 300.0, request_timeout_s: float = 600.0,
                 extra_args: tuple[str, ...] = (), poll_s: float = 0.002, keep_files: bool = False) -> None:
        super().__init__()
        self.board_path = str(board_path)
        self.request_timeout_s, self.poll_s, self.keep_files = float(request_timeout_s), float(poll_s), bool(keep_files)
        self.workdir = Path(workdir or tempfile.mkdtemp(prefix="routeagent_allegro_")).resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        # a directory of this conversation only: files of an earlier run can never answer a request
        self.spool = Path(tempfile.mkdtemp(prefix="spool_", dir=self.workdir))
        self.proc = None
        self._log = None
        self.log_path = self.workdir / "allegro.log"
        self._k = 0
        self._open = False
        self._dead = ""                           # why the conversation can no longer be trusted
        lines = f'skill load "{_skill_path(BRIDGE_IL)}"\nskill RAServeFiles("{_skill_path(self.spool)}")\n'
        (self.workdir / "routeagent.scr").write_text(lines + "exit\n")
        if launch:
            exe = find_allegro(executable)
            if not exe:
                raise BridgeError("Allegro executable not found: set ROUTEAGENT_ALLEGRO or pass executable=")
            self._log = open(self.log_path, "w")
            self.proc = subprocess.Popen([exe, "-nograph", "-s", str(self.workdir / "routeagent.scr"),
                                          *_extra_args(extra_args), self.board_path],
                                         cwd=str(self.workdir), stdin=subprocess.DEVNULL, stdout=self._log,
                                         stderr=subprocess.STDOUT,
                                         env=dict(os.environ, ROUTEAGENT_WORKDIR=str(self.workdir)))
        else:
            print(f"Open {self.board_path} in Allegro PCB Editor and type these two lines at its command line:\n\n"
                  + lines + f"\nwaiting up to {startup_timeout_s:.0f}s …", file=sys.stderr, flush=True)
        try:
            self._wait(self.spool / "ready", startup_timeout_s, "the Allegro bridge did not start serving")
        except BaseException:
            self._dead = "never connected"
            self._shutdown()                      # never leave an Allegro (and its license) behind
            raise
        self._open = True

    def _wait(self, path: Path, timeout_s: float, what: str) -> None:
        end = time.monotonic() + timeout_s
        while not path.exists():
            if self.proc is not None and self.proc.poll() is not None:
                raise BridgeError(f"{what}: Allegro exited with {self.proc.returncode}; see {self.log_path}")
            if time.monotonic() >= end:
                raise BridgeError(f"{what} within {timeout_s:.0f}s")
            time.sleep(self.poll_s)

    def _put(self, name: str, text: str) -> None:
        tmp = self.spool / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, self.spool / name)        # the bridge never sees a half-written request

    def _exchange(self, line: str, timeout_s: float | None = None) -> str:
        if not self._open:
            raise BridgeError("transport is closed")
        if self._dead:
            raise BridgeError(f"the Allegro bridge is no longer usable: {self._dead}")
        wait = float(timeout_s) if timeout_s is not None else self.request_timeout_s
        self._k += 1
        k = self._k
        req, rsp, ok = self.spool / f"req_{k}.txt", self.spool / f"rsp_{k}.txt", self.spool / f"rsp_{k}.ok"
        try:
            self._put(req.name, line + "\n")
            self._wait(ok, wait, "no reply from the Allegro bridge")
            reply = rsp.read_text(encoding="utf-8", errors="replace")
        except BridgeError as ex:
            self._dead = str(ex)                  # the bridge is busy or gone: its next reply is not ours
            raise
        except OSError as ex:
            self._dead = f"spool directory failed ({type(ex).__name__}: {ex})"
            raise BridgeError(f"the Allegro bridge is gone: {self._dead}") from ex
        if not self.keep_files:
            for f in (req, rsp, ok):
                try:
                    f.unlink()
                except OSError:
                    pass
        if not reply.strip():
            self._dead = "empty reply"
            raise BridgeError("the Allegro bridge sent an empty reply")
        return reply

    def _shutdown(self) -> None:
        try:
            (self.spool / "stop").write_text("")  # ends the loop of a bridge that is still listening
        except OSError:
            pass
        if self.proc is not None:
            _stop_process(self.proc, bool(self._dead))
            self.proc = None
        if self._log is not None:
            self._log.close()
            self._log = None

    def close(self) -> None:
        if self._open and not self._dead:
            self._open = False
            try:                                      # ask the bridge to leave, and wait for its answer
                self._k += 1
                self._put(f"req_{self._k}.txt", encode_request(self._next, "quit", ()) + "\n")
                self._wait(self.spool / f"rsp_{self._k}.ok", 10.0, "no answer to quit")
            except (BridgeError, OSError) as ex:
                self._dead = str(ex)
        self._open = False
        self._shutdown()
