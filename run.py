"""Алиас для тех, кому привычнее `python run.py` вместо `python -m app`.

Работает из любой текущей папки: корень проекта кладём в sys.path сами.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
