import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location("paper_sources", HERE / "paper_sources.py")
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)


def test_staged_paper_sources_are_deterministic_and_isolated(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    files = sources.stage_sources(REPO, first)
    assert files == sources.stage_sources(REPO, second)
    for name in files:
        assert hashlib.sha256((first / name).read_bytes()).digest() == hashlib.sha256(
            (second / name).read_bytes()
        ).digest()
    assert not any(name.startswith(("gridlab/research/", "gridlab/studio/")) for name in files)
    forbidden = {"testnet.py", "testnet_signing.py", "testnet_transport.py",
                 "testnet_private_api.py", "testnet_campaign_application.py"}
    assert not any(Path(name).name in forbidden for name in files)
    script = """
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
import gridlab.runtime.paper_campaign_workers
import gridlab.runtime.paper_campaign_history
from gridlab.runtime.paper_campaign_recovery import writer_lease
with writer_lease(root, 'fixture'):
    pass
for name, module in tuple(sys.modules.items()):
    if name == 'gridlab' or name.startswith('gridlab.'):
        assert Path(module.__file__).resolve().is_relative_to(root), name
assert 'gridlab.runtime.testnet_signing' not in sys.modules
assert 'gridlab.runtime.testnet_transport' not in sys.modules
"""
    subprocess.run([sys.executable, "-I", "-c", script, str(first)], cwd=tmp_path, check=True)
