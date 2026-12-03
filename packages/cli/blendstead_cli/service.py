"""Run the worker or coordinator as a background service that starts by itself.

- **Windows**: a Task Scheduler task. ``boot`` starts it at power-on without anyone
  logging in (needs an administrator terminal to register); ``logon`` when you log in.
- **Linux**: a systemd user service. ``boot`` also turns on "lingering" so it starts at
  power-on without a login.
- **macOS**: a launchd LaunchAgent, started at login (turn on automatic login for a
  machine that should render after a power cut).

Services run as the user who installs them, so they use the same data folders,
Blender downloads and caches as running the commands by hand. Settings come from
the ``BLENDSTEAD_*`` environment variables set while installing, plus the program's
own arguments, and are kept in a file only that user can read.
"""

from __future__ import annotations

import getpass
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

from blendstead_core.paths import user_data_dir

PROGRAMS = {"worker": "blendstead-worker", "coordinator": "blendstead-coordinator"}
TASK_FOLDER = "BlendStead"


class ServiceError(Exception):
    pass


@dataclass
class Service:
    role: str  # worker | coordinator
    start: str  # boot | logon
    program: list[str]  # executable and arguments
    env: dict[str, str] = field(default_factory=dict)
    platform: str = sys.platform
    user: str = field(default_factory=getpass.getuser)
    home: Path = field(default_factory=Path.home)
    data_dir: Path = field(default_factory=user_data_dir)

    # --- names and places ---
    @property
    def name(self) -> str:
        return f"blendstead-{self.role}"

    @property
    def folder(self) -> Path:
        return self.data_dir / "services"

    @property
    def log_file(self) -> Path:
        return self.folder / f"{self.name}.log"

    @property
    def task_name(self) -> str:  # Windows
        return f"\\{TASK_FOLDER}\\{self.role.title()}"

    @property
    def label(self) -> str:  # macOS
        return f"org.blendstead.{self.role}"

    def files(self) -> dict[Path, str]:
        """Everything install writes, by path."""
        if self.platform == "win32":
            return {self.folder / f"{self.name}.cmd": windows_launcher(self),
                    self.folder / f"{self.name}.xml": windows_task_xml(self)}
        if self.platform == "darwin":
            return {self.home / "Library" / "LaunchAgents" / f"{self.label}.plist": launchd_plist(self)}
        return {self.folder / f"{self.name}.env": env_file(self.env),
                self.home / ".config" / "systemd" / "user" / f"{self.name}.service": systemd_unit(self)}


def find_program(role: str) -> str:
    """The installed command next to this Python (the uv virtual environment's Scripts/bin)."""
    exe = PROGRAMS[role] + (".exe" if sys.platform == "win32" else "")
    beside = Path(sys.executable).parent / exe
    if beside.is_file():
        return str(beside)
    found = shutil.which(PROGRAMS[role])
    if not found:
        raise ServiceError(f"cannot find {PROGRAMS[role]}; run this from the BlendStead folder with `uv run`")
    return found


def service_env(role: str, token: str | None, extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.startswith("BLENDSTEAD_")}
    if role == "worker":
        if token:
            env["BLENDSTEAD_TOKEN"] = token
        if not env.get("BLENDSTEAD_TOKEN"):
            raise ServiceError("a worker service needs the farm token: pass --token or set BLENDSTEAD_TOKEN")
    else:
        env.pop("BLENDSTEAD_TOKEN", None)  # the coordinator keeps its own token.txt
    env.update(extra)
    return env


# --------------------------------------------------------------------------- Windows


def _cmd_quote(arg: str) -> str:
    return '"' + arg.replace("%", "%%").replace('"', '""') + '"'


def windows_launcher(s: Service) -> str:
    lines = ["@echo off", "rem Started by Task Scheduler; written by `blendstead service install`.",
             "set PYTHONUNBUFFERED=1"]
    lines += [f'set "{k}={v.replace("%", "%%")}"' for k, v in sorted(s.env.items())]
    lines.append(" ".join(_cmd_quote(a) for a in s.program) + f" >> {_cmd_quote(str(s.log_file))} 2>&1")
    return "\r\n".join(lines) + "\r\n"


def windows_task_xml(s: Service) -> str:
    user = escape(_windows_account(s.user))
    if s.start == "boot":
        trigger = "<BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger>"
        logon = "S4U"  # runs without anyone logged in; no password stored
    else:
        trigger = f"<LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>"
        logon = "InteractiveToken"
    launcher = escape(str(s.folder / f"{s.name}.cmd"))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>BlendStead {s.role} (blendstead service install)</Description>
  </RegistrationInfo>
  <Triggers>
    {trigger}
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>{logon}</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>6</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{launcher}</Command>
    </Exec>
  </Actions>
