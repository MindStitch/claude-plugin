"""Run the Mindstitch plugin: ``python mindstitch_run.py hook <event>`` or ``cli <command>``.

Started by ``run.sh`` with ``-I -X utf8`` (isolated mode: no PYTHONPATH or user site-packages,
and UTF-8 everywhere), so this folder is added to the import path here.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mindstitch.main import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
