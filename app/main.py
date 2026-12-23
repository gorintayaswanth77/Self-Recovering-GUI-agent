"""Application entry point for the modular Fara-Restore browser agent."""
from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app.interfaces.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
