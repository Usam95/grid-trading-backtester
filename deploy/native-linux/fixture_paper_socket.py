"""Single-use, network-isolated systemd fixture for the two-service STOP drill."""

import json
import os
from pathlib import Path
import socket
import sys
import time


def main():
    if not sys.flags.isolated or sys.platform != "linux" or os.getuid() == 0:
        raise RuntimeError("requires isolated non-root Linux")
    root = Path("/opt/gridlab-paper/current").resolve(strict=True)
    state = Path(os.environ["STATE_DIRECTORY"])
    endpoint = Path(os.environ["RUNTIME_DIRECTORY"]) / "operator.sock"
    if not state.name.startswith("gridlab-drill-") or endpoint.parent.name != state.name:
        raise ValueError("use dedicated matching fixture directories")
    sys.path.insert(0, str(root))
    from paper_release import verify_release

    identities = verify_release(root)
    import paper_service

    sys.path.append(str(Path(__file__).resolve().parent))
    from fixture_paper import build_controller

    policy = json.loads((root / "paper-policy.json").read_bytes(),
                        object_pairs_hook=paper_service.unique)
    if any(state.iterdir()):
        raise ValueError("refusing existing state")
    controller = build_controller(paper_service, state, policy, identities, now=paper_service.utc)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(endpoint))
        endpoint.chmod(0o660)
        server.listen(8)
        server.settimeout(1)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                conn, _ = server.accept()
                with conn:
                    paper_service.serve_one(conn, controller)
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                continue
            if None in controller.stops:
                if not all(event.is_set() for event in controller.fixture_session.stops.values()):
                    raise RuntimeError("grid stop was not signalled")
                print("All fixture grids signalled", flush=True)
                return
        raise TimeoutError("fixture STOP deadline exceeded")


if __name__ == "__main__":
    main()
