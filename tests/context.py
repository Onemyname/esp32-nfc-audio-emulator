"""Makes the package and the example importable when the tests run from a checkout."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "examples", "evo_player")):
    if path not in sys.path:
        sys.path.insert(0, path)
