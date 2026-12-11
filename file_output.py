"""Publish complete local output files without replacing existing work."""
import os
from pathlib import Path
import tempfile


def write_new(destination, data):
    """Expose a complete file once, even if two local operators pick the same name."""
    destination = Path(destination)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".vision-handoff-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # The exclusive hard-link operation fails if a file or symlink exists.
        os.link(staged, destination)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
