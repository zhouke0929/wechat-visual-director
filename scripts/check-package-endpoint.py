"""N05: exercise installed launchers, never the source tree or a user's service."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit


def invoke(command, *, expect_error=None):
    result = subprocess.run(command, capture_output=True, timeout=90)
    payload = json.loads(result.stdout)
    if expect_error:
        if result.returncode == 0 or payload.get("ok") is not False or payload["error"]["code"] != expect_error:
            raise RuntimeError(f"Expected {expect_error}, got {payload.get('error', {}).get('code')}")
    elif result.returncode or payload.get("ok") is not True:
        raise RuntimeError(f"Installed command failed: {payload.get('error', {}).get('code')}")
    return payload


def main(install_root, host_home, web, task_id):
    root, host = Path(install_root).resolve(), Path(host_home).resolve()
    port = urlsplit(web).port
    if (root.name != "installed" or not root.parent.name.startswith("wechat-visual-director-package-test")
            or host.parent != root.parent or not port or port < 10000
            or web != f"http://127.0.0.1:{port}"):
        raise ValueError("Expected an isolated package smoke test on a private loopback port.")
    if "VISUAL_DIRECTOR_API_BASE" in os.environ or "VISUAL_DIRECTOR_WEB_BASE" in os.environ:
        raise ValueError("Endpoint environment variables would mask the installed defaults.")

    skill = host / ".codex/skills/wechat-visual-director/scripts"
    if os.name == "nt":
        shell = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
        launcher = [*shell, root / "visual-director.ps1"]
        ensure = [*shell, skill / "ensure-workbench.ps1", "-Isolated", "-InstallRoot", root,
                  "-HostHome", host, "-NoOpen"]
    else:
        launcher = [root / "visual-director"]
        ensure = ["/bin/bash", skill / "ensure-workbench.sh", "--install-root", root,
                  "--host-home", host, "--no-open"]

    def read_endpoint(path):
        data = json.loads(path.read_bytes())
        if data["web_base"] != web or data["api_base"] != web + "/api/v1":
            raise RuntimeError(f"Wrong endpoint in {path.name}.")
        return data

    def reopen():
        # Fail closed before ensure can fall back to the default port or download an installer.
        read_endpoint(root / "install.json")
        if not launcher[-1].is_file():
            raise RuntimeError("Missing installed launcher.")
        ready = invoke(ensure)
        if not ready["workbench_ready"] or ready["workbench_url"] != web or ready["browser_opened"]:
            raise RuntimeError("Skill did not reopen the original workbench headlessly.")
        listing = invoke([*launcher, "task", "list", "--include-unplanned", "--json"])
        if [item["id"] for item in listing["items"]] != [task_id]:
            raise RuntimeError("Reopened launcher did not find the isolated sample task.")

    state = root / "runtime/runtime.json"
    original = read_endpoint(root.parent / "started.json")
    pid = original["processes"]["api"]
    if not pid or read_endpoint(state) != original:
        raise RuntimeError("Doctor or a task command replaced the initial service record.")
    reopen()
    if read_endpoint(state) != original:
        raise RuntimeError("A warm Skill open replaced the running service record.")

    # Reserve the alternate port without listening: even a broken serve must not leave a second API.
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        other = f"http://127.0.0.1:{guard.getsockname()[1]}"
        invoke([*launcher, "serve", "--api-base", other + "/api/v1", "--web-base", other, "--json"],
               expect_error="runtime_address_conflict")
    if read_endpoint(state) != original:
        raise RuntimeError("Rejected port change lost the original process record.")
    stopped = invoke([*launcher, "stop", "--json"])
    if stopped["stopped"].get("api") != pid or state.exists():
        raise RuntimeError("Stop did not retire the original service.")
    deadline = time.monotonic() + 10
    while True:
        with socket.socket() as probe:
            probe.settimeout(0.25)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                break
        if time.monotonic() > deadline:
            raise RuntimeError("Stopped API is still listening.")
        time.sleep(0.1)
    reopen()
    if not read_endpoint(state)["processes"]["api"]:
        raise RuntimeError("Cold Skill open did not retain a manageable API process.")


if __name__ == "__main__":
    main(*sys.argv[1:])
