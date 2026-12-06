"""Safe XML intake. defusedxml refuses entity expansion, external entities and DTDs, so a
hostile file cannot read local files or exhaust memory. Structure is then checked against a
small declared shape (root tag, record tag, required fields)."""

from dataclasses import dataclass

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeET

from ...connectors.base import InvalidFile

MAX_XML_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class XmlSpec:
    root_tag: str
    record_tag: str
    required_fields: tuple[str, ...]
    optional_fields: tuple[str, ...] = ()
    max_records: int = 50_000


def validate_xml(content: bytes, spec: XmlSpec) -> list[dict[str, str | None]]:
    """Return one dict per record, or raise InvalidFile."""
    if len(content) > MAX_XML_BYTES:
        raise InvalidFile("the XML file is too large")
    try:
        root = SafeET.fromstring(content, forbid_dtd=True)
    except DefusedXmlException as error:
        raise InvalidFile("the XML uses a DTD or entities, which are not accepted") from error
    except SafeET.ParseError as error:
        raise InvalidFile(f"the XML is not well formed: {error}") from error
    if root.tag != spec.root_tag:
        raise InvalidFile(f"expected root element <{spec.root_tag}>, found <{root.tag}>")
    allowed = set(spec.required_fields) | set(spec.optional_fields)
    records: list[dict[str, str | None]] = []
    errors: list[str] = []
    for index, node in enumerate(root, start=1):
        if node.tag != spec.record_tag:
            errors.append(f"record {index}: unexpected element <{node.tag}>")
            continue
        fields = {child.tag: (child.text or "").strip() or None for child in node}
        problems = [f"{name} is required" for name in spec.required_fields if not fields.get(name)]
        problems += [f"unknown field {name}" for name in fields if name not in allowed]
        if problems:
            errors.append(f"record {index}: " + ", ".join(problems))
            continue
        records.append({name: fields.get(name) for name in allowed})
        if len(records) > spec.max_records:
            raise InvalidFile(f"more than {spec.max_records} records")
    if errors:
        raise InvalidFile("; ".join(errors[:20]))
    if not records:
        raise InvalidFile("the XML has no records")
    return records
