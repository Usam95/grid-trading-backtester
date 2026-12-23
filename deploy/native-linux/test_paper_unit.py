"""Static contract for the dedicated Engineering Paper systemd unit."""

from configparser import ConfigParser
from pathlib import Path


def test_paper_service_is_isolated_and_starts_without_run_arguments():
    unit = ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read(Path(__file__).with_name("gridlab-paper.service"), encoding="utf-8")
    service = unit["Service"]
    assert service["User"] == "gridlab-paper"
    assert service["Group"] == "gridlab-paper-ops"
    assert service["StateDirectory"] == "gridlab-paper"
    assert service["StateDirectoryMode"] == "0700"
    assert service["RuntimeDirectory"] == "gridlab-paper"
    assert service["RuntimeDirectoryMode"] == "0750"
    assert service["ExecStart"] == (
        "/opt/gridlab-paper/current/python/bin/python3 -I "
        "/opt/gridlab-paper/current/paper_service.py"
    )
    assert service["NoNewPrivileges"] == "yes"
    assert service["ProtectSystem"] == "strict"
    assert service["ProtectHome"] == "yes"
    assert service["IPAddressDeny"] == "169.254.169.254/32"
    assert "-/var/lib/gridlab" in service["InaccessiblePaths"].split()
    assert service["CapabilityBoundingSet"] == ""
    assert set(service["RestrictAddressFamilies"].split()) == {"AF_UNIX", "AF_INET", "AF_INET6"}
    assert service["MemoryMax"] == "1G"
    assert service["CPUQuota"] == "100%"
    assert service["TasksMax"] == "64"
    assert service["LimitNOFILE"] == "1024"
    assert service["Restart"] == "on-failure"
    assert not {"EnvironmentFile", "LoadCredential", "SetCredential"} & set(service)
