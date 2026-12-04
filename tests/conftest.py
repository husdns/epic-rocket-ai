import os
import tempfile

# Keep the module-level app (app.main.app) away from the real data/ database during tests.
os.environ.setdefault("EPIC_ROCKET_DB", os.path.join(tempfile.mkdtemp(prefix="epic-rocket-test-"), "import.db"))
