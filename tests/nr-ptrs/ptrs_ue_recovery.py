"""UE process ownership and fresh gNB context tracking for the PT-RS runner."""
import csv
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import time


class LinkLost(RuntimeError):
    pass


class LiveMetrics:
    def __init__(self, path, stale_seconds, ue_id=None):
        self.file = path.open()
        self.fields = next(csv.reader([self.file.readline()]))
        self.stale_seconds = stale_seconds
        self.ue_id = ue_id
        self.states = {}
        self.bound = None
        self.started = time.monotonic()

    def poll(self):
        while True:
            position = self.file.tell()
            line = self.file.readline()
            if not line.endswith("\n"):
                self.file.seek(position)
                break
            row = dict(zip(self.fields, next(csv.reader([line]))))
            if not row.get("ue_id"):
                continue
            ue_id = int(row["ue_id"])
            if self.ue_id is None:
                self.ue_id = ue_id
            state = self.states.setdefault(ue_id, dict(epoch=0, profile=None, sync="unknown"))
            if row.get("event") == "UE context created":
                state.update(epoch=state["epoch"]+1, profile=None, sync="unknown", rnti=row.get("rnti"))
            if row.get("phase") == "configured":
                state["profile"] = tuple(row.get(k) for k in ("profile_offset", "profile_L", "profile_K"))
                # Counts completions, so reapplying an identical profile is observable.
                state["configured"] = state.get("configured", 0) + (row.get("kind") == "event")
            elif row.get("phase") in ("transition", "disconnected", "uncertain"):
                state["profile"] = None
            if row.get("phase") in ("disconnected", "uncertain"):
                state["sync"] = "out-of-sync"
            if row.get("kind") == "sample":
                if state.get("rnti") and state["rnti"] != row.get("rnti"):
                    state["epoch"] += 1
                    state["profile"] = None
                state.update(rnti=row.get("rnti"), sync=row.get("sync"), last_sample=time.monotonic())
                if row.get("sync") == "in-sync":
                    state["last_good_utc"] = row.get("observed_utc")
                    state["last_good"] = state["last_sample"]

    @property
    def current(self):
        return self.states.get(self.ue_id, {})

    @property
    def seen(self):
        return "last_sample" in self.current

    @property
    def profile(self):
        return self.current.get("profile")

    @property
    def configured_count(self):
        return self.current.get("configured", 0)

    def bind(self, ue_id):
        self.ue_id = ue_id
        state = self.current
        self.bound = (state.get("rnti"), state.get("epoch"))

    def candidate(self, since, rnti=None):
        self.poll()
        candidates = [ue for ue, s in self.states.items() if s.get("sync") == "in-sync"
                      and s.get("last_sample", 0) >= since
                      and time.monotonic()-s.get("last_sample", 0) < self.stale_seconds
                      and (rnti is None or s.get("rnti", "").lower() == rnti.lower())]
        if len(candidates) > 1:
            raise RuntimeError("Multiple fresh in-sync UE contexts: cannot safely choose the reconnected UE")
        return candidates[0] if candidates else None

    def check(self, expected=None):
        self.poll()
        state = self.current
        if self.bound and self.bound != (state.get("rnti"), state.get("epoch")):
            raise LinkLost("UE context changed")
        if self.seen and state.get("sync") != "in-sync":
            raise LinkLost("UE is out of sync")
        if time.monotonic()-state.get("last_sample", self.started) > self.stale_seconds:
            raise LinkLost("No fresh per-UE MAC metrics")
        if expected and self.profile != tuple(map(str, expected)):
            raise LinkLost("PT-RS profile changed or was lost")

    def close(self):
        self.file.close()


