"""Source-bound facts. Only deterministic parsers publish commercial values."""

import re
from decimal import Decimal

from devpilot.control.policy import digest
from devpilot.domain import ID, Contract


class Fact(Contract):
    source: ID
    passage: str
    category: str
    product: ID | None = None
    cents: int | None = None


def normalize(value):
    return " ".join(value.replace("**", "").replace("`", "").split())


def passage(document, excerpt):
    """Return original source lines, never a generated paraphrase or isolated negation."""
    quote = normalize(excerpt)
    if not quote or len(quote) < 6:
        return None
    lines = document.splitlines()
    for width in range(1, min(len(lines), 10) + 1):
        for i in range(len(lines) - width + 1):
            j = i + width
            source = "\n".join(lines[i:j]).strip()
            if quote in normalize(source):
                return source

    return None


PRICE = re.compile(
    r"^\s*[-*]\s+(?P<id>[\w.-]+):\s+(?P<name>[^(.]+?)(?:\s*\([^)]*\))?\.\s+"
    r"(?P<label>Pilot price|Price):\s*\$(?P<amount>\d+(?:,\d{3})*(?:\.\d{2})?)"
    r"(?:/month)?\s*\((?P<cents>\d+) cents\)(?:[.,]|$)",
    re.IGNORECASE,
)


def parse_documents(documents, product_ids):
    products, facts, conflicting = {}, {}, set()
    for ref, document in documents.items():
        for line in document.splitlines():
            text = normalize(line)
            m = PRICE.match(text)
            fact = None
            if m and m["id"] in product_ids:
                pid, cents = m["id"], int(m["cents"])
                if not cents or Decimal(m["amount"].replace(",", "")) * 100 != cents:
                    conflicting.add(pid)
                    continue
                product = {
                    "name": m["name"].strip(),
                    "prices_cents": [cents],
                    "evidence": {},
                }
                if pid in products and products[pid] != product:
                    conflicting.add(pid)
                products[pid] = product
                fact = Fact(
                    source=ref,
                    passage=line,
                    category=m["label"].lower(),
                    product=pid,
                    cents=cents,
                )
            elif re.match(r"^R\d+[.]\s", text):
                fact = Fact(source=ref, passage=line, category="rule")
            elif re.match(r"^- ev-[\w.-]+:", text):
                # A catalogue line may contain exclusions. Do not attach it to arbitrary products.
                fact = Fact(source=ref, passage=line, category="catalogue")
            if fact:
                facts[digest(ref, line)] = fact
    return {k: v for k, v in products.items() if k not in conflicting}, facts
