"""Backend unit-test bootstrap.

Ensures ``src`` is importable and provides harmless defaults so
importing the app never needs a real database or real secrets.
Existing environment values always win (setdefault).
"""

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("JWT_SECRET_KEY", "unit-test-only-jwt-secret-0123456789abcdef")
os.environ.setdefault("ENVIRONMENT", "test")
