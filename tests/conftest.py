"""Tests never touch the real database. Set before anything imports backend."""

import os
import tempfile

os.environ["AGORA_DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="agora-test-"), "agora.db")
