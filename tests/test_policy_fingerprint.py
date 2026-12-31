"""Review bindings change when trusted projection and provenance code changes."""

from pathlib import Path
from unittest.mock import patch

import pytest

from link_processing.review.broker import policy_fingerprint


@pytest.mark.parametrize("name", [
    "metadata_projection.py", "metadata.py", "notes.py", "interests.py", "publication_dates.py",
    "composition.py", "manual_review.py", "rejections.py", "metadata_migration.py",
])
def test_review_fingerprint_covers_metadata_review_helpers(name):
    original = policy_fingerprint()
    read_bytes = Path.read_bytes

    def changed(self):
        data = read_bytes(self)
        return data + b"\n# synthetic change" if self.name == name else data

    with patch.object(Path, "read_bytes", changed):
        assert policy_fingerprint() != original
