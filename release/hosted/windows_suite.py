"""Run the behavior suite as the same Windows user with reduced rights."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve()
PLUGIN = SCRIPT.parents[2]
REPORT = PLUGIN.parent / "reports" / "behavior.json"
COMMAND = [sys.executable, "-B", "-u", "release/checks.py", "suite", "behavior_tests",
           "--output", str(REPORT)]
START_SECONDS = 60
SUITE_SECONDS = 150 * 60
RUN_KEYS = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")


def account():
    sys.path.insert(0, str(PLUGIN))
    from kit import custody

    user, groups = custody._account()
    if not user or user in ("0", custody.SYSTEM) or None in groups:
        raise RuntimeError("The Windows behavior suite requires a user account.")
    enabled = {name for name in custody.ALL_FILES if groups.get(name, 0) & 4}
    return user, enabled


def run_id():
    run = [os.environ[key] for key in RUN_KEYS if key in os.environ]
    if not run and os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    if len(run) != 2 or not all(re.fullmatch("[1-9][0-9]*", value) for value in run):
        raise SystemExit("Expected numeric GitHub run ID and attempt.")
    return "/".join(run)


def worker(expected_user, run, preflight):
    user, enabled = account()
    if user != expected_user or enabled:
        raise RuntimeError("Expected the same user without administrator or backup operator rights.")
    if run_id() != run:
        raise RuntimeError("Windows worker belongs to another run or attempt.")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PLUGIN, text=True).strip()
    if not head or head != os.environ.get("GITHUB_SHA", head):
        raise RuntimeError("Wrong candidate commit in Windows worker.")
    with tempfile.TemporaryFile(dir=REPORT.parent) as probe:
        probe.write(b"test")
    print(f"Standard user verified for {head}, run {run}, Python {sys.executable}", flush=True)
    return 0 if preflight else subprocess.run(COMMAND, cwd=PLUGIN).returncode


def private_desktop(user, handles):
    """Keep a new, noninteractive station and desktop alive until the job closes."""
    import pywintypes
    import uuid
    import win32api
    import win32con
    import win32security
    import win32service

    sid = win32security.ConvertStringSidToSid(user)
    acl = win32security.ACL()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, win32con.GENERIC_ALL, sid)
    attrs = pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    descriptor = attrs.SECURITY_DESCRIPTOR
    descriptor.SetSecurityDescriptorOwner(sid, False)
    descriptor.SetSecurityDescriptorDacl(True, acl, False)
    protected = win32security.SE_DACL_PROTECTED
    descriptor.SetSecurityDescriptorControl(protected, protected)

    station_name = "Jarvis-" + uuid.uuid4().hex
    desktop_name = "Tests-" + uuid.uuid4().hex
    # Get* returns borrowed handles. Detach them and the explicitly closed handles
    # so pywin32 never closes the original objects or closes a handle twice.
    with ExitStack() as restore:
        original = win32service.GetProcessWindowStation()
        restore.callback(original.Detach)
        thread = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
        restore.callback(thread.Detach)
        create_only = 1  # CWF_CREATE_ONLY in WinUser.h
        station = win32service.CreateWindowStation(station_name, create_only, win32con.WINSTA_CREATEDESKTOP, attrs)
        handles.callback(station.Detach)
        handles.callback(station.CloseWindowStation)
        # Only this launcher selects the new station, just while creating the desktop.
        restore.callback(thread.SetThreadDesktop)
        restore.callback(original.SetProcessWindowStation)
        station.SetProcessWindowStation()
        desktop = win32service.CreateDesktop(desktop_name, 0, win32con.DESKTOP_CREATEWINDOW, attrs)
        handles.callback(desktop.Detach)
        handles.callback(desktop.CloseDesktop)
    return station_name + "\\" + desktop_name


def launch(user, run, preflight, enabled):
    import msvcrt
    import win32api
    import win32con
    import win32event
    import win32job
    import win32process
    import win32security
    from kit import custody

    mode = "preflight" if preflight else "suite"
    command = subprocess.list2cmdline([sys.executable, "-B", "-u", "-X", "utf8", str(SCRIPT),
                                       "--worker", user, run or "-", mode])
    parent = win32api.GetCurrentProcess()
    with ExitStack() as handles:
        def keep(handle):
            handles.callback(handle.Close)
            return handle

        # The only source is this process. No logon or privilege adjustment.
        access = win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE | win32con.TOKEN_ASSIGN_PRIMARY
        current = keep(win32security.OpenProcessToken(parent, access))
        disable = [(win32security.ConvertStringSidToSid(sid), 0) for sid in custody.ALL_FILES]
        reduced = keep(win32security.CreateRestrictedToken(
            current, win32security.DISABLE_MAX_PRIVILEGE, disable, None, None))

        desktop_name = ""
        if (os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                and "S-1-5-32-544" in enabled):
            desktop_name = private_desktop(user, handles)
            print("Using a private noninteractive Windows desktop.", flush=True)

        # Keep the worker and all descendants in a job before running any worker code.
        job = keep(win32job.CreateJobObject(None, ""))
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)

        def redirect(stream):
            handle = msvcrt.get_osfhandle(stream.fileno())
            return keep(win32api.DuplicateHandle(parent, handle, parent, 0, True, win32con.DUPLICATE_SAME_ACCESS))

        startup = win32process.STARTUPINFO()
        startup.lpDesktop = desktop_name
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput = redirect(handles.enter_context(open(os.devnull, "rb")))
        startup.hStdOutput = redirect(sys.stdout)
        startup.hStdError = redirect(sys.stderr)
        flags = win32process.CREATE_SUSPENDED | win32process.CREATE_NO_WINDOW
        process, thread, pid, _ = win32process.CreateProcessAsUser(
            reduced, sys.executable, command, None, None, True, flags, None, str(PLUGIN), startup)
        keep(process)
        keep(thread)
        try:
            win32job.AssignProcessToJobObject(job, process)
        except BaseException:
            win32process.TerminateProcess(process, 1)
            raise
        print(f"Starting Windows {mode} worker {pid}", flush=True)
        win32process.ResumeThread(thread)
        seconds = START_SECONDS if preflight else SUITE_SECONDS
        if win32event.WaitForSingleObject(process, seconds * 1000) != win32event.WAIT_OBJECT_0:
            raise TimeoutError(f"Windows {mode} worker {pid} exceeded {seconds} seconds.")
        code = win32process.GetExitCodeProcess(process)
        print(f"Windows {mode} worker {pid} exited with {code}", flush=True)
        return code


def main():
    if os.name != "nt":
        raise SystemExit("This launcher is for Windows only.")
    if len(sys.argv) == 5 and sys.argv[1] == "--worker" and sys.argv[4] in ("preflight", "suite"):
        return worker(sys.argv[2], None if sys.argv[3] == "-" else sys.argv[3], sys.argv[4] == "preflight")
    if sys.argv[1:] not in ([], ["--preflight"]):
        raise SystemExit("Usage: python -B release/hosted/windows_suite.py [--preflight]")
    os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", os.defpath)
    run = run_id()
    preflight = bool(sys.argv[1:])
    if os.path.lexists(REPORT):
        raise SystemExit("Expected a fresh Windows behavior report.")
    user, enabled = account()
    code = launch(user, run, preflight, enabled)
    if code == 0 and not preflight:
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        if report["made_from"]["run"] != run:
            raise SystemExit("Windows behavior report belongs to another run or attempt.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
