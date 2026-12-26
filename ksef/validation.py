from functools import lru_cache
from importlib.resources import files
from typing import Any

from lxml import etree

FA3_SCHEMA = "schemat_FA3_v1-0E.xsd"


class _BundledSchemaResolver(etree.Resolver):  # type: ignore[no-any-unimported]
    """Serve the ministry's shared schemas from the package instead of crd.gov.pl."""

    def resolve(self, url: str, public_id: str, context: Any) -> Any:
        content = files("ksef.xsd").joinpath(url.rsplit("/", 1)[-1]).read_bytes()
        return self.resolve_string(content, context, base_url=url)


@lru_cache(maxsize=1)
def _fa3_schema() -> Any:
    parser = etree.XMLParser(no_network=True)
    parser.resolvers.add(_BundledSchemaResolver())
    source = files("ksef.xsd").joinpath(FA3_SCHEMA).read_bytes()
    return etree.XMLSchema(etree.fromstring(source, parser))


def validate_invoice(xml: str | bytes) -> list[str]:
    """Check an invoice against the official FA(3) schema, offline.

    Returns a list of problems; an empty list means the invoice is valid.
    """
    content = xml.encode("utf-8") if isinstance(xml, str) else xml
    if content.startswith(b"\xef\xbb\xbf"):
        return ["File starts with a UTF-8 byte order mark, which KSeF rejects"]

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError as e:
        return [f"Malformed XML: {e}"]

    docinfo = root.getroottree().docinfo
    if docinfo.doctype:
        return ["DOCTYPE declarations are not allowed"]

    errors = []
    encoding = docinfo.encoding
    if encoding and encoding.upper() != "UTF-8":
        errors.append(f"Encoding must be UTF-8, not {encoding}")
    if root.getroottree().xpath("//processing-instruction()"):
        errors.append("Processing instructions are not allowed")

    schema = _fa3_schema()
    if not schema.validate(root):
        errors.extend(f"Line {e.line}: {e.message}" for e in schema.error_log)
    return errors