class UEProcess:
    """Adopt one explicitly selected software UE, or manage a supplied argv command."""
    def __init__(self, directory, command_file=None, pid=None, log_dir=None):
        self.directory = directory
        # Modem threads write their logs synchronously; a RAM-backed log_dir
        # keeps disk journaling stalls out of the real-time radio path.
        self.log_dir = log_dir
        self.process = None
        self.handle = None
        self.restarts = 0
        self.command = json.loads(command_file.read_text()) if command_file else None
        self.cwd = str(log_dir or Path.cwd())
        if command_file and (not isinstance(self.command, list) or not self.command or
                             not all(isinstance(x, str) and x for x in self.command)):
            raise RuntimeError("--ue-command-json must contain a nonempty JSON array of command arguments")
        if not self.command and pid is None:
            candidates = {}
            for item in Path('/proc').iterdir():
                if not item.name.isdigit():
                    continue
                try:
                    if Path(os.readlink(item/'exe')).name != 'nr-uesoftmodem':
                        continue
                    status = (item/'status').read_text()
                    parent = int(next(s.split()[1] for s in status.splitlines() if s.startswith('PPid:')))
                    candidates[int(item.name)] = parent
                except (OSError, StopIteration):
                    continue
            roots = [p for p, parent in candidates.items() if parent not in candidates]
            if len(roots) != 1:
                raise RuntimeError("Cannot identify one software UE. Run with sudo and --ue-pid PID, "
                                   "or provide --ue-command-json FILE; --no-restart-ue waits for self-reconnection")
            pid = roots[0]
        self.pid = pid
        self.adopted = pid is not None
        self.start_token = None
        self.children = {}
        if pid is not None:
            task = Path('/proc')/str(pid)
            try:
                if Path(os.readlink(task/'exe')).name != 'nr-uesoftmodem':
                    raise RuntimeError("--ue-pid must identify nr-uesoftmodem itself, not sudo")
                self.start_token = self.token(pid)
                if not self.command:
                    self.command = [v.decode() for v in (task/'cmdline').read_bytes().split(b'\0') if v]
                self.cwd = os.readlink(task/'cwd')
                os.kill(pid, 0)  # check permission before beginning an experiment
                # OAI may fork a helper. Record only descendants of this exact UE.
                parents = {}
                for item in Path('/proc').iterdir():
                    if not item.name.isdigit():
                        continue
                    try:
                        if Path(os.readlink(item/'exe')).name == 'nr-uesoftmodem':
                            parents[int(item.name)] = int(next(s.split()[1] for s in (item/'status').read_text().splitlines() if s.startswith('PPid:')))
                    except (OSError, StopIteration):
                        pass
                pending = {pid}
                while pending:
                    found = {p for p, parent in parents.items() if parent in pending and p != pid}
                    for child in found:
                        self.children[child] = self.token(child)
                    pending = found
            except PermissionError as exc:
                raise RuntimeError("Cannot manage root-owned UE; run the experiment with sudo") from exc

    @staticmethod
    def token(pid):
        # Linux /proc stat starttime protects against signaling a reused PID.
        return (Path('/proc')/str(pid)/'stat').read_text().rsplit(')', 1)[1].split()[19]

    def alive(self):
        if self.process is not None:
            return self.process.poll() is None
        if not self.pid:
            return False
        try:
            fields = (Path('/proc')/str(self.pid)/'stat').read_text().rsplit(')', 1)[1].split()
            return fields[0] != 'Z' and fields[19] == self.start_token
        except OSError:
            return False

    def exit_description(self):
        detail = "Software UE process exited"
        if self.process is not None:
            code = self.process.poll()
            if code is not None:
                if code < 0:
                    detail += f" ({signal.Signals(-code).name})"
                else:
                    detail += f" (exit code {code})"
            if self.handle:
                detail += f"; see {self.handle.name}"
        else:
            detail += " (exit status unavailable for adopted process)"
        return detail

    def radio_identity(self):
        """Match managed OAI UE to its gNB context, even with other phones attached."""
        if not self.handle or not any(Path(v).name == 'nr-uesoftmodem' for v in self.command):
            return False, None
        with open(self.handle.name, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell()-131072))
            data = f.read().decode(errors='replace')
        matches = re.findall(r'UE 0 RNTI ([0-9a-fA-F]+) stats', data)
        return True, matches[-1].lower() if matches else None

    def terminate(self):
        if not self.alive():
            return
        for sig, delay in ((signal.SIGINT, 5), (signal.SIGTERM, 3), (signal.SIGKILL, 2)):
            if self.process:
                try:
                    os.killpg(self.process.pid, sig)
                except ProcessLookupError:
                    break
            else:
                for child, token in self.children.items():
                    try:
                        if self.token(child) == token:
                            os.kill(child, sig)
                    except ProcessLookupError:
                        pass
                    except FileNotFoundError:
                        pass
                try:
                    os.kill(self.pid, sig)
                except ProcessLookupError:
                    break
            deadline = time.monotonic()+delay
            while self.alive() and time.monotonic() < deadline:
                time.sleep(.1)
            if not self.alive():
                break
        if self.alive():
            raise RuntimeError("Software UE did not terminate")

    def restart(self):
        self.terminate()
        if self.handle:
            self.handle.close()
        self.restarts += 1
        name = f"ue-restart-{self.restarts}.log"
        if self.log_dir:
            self.handle = (self.log_dir/name).open('w')
            (self.directory/name).symlink_to(self.log_dir/name)
        else:
            self.handle = (self.directory/name).open('w')
        self.process = subprocess.Popen(self.command, cwd=self.cwd, stdout=self.handle,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        self.pid = self.process.pid
        self.start_token = self.token(self.pid)
        return self.pid

    def close(self):
        # Leave the radio connected at exit, like the UE originally launched by the user.
        if self.handle:
            self.handle.close()
