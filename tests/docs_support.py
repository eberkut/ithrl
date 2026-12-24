"""Read walkthrough inputs from the published guides."""

import re
from pathlib import Path


def guide_example(page: str, heading: str, language: str = "toml") -> str:
    """Return the single matching fenced example directly under the named heading."""
    source = (Path(__file__).parents[1] / "docs" / page).read_text(encoding="utf-8")
    match = re.search(rf"^#{{2,3}} {re.escape(heading)}$", source, re.M)
    assert match, f"Missing section in {page}: {heading}"
    rest = source[match.end() :]
    section = re.split(r"^#{1,6} ", rest, maxsplit=1, flags=re.M)[0]
    blocks = re.findall(rf"^```{language}\n(.*?)^```$", section, re.M | re.S)
    assert len(blocks) == 1, f"Expected one {language} example in {page} under {heading}"
    block = blocks[0]
    assert isinstance(block, str)
    return block
