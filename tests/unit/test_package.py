import re

import source_to_tap


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", source_to_tap.__version__)
