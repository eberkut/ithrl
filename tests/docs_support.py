"""Read walkthrough inputs from the published guides."""

import re
from pathlib import Path


def guide_example(page: str, heading: str, language: str = "toml") -> str:
    """Return the single matching fenced example directly under a second-level heading."""
    source = (Path(__file__).parents[1] / "docs" / page).read_text(encoding="utf-8")
    _, marker, rest = source.partition(f"\n## {heading}\n")
    assert marker, f"Missing section in {page}: {heading}"
    section = re.split(r"^#{1,6} ", rest, maxsplit=1, flags=re.M)[0]
    blocks = re.findall(rf"^```{language}\n(.*?)^```$", section, re.M | re.S)
    assert len(blocks) == 1, f"Expected one {language} example in {page} under {heading}"
    block = blocks[0]
    assert isinstance(block, str)
    return block
