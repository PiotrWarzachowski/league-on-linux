#!/usr/bin/env python3
"""Check launch behavior using stub commands; never start or contact a client."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def check():
    (ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="riot-launcher-offline-", dir=ROOT / "build") as directory:
        folder = Path(directory)
        launcher = folder / "launch.sh"
        launcher.write_text((ROOT / "tools/run-riot-client.sh").read_text().replace("@GUEST_HOME@", "/Users/offline-check"))
        (folder / "exec-guest.py").write_text((ROOT / "tools/exec-guest.py").read_text())
        binary_folder = folder / "bin"
        binary_folder.mkdir()
        log = folder / "calls.jsonl"
        stub = f'''#!{sys.executable}
import json, os, sys
record = {{"command": os.path.basename(sys.argv[0]), "args": sys.argv[1:]}}
# The launcher hands the guest to the session supervisor before exec-guest.py.
# Run the supervised command without recording the supervisor itself, so the
# existing assertions still inspect the guest launch that follows.
if record["command"] == "python3" and sys.argv[1:] and os.path.basename(sys.argv[1]) == "session-supervisor.py":
    remainder = sys.argv[2:]
    if "--probe-runtime" in remainder:
        with open({str(log)!r}, "a") as output:
            output.write(json.dumps({{"command": "runtime-probe"}}) + "\\n")
        print("stopped")
        sys.exit(0)
    if "--" in remainder:
        assert remainder[remainder.index("--runtime-at-start") + 1] == "stopped"
        command = remainder[remainder.index("--") + 1:]
        if command and command[0] == "python3":
            os.execv(sys.executable, [sys.executable] + command[1:])
# The launcher starts the guest through exec-guest.py; run it for real.
if record["command"] == "python3" and sys.argv[1:] and os.path.basename(sys.argv[1]) == "exec-guest.py":
    os.execv(sys.executable, [sys.executable] + sys.argv[1:])
if record["command"] == "darling":
    # Descriptors open now were inherited; the one listdir used is closed again before this check.
    def is_open(fd):
        try:
            os.fstat(fd)
            return True
        except OSError:
            return False
    record["fds"] = sorted(fd for fd in map(int, os.listdir("/proc/self/fd")) if is_open(fd))
    record["flags"] = {{key: os.environ.get(key) for key in
        ("RCLOL_APP_ARG3", "RCLOL_APP_ARG3_SLOT", "RCLOL_UX_ARG2", "RCLOL_UX_ARG2_SLOT", "RCLOL_UX_ARG1", "RCLOL_APP_ARGS", "RCLOL_APP_ARG2", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "DARLING_XSHM_LIBRARY",
         "WAYLAND_DISPLAY", "XAUTHORITY", "DRI_PRIME", "MESA_NO_ERROR", "__GL_THREADED_OPTIMIZATIONS", "SHELL")}}
record["hud"] = {{key: os.environ.get(key) for key in ("MANGOHUD", "DISABLE_MANGOHUD")}}
with open({str(log)!r}, "a") as output:
    output.write(json.dumps(record) + "\\n")
'''
        for name in ("python3", "darling"):
            path = binary_folder / name
            path.write_text(stub)
            path.chmod(0o755)
        env = dict(os.environ)
        env.pop("RIOT_LAUNCHER_HOST", None)
        env.pop("RCLOL_LAUNCH_PRODUCT", None)
        env["PATH"] = str(binary_folder) + os.pathsep + env.get("PATH", "")
        prefix = folder / "prefix"
        shared_client = prefix / "Users/Shared/Riot Games/Riot Client.app"
        (shared_client / "Contents/MacOS").mkdir(parents=True)
        # A link an earlier launcher made in /Applications is removed, as macOS has none.
        (prefix / "Applications").mkdir(parents=True)
        (prefix / "Applications/Riot Client.app").symlink_to("../Users/Shared/Riot Games/Riot Client.app")
        env["DPREFIX"] = str(prefix)
        env.pop("RIOT_GUEST_HOME", None)
        (folder / "runtime-paths.sh").write_text(
            (ROOT / "tools/runtime-paths.sh").read_text()
            .replace("@DPREFIX@", str(prefix)).replace("@GUEST_HOME@", "/Users/offline-check"))
        env["DYLD_INSERT_LIBRARIES"] = "/Users/offline-check/zzlogdir.dylib:/tmp/inherited.dylib"
        env["RCLOL_APP_ARGS"] = "--inherited-shim-argument"
        env["RCLOL_APP_ARG2"] = "--inherited-shim-argument-2"
        env["MANGOHUD"] = "1"
        env.pop("DISABLE_MANGOHUD", None)
        env["RCLOL_NATIVE_VPX"] = "1"
        env["RCLOL_LEAGUE_UX_TUNING"] = "1"
        env["XDG_RUNTIME_DIR"] = "/run/user/offline-check"
        env.pop("RCLOL_DISCORD_RPC", None)
        # Inherited legacy settings must not re-enable inspection or unlimited frames.
        env.update({
            "RCLOL_APP_ARG3": "--inspect=127.0.0.1:9229",
            "RCLOL_APP_ARG3_SLOT": "--session-id=",
            "RCLOL_UX_ARG2": "--disable-frame-rate-limit",
            "RCLOL_UX_ARG2_SLOT": "--crash-environment=",
            "RCLOL_UNTHROTTLED_BEGIN_FRAMES": "1",
            "RCLOL_FOREGROUND_SCHEDULING": "1",
            "RCLOL_LEAGUE_UPDATE_HANDOFF": "1",
            "RCLOL_OPEN_URL_BRIDGE": "1",
            "RCLOL_DISABLE_GPU_VSYNC": "1",
        })
        # Leaked host descriptors, including multi-digit ones, must not reach the guest.
        leaked = list(os.pipe())
        for target in (12, 200):
            leaked.append(os.dup2(leaked[0], target, inheritable=False))
        try:
            subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True, pass_fds=leaked)
        finally:
            for fd in leaked:
                os.close(fd)
        records = [json.loads(line) for line in log.read_text().splitlines()]
        probe = next(i for i, record in enumerate(records) if record["command"] == "runtime-probe")
        roots = next(i for i, record in enumerate(records)
                     if record["command"] == "python3" and
                     Path(record["args"][0]).name == "ensure-darling-root-certificates.py")
        assert probe < roots, "runtime ownership was captured after certificate startup"
        maintenance = [r for r in records if r["command"] == "python3"]
        assert [Path(r["args"][0]).name for r in maintenance] == [
            "runtime_paths.py", "ensure-darling-runtime.py", "ensure-darling-service-accounts.py", "ensure-league-runtime-layout.py",
            "ensure-darling-root-certificates.py",
        ], "unexpected automatic helper"
        launches = [r for r in records if r["command"] == "darling"]
        assert len(launches) == 1, "unexpected launch count"
        for record in records:
            if record["command"] == "runtime-probe":
                continue
            assert record["hud"] == {"MANGOHUD": None, "DISABLE_MANGOHUD": "1"}, "MangoHud survived before a runtime helper"
        launch = launches[0]
        assert launch["fds"] == [0, 1, 2], f"inherited descriptors reached the guest: {launch['fds']}"
        assert all(launch["flags"][key] is None for key in (
            "RCLOL_APP_ARG3", "RCLOL_APP_ARG3_SLOT", "RCLOL_UX_ARG2", "RCLOL_UX_ARG2_SLOT"
        )), "inherited inspector/unlimited-frame argument survived"
        assert all(launch["flags"][key] is None for key in (
            "DYLD_INSERT_LIBRARIES", "RCLOL_APP_ARGS", "RCLOL_APP_ARG2", "RCLOL_UX_ARG1"
        )), "injection or former shim settings survived"
        assert all(launch["flags"][key] for key in (
            "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "DARLING_XSHM_LIBRARY"
        )), "Darling runtime overrides lost"
        assert "--launch-product=league_of_legends" in launch["args"], "product launch lost"
        # Started where macOS runs it, without --app-root, and directly (`darling exec`), not
        # through `bash --login -c`.
        assert launch["args"][0] == "exec", f"client not started with darling exec: {launch['args'][0]}"
        assert launch["args"][1] == str(shared_client / "Contents/MacOS/RiotClientServices"), \
            f"client not started from /Users/Shared: {launch['args'][1]}"
        assert not any(arg.startswith("--app-root=") for arg in launch["args"]), "--app-root passed"
        assert not os.path.lexists(prefix / "Applications/Riot Client.app"), "legacy /Applications link kept"
        assert "--log-dir=/Users/offline-check/Library/Logs/Riot Games/Riot Client" in launch["args"], "absolute log directory lost"
        # Discord Rich Presence: the guest's XDG_RUNTIME_DIR must lead out to the host socket.
        assert os.readlink(prefix / "run/user/offline-check/discord-ipc-0") == \
            "/Volumes/SystemRoot/run/user/offline-check/discord-ipc-0", "Discord IPC link missing"
        # The Discord SDK writes launch commands into this folder, which it does not create.
        assert (prefix / "Users/offline-check/Library/Application Support/discord/games").is_dir(), \
            "Discord games folder missing"
        # Riot's CheckInstalls agent writes its plist here without creating the folder.
        launch_agents = prefix / "Users/offline-check/Library/LaunchAgents"
        assert launch_agents.is_dir(), "LaunchAgents folder missing"
        assert launch_agents.stat().st_mode & 0o777 == 0o700, "LaunchAgents mode is not 700"
        assert launch_agents.stat().st_uid == os.getuid(), "LaunchAgents is not owned by the user"
        # ~/Library and its folders get the macOS modes: Darling's 755 template folders
        # become 700, the folders macOS keeps at 755 stay, and other modes are left alone.
        library = prefix / "Users/offline-check/Library"
        for name, mode in (("Preferences", 0o755), ("Cookies", 0o755), ("Keychains", 0o700), ("Custom", 0o750),
                           ("Audio", 0o755), ("Audio/Plug-Ins", 0o755), ("Audio/Plug-Ins/Vendor", 0o755),
                           ("Documentation", 0o755), ("Third Party", 0o755), ("Weather", 0o750)):
            (library / name).mkdir(exist_ok=True)
            (library / name).chmod(mode)
        # A folder a user filled, or replaced with a link or file, is never touched.
        for name in ("Reminders", "Safari"):
            if (library / name).is_dir():
                (library / name).rmdir()
        (library / "Reminders").write_text("")
        (library / "Safari").symlink_to("Custom")
        library.chmod(0o755)
        subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True, umask=0o077)
        for name, mode in (("", 0o700), ("Preferences", 0o700), ("Cookies", 0o755), ("Keychains", 0o755),
                           ("Custom", 0o750), ("LaunchAgents", 0o700), ("Third Party", 0o700),
                           # The User Template's folders and first-login containers are 700 on macOS 15.5,
                           ("Audio", 0o700), ("Audio/Plug-Ins", 0o700), ("Audio/Sounds/Banks", 0o700),
                           ("FontCollections", 0o700), ("Containers", 0o700), ("Group Containers", 0o700),
                           ("Application Scripts", 0o700),
                           # those system services make at the first login 755, whatever the umask.
                           ("Accounts", 0o755), ("IdentityServices", 0o755), ("Metadata", 0o755),
                           ("WebKit", 0o755), ("Weather", 0o750)):
            actual = (library / name).stat().st_mode & 0o777
            assert actual == mode, f"~/Library/{name} mode is {actual:o}, not {mode:o}"
        assert (library / "Audio/Plug-Ins/Vendor").stat().st_mode & 0o777 == 0o755, \
            "a folder below the template's Audio folders changed mode"
        assert not (library / "Documentation").exists(), "Darling's empty Documentation folder kept"
        assert (library / "Reminders").is_file() and (library / "Safari").is_symlink(), \
            "an existing Library entry was replaced"
        assert not (library / "Mobile Documents").exists(), "iCloud-only folder created"
        (library / "Reminders").unlink()
        (library / "Safari").unlink()
        (library / "Documentation").mkdir()
        (library / "Documentation/note").write_text("")
        subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True)
        assert (library / "Documentation/note").is_file(), "a Documentation folder with files was removed"
        assert (library / "Reminders").is_dir() and (library / "Safari").is_dir(), "missing folders not created"
        # Without XDG_RUNTIME_DIR the guest searches its TMPDIR, the account's
        # /var/folders/<bucket>/<name>/T as on macOS (700, like dirhelper makes it).
        guest_tmp = prefix / "private/var/folders/zz/zyxvpxvq6csfxvn_n00001ym0000gn/T"
        no_runtime_dir = {k: v for k, v in env.items() if k != "XDG_RUNTIME_DIR"}
        subprocess.run(["sh", str(launcher)], env=no_runtime_dir, check=True, capture_output=True, text=True)
        assert os.readlink(guest_tmp / "discord-ipc-0").startswith("/Volumes/SystemRoot/"), \
            "Discord IPC link missing from the guest TMPDIR"
        assert guest_tmp.stat().st_mode & 0o777 == 0o700, "guest TMPDIR is not 700"
        # Opting out removes the links an earlier launch left behind, including those in the
        # TMPDIR fallback and in /private/tmp, which held them before TMPDIR moved.
        (prefix / "private/tmp").mkdir(parents=True)
        (prefix / "private/tmp/discord-ipc-0").symlink_to("/Volumes/SystemRoot/tmp/discord-ipc-0")
        # LaunchAgents must also be created with Discord off, and stay 700 under a permissive umask.
        launch_agents.rmdir()
        subprocess.run(["sh", str(launcher)], env={**env, "RCLOL_DISCORD_RPC": "0"}, check=True, capture_output=True, text=True, umask=0o000)
        assert launch_agents.is_dir(), "LaunchAgents folder missing with Discord disabled"
        assert launch_agents.stat().st_mode & 0o777 == 0o700, "LaunchAgents mode depends on the umask"
        assert launch_agents.stat().st_uid == os.getuid(), "LaunchAgents is not owned by the user"
        assert not any(os.path.lexists(prefix / directory / f"discord-ipc-{n}")
                       for directory in ("run/user/offline-check", "private/tmp", guest_tmp.relative_to(prefix))
                       for n in range(10)), \
            "stale Discord IPC link kept"
        # An inherited injection must also be absent for first-time installation.
        env["RIOT_LAUNCHER_HOST"] = str(folder / "Install Riot.app/Contents/MacOS/RiotClientServices")
        env["DISABLE_MANGOHUD"] = "0"  # Inherited settings cannot override launcher policy.
        subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True)
        install = json.loads(log.read_text().splitlines()[-1])
        assert install["args"][:2] == ["exec", env["RIOT_LAUNCHER_HOST"]]
        assert "--skip-to-install" in install["args"]
        assert not any(arg.startswith("--app-root=") for arg in install["args"])
        assert install["flags"]["DYLD_INSERT_LIBRARIES"] is None
        assert install["hud"] == {"MANGOHUD": None, "DISABLE_MANGOHUD": "1"}
        env.pop("RIOT_LAUNCHER_HOST")
        env.pop("DYLD_INSERT_LIBRARIES")
        subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True)
        clean = json.loads(log.read_text().splitlines()[-1])
        assert clean["flags"]["DYLD_INSERT_LIBRARIES"] is None
        assert clean["hud"] == {"MANGOHUD": None, "DISABLE_MANGOHUD": "1"}
        # The opt-in host environment filter drops session metadata but never the launcher's GPU tuning.
        env.update({"RCLOL_FILTER_HOST_ENV": "1", "WAYLAND_DISPLAY": "wayland-0", "XAUTHORITY": "/tmp/xauth",
                    "DRI_PRIME": "1", "SHELL": "/bin/fish"})
        env.pop("MESA_NO_ERROR", None)
        env.pop("__GL_THREADED_OPTIMIZATIONS", None)
        subprocess.run(["sh", str(launcher)], env=env, check=True, capture_output=True, text=True)
        filtered = json.loads(log.read_text().splitlines()[-1])["flags"]
        assert filtered["WAYLAND_DISPLAY"] is None and filtered["SHELL"] == "/bin/zsh", "host session metadata survived"
        assert (filtered["XAUTHORITY"], filtered["DRI_PRIME"]) == ("/tmp/xauth", "1"), "X11/GPU selection lost"
        assert (filtered["MESA_NO_ERROR"], filtered["__GL_THREADED_OPTIMIZATIONS"]) == ("1", "0"), "launcher GPU tuning lost"
        print("LAUNCHER_OFFLINE pass=1 installed=PASS installer=PASS inherited_injection=absent runtime=preserved inherited_fds=closed host_env_filter=PASS mangohud=disabled discord_ipc=linked")


if __name__ == "__main__":
    check()
