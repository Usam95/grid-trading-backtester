"""Manual single-shot launcher. No automatic START or restart after a crash."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time


def supported_stage(stage):
    # Forward only an exact stage. The runtime still verifies predecessor
    # custody and requires independent operator confirmation before placement.
    return stage in ("t05", "t06", "t07", "t07auto", "t07auto2", "t07auto3", "t07final")


def configuration():
    env = os.environ
    if (sys.version_info < (3, 11) or env.get("ENVIRONMENT") != "binance-spot-testnet"
            or env.get("HOME") != "/var/lib/gridlab"
            or any(name.startswith("GRIDLAB_TESTNET_") for name in env)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", env["RUN_ID"])
            or not re.fullmatch("[0-9a-f]{40}", env["REVISION"])
            or Path("REVISION").read_text().strip() != env["REVISION"]
            or not supported_stage(env["STAGE"])):
        raise ValueError
    home = Path(env["HOME"])
    directory = home / "runs" / env["RUN_ID"]
    credential = Path(env["CREDENTIALS_DIRECTORY"]) / ".env.testnet.local"
    manifest = Path("/etc/gridlab/manifest.json")
    if (directory.exists() or directory.is_symlink() or directory.parent.resolve() != directory.parent
            or not credential.is_file() or credential.is_symlink() or credential.stat().st_mode & 0o077
            or manifest.is_symlink() or json.loads(manifest.read_text())["environment"] != "testnet"
            or shutil.disk_usage(home).free < 2**30):
        raise ValueError
    return directory, credential, manifest


def supervise(command, stop_command, database):
    stopping = False

    def stop(*args):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    child = subprocess.Popen(command)
    while child.poll() is None:
        if stopping:
            if database.is_file():
                try:
                    if subprocess.run(stop_command, timeout=20).returncode == 0:
                        return child.wait()
                except subprocess.TimeoutExpired:
                    pass
            child.send_signal(signal.SIGINT)
            return child.wait()
        time.sleep(0.25)
    return child.returncode


def main():
    directory, credential, manifest = configuration()
    with Path("/var/lib/gridlab/service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cli = [sys.executable, "-IB", "-m", "gridlab.runtime.testnet_campaign_application"]
        args = ["--directory", str(directory)]
        return supervise(cli + ["run", *args, "--credential-file", str(credential),
                                "--manifest", str(manifest), "--source-revision", os.environ["REVISION"],
                                "--stage", os.environ["STAGE"]],
                         cli + ["stop", *args], directory / "campaign.sqlite3")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print('{"event":"campaign_start_or_supervision_failed"}', flush=True)
        raise SystemExit(1)