</Task>
"""


def _windows_account(user: str) -> str:
    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{user}" if domain and "\\" not in user else user


def _is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


# --------------------------------------------------------------------------- Linux


def env_file(env: dict[str, str]) -> str:
    def q(v: str) -> str:
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'

    return "".join(f"{k}={q(v)}\n" for k, v in sorted(env.items()))


def _systemd_quote(arg: str) -> str:
    if arg and all(c.isalnum() or c in "-_./:=@+," for c in arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def systemd_unit(s: Service) -> str:
    return f"""[Unit]
Description=BlendStead {s.role}
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
EnvironmentFile={s.folder / f"{s.name}.env"}
Environment=PYTHONUNBUFFERED=1
ExecStart={" ".join(_systemd_quote(a) for a in s.program)}
Restart=always
RestartSec=10
# Rendering is the point of the machine, but keep the desktop usable.
Nice=5

[Install]
WantedBy=default.target
"""


# --------------------------------------------------------------------------- macOS


def launchd_plist(s: Service) -> str:
    return plistlib.dumps({
        "Label": s.label,
        "ProgramArguments": s.program,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", **s.env},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "ProcessType": "Standard",
        "StandardOutPath": str(s.log_file),
        "StandardErrorPath": str(s.log_file),
    }).decode()


# --------------------------------------------------------------------------- install / remove


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise ServiceError(f"{' '.join(cmd[:3])} failed: {(result.stderr or result.stdout).strip()}")
    return result


def _write_private(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
        f.write(text)


def install(s: Service) -> list[str]:
    """Write the files, register the service and start it. Returns what was done, for the user."""
    if s.platform == "darwin" and s.start == "boot":
        raise ServiceError("on macOS services start at login; use --start logon and turn on automatic login")
    if s.platform == "win32" and s.start == "boot" and not _is_admin():
        raise ServiceError("starting at boot needs an administrator terminal on Windows "
                           "(or use --start logon to start when you log in)")
    done = []
    s.folder.mkdir(parents=True, exist_ok=True)
    for path, text in s.files().items():
        _write_private(path, text, "utf-16" if path.suffix == ".xml" else "utf-8")
        done.append(f"wrote {path}")
    if s.platform == "win32":
        _run(["schtasks", "/Create", "/TN", s.task_name, "/XML", str(s.folder / f"{s.name}.xml"), "/F"])
        _run(["schtasks", "/Run", "/TN", s.task_name])
        done.append(f"registered and started the task {s.task_name}")
    elif s.platform == "darwin":
        plist = next(iter(s.files()))
        _run(["launchctl", "unload", str(plist)], check=False)
        _run(["launchctl", "load", "-w", str(plist)])
        done.append(f"loaded {s.label}")
    else:
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "--now", f"{s.name}.service"])
        done.append(f"enabled and started {s.name}.service")
        if s.start == "boot":
            _run(["loginctl", "enable-linger", s.user])
            done.append(f"turned on lingering for {s.user}, so it starts at boot without a login")
    return done


def uninstall(s: Service) -> list[str]:
    done = []
    if s.platform == "win32":
        if _run(["schtasks", "/End", "/TN", s.task_name], check=False).returncode == 0:
            done.append("stopped the task")
        if _run(["schtasks", "/Delete", "/TN", s.task_name, "/F"], check=False).returncode == 0:
            done.append(f"removed the task {s.task_name}")
    elif s.platform == "darwin":
        plist = next(iter(s.files()))
        _run(["launchctl", "unload", "-w", str(plist)], check=False)
        done.append(f"unloaded {s.label}")
    else:
        _run(["systemctl", "--user", "disable", "--now", f"{s.name}.service"], check=False)
        done.append(f"stopped and disabled {s.name}.service")
    for path in s.files():
        if path.exists():
            path.unlink()
            done.append(f"deleted {path}")
    return done


def status(s: Service) -> str:
    if s.platform == "win32":
        r = _run(["schtasks", "/Query", "/TN", s.task_name, "/FO", "LIST"], check=False)
    elif s.platform == "darwin":
        r = _run(["launchctl", "list", s.label], check=False)
    else:
        r = _run(["systemctl", "--user", "status", "--no-pager", f"{s.name}.service"], check=False)
    text = (r.stdout or r.stderr).strip()
    return text or "not installed"


def describe_command(program: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in program)
