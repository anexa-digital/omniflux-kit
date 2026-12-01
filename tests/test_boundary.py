# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The kit stays generic and Anexa's (docs/adr/ADR-001): its code names no customer nor product, calls HTTP only
through httpx2, and every file carries the copyright header."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = sorted(ROOT.glob("packages/*/src/**/*.py"))
PYTHON = sorted(path for path in ROOT.rglob("*.py") if not {".venv", "node_modules", "build", "dist"} & set(path.parts))
HEADER = "# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE."
# Customers, products and a customer's own entities: they belong to the systems and the customer repos.
VOCABULARY = re.compile(
    r"empacor|omnipax|omnitrax|omnilox|procusto|biocirculo|winbox|dynait|\bEMP_|\bDYN_|ubimia", re.IGNORECASE
)
FORBIDDEN_IMPORTS = re.compile(r"^\s*(import|from)\s+(httpx|requests|aiohttp|respx|pytest_httpx)\b", re.MULTILINE)


def test_the_kit_names_no_customer_nor_product() -> None:
    assert SOURCES
    found = [
        f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
        for path in SOURCES
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if VOCABULARY.search(line)
    ]
    assert found == []


def test_http_only_through_httpx2() -> None:
    found = [str(path.relative_to(ROOT)) for path in PYTHON if FORBIDDEN_IMPORTS.search(path.read_text())]
    assert found == []


def test_every_file_carries_the_copyright_header() -> None:
    missing = [str(path.relative_to(ROOT)) for path in PYTHON if not path.read_text().startswith(HEADER)]
    assert missing == []
