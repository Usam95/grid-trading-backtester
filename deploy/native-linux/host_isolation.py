"""Read-only Linux host checks for Paper/Testnet user and file isolation."""

from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import re
import stat
import sys
try:
    import pwd
except ImportError:  # Tests can inject identities on non-Linux hosts.
    pwd = None


USERS = ("gridlab-paper", "gridlab-testnet", "gridlab-operator",
         "gridlab-recorder", "gridlab-observer")
STATE_NAMES = {"gridlab-paper": "gridlab-paper", "gridlab-testnet": "gridlab-testnet"}
_CREDENTIAL_ENV = re.compile(
    r"(?i)(?:^|_)(?:API_KEY|API_SECRET|API_TOKEN|SECRET|TOKEN|PASSWORD|ACCESS_TOKEN|REFRESH_TOKEN|"
    r"CREDENTIAL|PRIVATE_KEY)(?:_|$)|^BINANCE_.*(?:KEY|SECRET)|^AWS_.*(?:KEY|TOKEN)|"
    r"^AZURE_.*(?:KEY|TOKEN|SECRET)"
)


def probe_read_as(path: Path, uid: int, gid: int, groups=None) -> str:
    """Try opening a path as an unprivileged UID in a read-only child process."""
    if not hasattr(os, "fork") or os.name != "posix":
        return "unsupported"
    read_fd, write_fd = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            os.close(read_fd)
            os.setgroups(list(groups) if groups is not None else [gid])
            os.setgid(gid)
            os.setuid(uid)
            flags = os.O_RDONLY
            if path.is_dir():
                flags |= getattr(os, "O_DIRECTORY", 0)
            descriptor = os.open(path, flags)
            os.close(descriptor)
            result = "allowed"
        except OSError as exc:
            result = "denied" if exc.errno in (errno.EACCES, errno.EPERM) else f"error:{exc.errno}"
        except BaseException:
            result = "error:privilege_drop"
        try:
            os.write(write_fd, result.encode("ascii"))
        finally:
            os.close(write_fd)
            os._exit(0)
    os.close(write_fd)
    try:
        result = os.read(read_fd, 128).decode("ascii", errors="replace")
    finally:
        os.close(read_fd)
        _, status = os.waitpid(child, 0)
    return result if os.WIFEXITED(status) else "error:child_exit"


def process_environments(proc_root: Path = Path("/proc")) -> dict[int, list[str]]:
    """Return credential-like environment variable names for numeric real UIDs."""
    found: dict[int, list[str]] = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return {-1: ["<proc-unavailable>"]}
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        try:
            status_text = (entry / "status").read_text(encoding="ascii", errors="replace")
            uid_line = next(line for line in status_text.splitlines() if line.startswith("Uid:"))
            uid = int(uid_line.split()[1])
        except (OSError, StopIteration, ValueError):
            continue
        try:
            raw = (entry / "environ").read_bytes()
        except OSError:
            found.setdefault(uid, []).append("<unreadable-process-environment>")
            continue
        names = []
        for item in raw.split(b"\0"):
            key = item.partition(b"=")[0].decode("ascii", errors="ignore")
            if key and _CREDENTIAL_ENV.search(key):
                names.append(key)
        if names:
            found.setdefault(uid, []).extend(sorted(set(names)))
    return found


def verify_host(*, state_root=Path("/var/lib"), credential=Path("/etc/gridlab-testnet/credential"),
                user_lookup=None, probe=probe_read_as,
                env_by_uid=None, metadata_lookup=os.lstat, root_check=None, group_lookup=None,
                require_linux=True) -> dict:
    """Return named checks and a pass flag; never creates or changes host files."""
    checks = []

    def check(name, passed, detail):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    if require_linux and not sys.platform.startswith("linux"):
        return {"passed": False, "checks": [{"name": "platform", "passed": False,
                                               "detail": "Linux is required"}]}
    root_check = root_check or (lambda: hasattr(os, "geteuid") and os.geteuid() == 0)
    if not root_check():
        return {"passed": False, "checks": [{"name": "root", "passed": False,
                                               "detail": "run as root to probe fixture UIDs"}]}

    user_lookup = user_lookup or (pwd.getpwnam if pwd is not None else None)
    if user_lookup is None:
        return {"passed": False, "checks": [{"name": "user_lookup", "passed": False,
                                               "detail": "POSIX account lookup unavailable"}]}

    identities = {}
    missing = []
    for name in USERS:
        try:
            identities[name] = user_lookup(name)
        except KeyError:
            missing.append(name)
    check("fixture_users", not missing, {"required": list(USERS), "missing": missing})
    if missing:
        return {"passed": False, "checks": checks}

    uid_owners = {name: identities[name].pw_uid for name in USERS}
    distinct = len(set(uid_owners.values())) == len(USERS) and all(uid != 0 for uid in uid_owners.values())
    check("distinct_unprivileged_uids", distinct, uid_owners)
    if group_lookup is None:
        def group_lookup(name, identity):
            return (os.getgrouplist(name, identity.pw_gid)
                    if hasattr(os, "getgrouplist") else [identity.pw_gid])
    groups = {name: group_lookup(name, identities[name]) for name in USERS}

    paths = {name: Path(state_root) / state_name for name, state_name in STATE_NAMES.items()}
    paths["testnet_credential"] = Path(credential)
    for name, path in paths.items():
        owner_name = "gridlab-testnet" if name == "testnet_credential" else name
        try:
            metadata = metadata_lookup(path)
            expected_type = stat.S_ISREG(metadata.st_mode) if name == "testnet_credential" else stat.S_ISDIR(metadata.st_mode)
            mode_ok = (metadata.st_mode & 0o077) == 0
            owner_ok = metadata.st_uid == uid_owners[owner_name]
            check(f"{name}_metadata", expected_type and mode_ok and owner_ok,
                  {"exists": True, "owner": metadata.st_uid, "expected_owner": uid_owners[owner_name],
                   "mode": format(stat.S_IMODE(metadata.st_mode), "04o"),
                   "type_ok": expected_type, "private_mode": mode_ok})
        except OSError as exc:
            check(f"{name}_metadata", False, {"error": type(exc).__name__})

    for target, path in paths.items():
        owner_name = "gridlab-testnet" if target == "testnet_credential" else target
        allowed_uid = uid_owners[owner_name]
        for user in USERS:
            result = probe(path, identities[user].pw_uid, identities[user].pw_gid, groups[user])
            expected = "allowed" if uid_owners[user] == allowed_uid else "denied"
            check(f"access_{user}_to_{target}", result == expected,
                  {"expected": expected, "observed": result})

    env_by_uid = process_environments() if env_by_uid is None else env_by_uid
    offenders = {name: env_by_uid.get(uid, []) for name, uid in uid_owners.items()
                 if env_by_uid.get(uid)}
    scan_issue = bool(env_by_uid.get(-1))
    check("no_credential_environment", not offenders and not scan_issue,
          {"users_with_credential_environment": sorted(offenders)})
    return {"passed": all(item["passed"] for item in checks), "checks": checks}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root", type=Path, default=Path("/var/lib"))
    parser.add_argument("--credential", type=Path,
                        default=Path("/etc/gridlab-testnet/credential"))
    args = parser.parse_args(argv)
    report = verify_host(state_root=args.state_root, credential=args.credential)
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
