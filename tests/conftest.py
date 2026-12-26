import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# P1's window counts stay in memory in tests (a test that wants the disk sets a folder)
os.environ.setdefault("WINDOWS_DIR", "")
