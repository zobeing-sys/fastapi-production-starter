import sys
from pathlib import Path

# The prototype is standalone: make mcd_proto importable without installing it and without
# touching the application's import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
