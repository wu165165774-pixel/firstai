from __future__ import annotations

import io
import json
import posixpath
import zipfile

from contextlib import contextmanager
from typing import Iterator
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


_CONTENT_TYPES_NS = (
    "http://schemas.openxmlformats.org/package/2006/content-types"
)
_PACKAGE_RELATIONSHIPS_NS = (
    "http://schemas.openxmlformats.org/package/2006/relationships"
)
_OFFICE_RELATIONSHIPS_NS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
)
_WORDPROCESSING_NS = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
)
_OCF_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
_OPF_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_EPUB_NS = "http://www.idpf.org/2007/ops"


class ExportPackageValidationError(ValueError):
    """The generated reader package is structurally unsafe or incomplete."""


def _fail(package: str, detail: str) -> None:
    raise ExportPackageValidationError(f"{package}: {detail}")


def _validate_archive_name(name: str, package: str) -> None:
    if (
        not name
        or name.endswith("/")
        or name.startswith("/")
        or "\\" in name
        or "\x00" in name
    ):
        _fail(package, f"unsafe archive member: {name!r}")
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        _fail(package, f"unsafe archive member: {name!r}")
    if posixpath.normpath(name) != name:
        _fail(package, f"non-canonical archive member: {name!r}")


@contextmanager
def _open_archive(
    content: bytes,
    package: str,
) -> Iterator[tuple[zipfile.ZipFile, dict[str, zipfile.ZipInfo]]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (OSError, zipfile.BadZipFile) as exc:
        raise ExportPackageValidationError(
            f"{package}: invalid ZIP container"
        ) from exc

    with archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if not infos:
            _fail(package, "empty ZIP container")
        if len(names) != len(set(names)):
            _fail(package, "duplicate archive member")
        for info in infos:
            _validate_archive_name(info.filename, package)
            if info.flag_bits & 0x1:
                _fail(package, f"encrypted archive member: {info.filename}")
            if info.compress_type not in {
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            }:
                _fail(
                    package,
                    f"unsupported compression method: {info.filename}",
                )
        try:
            corrupt = archive.testzip()
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise ExportPackageValidationError(
                f"{package}: unreadable ZIP member"
            ) from exc
        if corrupt is not None:
            _fail(package, f"CRC mismatch: {corrupt}")
        yield archive, dict(zip(names, infos, strict=True))


def _parse_xml(data: bytes, package: str, path: str) -> ElementTree.Element:
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        _fail(package, f"DTD/entity declaration is not allowed: {path}")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ExportPackageValidationError(
            f"{package}: invalid XML part: {path}"
        ) from exc


def _parse_json_object(data: bytes, package: str, path: str) -> dict:
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExportPackageValidationError(
            f"{package}: invalid JSON part: {path}"
        ) from exc
    if not isinstance(value, dict):
        _fail(package, f"JSON part must be an object: {path}")
    return value


def _resolve_local_reference(
    source_path: str,
    reference: str,
    package: str,
) -> str:
    parsed = urlsplit(reference)
    if parsed.scheme or parsed.netloc or parsed.query:
        _fail(package, f"non-local package reference: {reference!r}")
    path = unquote(parsed.path)
    if not path:
        if parsed.fragment and source_path:
            return source_path
        _fail(package, f"empty package reference: {reference!r}")
    if path.startswith("/"):
        candidate = path.removeprefix("/")
    else:
        candidate = posixpath.join(posixpath.dirname(source_path), path)
    candidate = posixpath.normpath(candidate)
    _validate_archive_name(candidate, package)
    return candidate


def _relationship_source_path(path: str, package: str) -> str:
    if path == "_rels/.rels":
        return ""
    marker = "/_rels/"
    if marker not in path or not path.endswith(".rels"):
        _fail(package, f"invalid relationship part path: {path}")
    parent, filename = path.split(marker, 1)
    source_filename = filename.removesuffix(".rels")
    source_path = posixpath.join(parent, source_filename)
    _validate_archive_name(source_path, package)
    return source_path


def _parse_relationships(
    archive: zipfile.ZipFile,
    names: set[str],
    path: str,
    package: str,
) -> dict[str, tuple[str, str]]:
    root = _parse_xml(archive.read(path), package, path)
    if root.tag != f"{{{_PACKAGE_RELATIONSHIPS_NS}}}Relationships":
        _fail(package, f"invalid relationship root: {path}")
    source_path = _relationship_source_path(path, package)
    result: dict[str, tuple[str, str]] = {}
    for relationship in root.findall(
        f"{{{_PACKAGE_RELATIONSHIPS_NS}}}Relationship"
    ):
        relationship_id = relationship.get("Id", "").strip()
        relationship_type = relationship.get("Type", "").strip()
        target = relationship.get("Target", "").strip()
        if not relationship_id or not relationship_type or not target:
            _fail(package, f"incomplete relationship: {path}")
        if relationship_id in result:
            _fail(package, f"duplicate relationship ID: {path}")
        if relationship.get("TargetMode", "").casefold() == "external":
            _fail(package, f"external relationship is not allowed: {path}")
        resolved = _resolve_local_reference(source_path, target, package)
        if resolved not in names:
            _fail(package, f"missing relationship target: {resolved}")
        result[relationship_id] = (relationship_type, resolved)
    return result


def validate_docx_package(content: bytes) -> None:
    """Validate the final generated DOCX package without changing its bytes."""

    package = "DOCX"
    required = {
        "[Content_Types].xml",
        "_rels/.rels",
        "word/document.xml",
        "word/_rels/document.xml.rels",
        "word/styles.xml",
        "docProps/core.xml",
        "docProps/app.xml",
        "docProps/edition-manifest.json",
    }
    with _open_archive(content, package) as (archive, info_by_name):
        names = set(info_by_name)
        missing = sorted(required - names)
        if missing:
            _fail(package, f"missing required part: {missing[0]}")

        xml_roots = {
            path: _parse_xml(archive.read(path), package, path)
            for path in names
            if path.endswith(".xml") or path.endswith(".rels")
        }
        manifest = _parse_json_object(
            archive.read("docProps/edition-manifest.json"),
            package,
            "docProps/edition-manifest.json",
        )
        if not manifest.get("edition_id") or not isinstance(
            manifest.get("chapters"), list
        ):
            _fail(package, "incomplete Edition manifest")

        content_types = xml_roots["[Content_Types].xml"]
        if content_types.tag != f"{{{_CONTENT_TYPES_NS}}}Types":
            _fail(package, "invalid content-types root")
        defaults: dict[str, str] = {}
        overrides: dict[str, str] = {}
        for node in content_types:
            if node.tag == f"{{{_CONTENT_TYPES_NS}}}Default":
                extension = node.get("Extension", "").casefold().strip()
                media_type = node.get("ContentType", "").strip()
                if not extension or not media_type or extension in defaults:
                    _fail(package, "invalid or duplicate default content type")
                defaults[extension] = media_type
            elif node.tag == f"{{{_CONTENT_TYPES_NS}}}Override":
                part_name = node.get("PartName", "").strip()
                media_type = node.get("ContentType", "").strip()
                if not part_name.startswith("/") or not media_type:
                    _fail(package, "invalid content-type override")
                part = part_name.removeprefix("/")
                _validate_archive_name(part, package)
                if part in overrides:
                    _fail(package, f"duplicate content-type override: {part}")
                if part not in names:
                    _fail(package, f"missing content-type target: {part}")
                overrides[part] = media_type

        for path in names - {"[Content_Types].xml"}:
            extension = path.rsplit(".", 1)[-1].casefold()
            if path not in overrides and extension not in defaults:
                _fail(package, f"part has no content type: {path}")
        expected_main_type = (
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document.main+xml"
        )
        if overrides.get("word/document.xml") != expected_main_type:
            _fail(package, "main document content type is invalid")

        package_relationships = _parse_relationships(
            archive,
            names,
            "_rels/.rels",
            package,
        )
        office_documents = [
            target
            for relationship_type, target in package_relationships.values()
            if relationship_type.endswith("/officeDocument")
        ]
        if office_documents != ["word/document.xml"]:
            _fail(package, "main document relationship is invalid")

        document_relationships = _parse_relationships(
            archive,
            names,
            "word/_rels/document.xml.rels",
            package,
        )
        styles = [
            target
            for relationship_type, target in document_relationships.values()
            if relationship_type.endswith("/styles")
        ]
        if styles != ["word/styles.xml"]:
            _fail(package, "styles relationship is invalid")

        document = xml_roots["word/document.xml"]
        if document.tag != f"{{{_WORDPROCESSING_NS}}}document":
            _fail(package, "main document root is invalid")
        for element in document.iter():
            for attribute, relationship_id in element.attrib.items():
                if attribute.startswith(f"{{{_OFFICE_RELATIONSHIPS_NS}}}"):
                    if relationship_id not in document_relationships:
                        _fail(
                            package,
                            f"unresolved document relationship: {relationship_id}",
                        )


def _validate_xhtml_references(
    archive: zipfile.ZipFile,
    names: set[str],
    path: str,
    package: str,
) -> ElementTree.Element:
    root = _parse_xml(archive.read(path), package, path)
    if root.tag != f"{{{_XHTML_NS}}}html":
        _fail(package, f"invalid XHTML root: {path}")
    for element in root.iter():
        for attribute in ("href", "src"):
            reference = element.get(attribute)
            if reference is None:
                continue
            resolved = _resolve_local_reference(path, reference, package)
            if resolved not in names:
                _fail(package, f"missing XHTML resource: {resolved}")
    return root


def validate_epub_package(content: bytes) -> None:
    """Validate the final generated EPUB 3 OCF package without changing it."""

    package = "EPUB"
    required = {
        "mimetype",
        "META-INF/container.xml",
        "OEBPS/package.opf",
        "OEBPS/nav.xhtml",
        "OEBPS/edition-manifest.json",
    }
    with _open_archive(content, package) as (archive, info_by_name):
        names = set(info_by_name)
        missing = sorted(required - names)
        if missing:
            _fail(package, f"missing required part: {missing[0]}")

        first = archive.infolist()[0]
        mimetype = info_by_name["mimetype"]
        if first.filename != "mimetype":
            _fail(package, "mimetype is not the first ZIP member")
        if mimetype.compress_type != zipfile.ZIP_STORED:
            _fail(package, "mimetype must be stored without compression")
        if mimetype.extra:
            _fail(package, "mimetype ZIP entry contains an extra field")
        if archive.read("mimetype") != b"application/epub+zip":
            _fail(package, "mimetype content is invalid")

        container_path = "META-INF/container.xml"
        container = _parse_xml(
            archive.read(container_path), package, container_path
        )
        if (
            container.tag != f"{{{_OCF_NS}}}container"
            or container.get("version") != "1.0"
        ):
            _fail(package, "container root is invalid")
        rootfiles = container.findall(
            f"./{{{_OCF_NS}}}rootfiles/{{{_OCF_NS}}}rootfile"
        )
        if len(rootfiles) != 1:
            _fail(package, "exactly one rootfile is required")
        rootfile = rootfiles[0]
        if rootfile.get("media-type") != "application/oebps-package+xml":
            _fail(package, "rootfile media type is invalid")
        opf_path = _resolve_local_reference(
            "", rootfile.get("full-path", ""), package
        )
        if opf_path not in names:
            _fail(package, f"missing package document: {opf_path}")

        opf = _parse_xml(archive.read(opf_path), package, opf_path)
        if opf.tag != f"{{{_OPF_NS}}}package" or opf.get("version") != "3.0":
            _fail(package, "package document root is invalid")
        children = [child.tag for child in opf]
        expected_prefix = [
            f"{{{_OPF_NS}}}metadata",
            f"{{{_OPF_NS}}}manifest",
            f"{{{_OPF_NS}}}spine",
        ]
        if children[:3] != expected_prefix:
            _fail(package, "package document sections are missing or unordered")

        unique_identifier = opf.get("unique-identifier", "").strip()
        identifiers = opf.findall(
            f"./{{{_OPF_NS}}}metadata/{{{_DC_NS}}}identifier"
        )
        if not unique_identifier or not any(
            node.get("id") == unique_identifier and (node.text or "").strip()
            for node in identifiers
        ):
            _fail(package, "unique identifier is unresolved")

        item_nodes = opf.findall(
            f"./{{{_OPF_NS}}}manifest/{{{_OPF_NS}}}item"
        )
        if not item_nodes:
            _fail(package, "manifest has no resources")
        items: dict[str, tuple[str, str, set[str]]] = {}
        resolved_resources: set[str] = set()
        nav_items: list[str] = []
        for node in item_nodes:
            item_id = node.get("id", "").strip()
            href = node.get("href", "").strip()
            media_type = node.get("media-type", "").strip()
            properties = set(node.get("properties", "").split())
            if not item_id or not href or not media_type:
                _fail(package, "manifest item is incomplete")
            if item_id in items:
                _fail(package, f"duplicate manifest ID: {item_id}")
            resolved = _resolve_local_reference(opf_path, href, package)
            if resolved in resolved_resources:
                _fail(package, f"duplicate manifest resource: {resolved}")
            if resolved not in names:
                _fail(package, f"missing manifest resource: {resolved}")
            items[item_id] = (resolved, media_type, properties)
            resolved_resources.add(resolved)
            if "nav" in properties:
                nav_items.append(item_id)
        if len(nav_items) != 1:
            _fail(package, "exactly one navigation document is required")

        publication_resources = names - {
            "mimetype",
            container_path,
            opf_path,
        }
        if resolved_resources != publication_resources:
            undeclared = sorted(publication_resources - resolved_resources)
            if undeclared:
                _fail(package, f"undeclared publication resource: {undeclared[0]}")
            extra = sorted(resolved_resources - publication_resources)
            _fail(package, f"invalid manifest resource: {extra[0]}")

        itemrefs = opf.findall(
            f"./{{{_OPF_NS}}}spine/{{{_OPF_NS}}}itemref"
        )
        if not itemrefs:
            _fail(package, "spine has no content documents")
        spine_ids: set[str] = set()
        for node in itemrefs:
            item_id = node.get("idref", "").strip()
            if not item_id or item_id in spine_ids or item_id not in items:
                _fail(package, f"invalid spine reference: {item_id!r}")
            if items[item_id][1] != "application/xhtml+xml":
                _fail(package, f"spine item is not XHTML: {item_id}")
            spine_ids.add(item_id)

        xhtml_roots = {
            path: _validate_xhtml_references(
                archive, names, path, package
            )
            for path, media_type, _properties in items.values()
            if media_type == "application/xhtml+xml"
        }
        nav_path = items[nav_items[0]][0]
        nav_root = xhtml_roots.get(nav_path)
        if nav_root is None:
            _fail(package, "navigation document is not XHTML")
        toc_nodes = [
            node
            for node in nav_root.iter(f"{{{_XHTML_NS}}}nav")
            if "toc" in node.get(f"{{{_EPUB_NS}}}type", "").split()
        ]
        if len(toc_nodes) != 1:
            _fail(package, "navigation document must contain one TOC")
        toc = toc_nodes[0]
        ordered_list = toc.find(f"{{{_XHTML_NS}}}ol")
        if ordered_list is None or not ordered_list.findall(
            f"{{{_XHTML_NS}}}li"
        ):
            _fail(package, "navigation TOC is empty")

        manifest = _parse_json_object(
            archive.read("OEBPS/edition-manifest.json"),
            package,
            "OEBPS/edition-manifest.json",
        )
        if not manifest.get("edition_id") or not isinstance(
            manifest.get("chapters"), list
        ):
            _fail(package, "incomplete Edition manifest")
