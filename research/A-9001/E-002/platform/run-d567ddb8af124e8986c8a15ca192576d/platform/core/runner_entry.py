"""Trusted bootstrap: isolated Python ignores external PYTHONPATH/site customizations."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.runner import compute
compute(sys.argv[1], sys.argv[2] if len(sys.argv)>2 else None)
