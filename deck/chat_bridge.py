import importlib
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from deck.bridge.main import main


def take_checkpoint(root: str, session: str) -> Any:
    """Git support is loaded on the first checkpoint, not when every chat starts."""
    return importlib.import_module("deck.features.git").maybe_checkpoint_cwd(root, session)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], take_checkpoint))
