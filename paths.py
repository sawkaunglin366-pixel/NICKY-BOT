import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DATA_ROOT = Path(
    os.getenv("NICKY_DATA_DIR", str(PROJECT_DIR))
).resolve()
