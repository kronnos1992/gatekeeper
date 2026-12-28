import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["GATEKEEPER_RUNS_DIR"] = tempfile.mkdtemp(prefix="gk-runs-")
os.environ["GATEKEEPER_WEB_DIST"] = str(ROOT / ".no-dist")
os.environ.pop("GATEKEEPER_CONFIG", None)
