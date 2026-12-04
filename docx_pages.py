"""Paginate a cleaned DOCX in an office engine and map PDF pages to source bookmarks."""

from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from PIL import Image

from preview_runtime import external_environment
from word_stamp import (A, MAIN, NS, PIC, R, RELS, TYPES, W, WP, XML_SPACE,
                        _DOCX_TYPE, _PARAGRAPHS, _TEXT, _parse_xml)


MAX_PAGES = 60
MAX_RENDER_BYTES = 24 * 1024 * 1024
MAX_BOOKMARKS = 8000
MAX_PDF_BYTES = 96 * 1024 * 1024
_MARK = re.compile(r"CXp(\d+)o(\d+)")
_PART = re.compile(r"word/(document|styles|numbering|settings|fontTable|footnotes|endnotes|"
                   r"header\d+|footer\d+|theme/theme\d+)\.xml")
_RASTER = re.compile(r"word/media/[\w.-]+\.(png|jpe?g|gif|bmp|tiff?)", re.I)
_SAFE_REL = {"officeDocument", "image", "styles", "numbering", "settings", "fontTable",
             "footnotes", "endnotes", "header", "footer", "theme"}
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_SAFE_NS = {W, A, WP, PIC, _MATH}
_DROP = {"fldChar", "instrText", "delInstrText", "dataBinding", "bookmarkStart", "bookmarkEnd",
         "subDoc", "attachedTemplate", "control", "altChunk", "movie", "object", "pict", "contentPart"}
_SAFE_SETTINGS = {"compat", "defaultTabStop", "evenAndOddHeaders", "mirrorMargins",
                  "gutterAtTop", "decimalSymbol", "listSeparator", "themeFontLang",
                  "doNotHyphenateCaps", "autoHyphenation", "hyphenationZone", "characterSpacingControl"}
_PAGE_FIELD = re.compile(r"\s*(?:PAGE|NUMPAGES|SECTIONPAGES)(?:\s+\\\*\s+(?:Arabic|Roman|MERGEFORMAT))*\s*", re.I)


def _xml(node):
    return ET.tostring(node, encoding="UTF-8", xml_declaration=True, standalone=True)


def _unwrap(node, children):
    parent = node.getparent()
    index = parent.index(node)
    for child in list(children):
        parent.insert(index, child)
        index += 1
    parent.remove(node)


def _page_fields(root):
    """Retain plain page counters, including field codes split into several runs."""
    keep = set()
    fields = []
    for node in root.iter(f"{{{W}}}fldChar", f"{{{W}}}instrText", f"{{{W}}}fldSimple"):
        if node.tag == f"{{{W}}}fldSimple":
            if _PAGE_FIELD.fullmatch(node.get(f"{{{W}}}instr", "")):
                keep.add(node)
        elif node.get(f"{{{W}}}fldCharType") == "begin":
            fields.append([node])
        elif fields:
            fields[-1].append(node)
            if node.get(f"{{{W}}}fldCharType") == "end":
                group = fields.pop()
                code = "".join(n.text or "" for n in group if n.tag == f"{{{W}}}instrText")
                if _PAGE_FIELD.fullmatch(code):
                    keep.update(group)
    return keep


def _clean_tree(root, settings=False):
    if settings:
        for child in list(root):
            if not isinstance(child.tag, str) or ET.QName(child).localname not in _SAFE_SETTINGS:
                root.remove(child)
    counters = _page_fields(root)
    unsupported = "文档包含当前预览无法准确排版的外部内容、图表或嵌入对象，请在 Word 中将其转换为内嵌图片后重试。"
    pending = list(root)
    while pending:
        node = pending.pop()
        parent = node.getparent()
        if not isinstance(node.tag, str):
            parent.remove(node)
            continue
        q = ET.QName(node)
        if q.namespace == _MC and q.localname == "AlternateContent":
            fallback = node.find(f"{{{_MC}}}Fallback")
            choice = node.find(f"{{{_MC}}}Choice")
            branch = choice if choice is not None and choice.find(f".//{{{PIC}}}pic") is not None else fallback
            if branch is None:
                raise ValueError(unsupported)
            pending.extend(branch)
            _unwrap(node, branch)
            continue
        if ((q.namespace == W and q.localname in {"subDoc", "control", "altChunk", "object", "pict", "contentPart"})
                or (q.namespace == A and q.localname == "graphicData" and node.get("uri") != PIC)
                or (q.namespace == A and q.localname == "blip" and not node.get(f"{{{R}}}embed"))):
            raise ValueError(unsupported)
        if q.namespace not in _SAFE_NS or (q.localname in _DROP and node not in counters):
            if node.find(f".//{{{W}}}p") is not None or node.find(f".//{{{W}}}t") is not None:
                raise ValueError(unsupported)
            parent.remove(node)
            continue
        pending.extend(node)
        if q.namespace == W and q.localname == "fldSimple" and node not in counters:
            _unwrap(node, node)  # retain cached visible result, discard executable instructions
            continue
        for key in list(node.attrib):
            attr = ET.QName(key)
            if attr.localname.lower() in {"src", "href", "url", "base", "link"}:
                del node.attrib[key]
    # Never pass document-supplied relative bases or compatibility extensions to the reader.
    for key in list(root.attrib):
        del root.attrib[key]


def _bookmark(paragraph, before, number, position, counter):
    counter[0] += 1
    if counter[0] > MAX_BOOKMARKS:
        raise ValueError("文档过长，分页预览无法完成，请拆分后上传。")
    start = ET.Element(f"{{{W}}}bookmarkStart")
    start.set(f"{{{W}}}id", str(counter[0]))
    start.set(f"{{{W}}}name", f"CXp{number}o{position}")
    end = ET.Element(f"{{{W}}}bookmarkEnd")
    end.set(f"{{{W}}}id", str(counter[0]))
    if before is None:
        paragraph.extend([start, end])
    else:
        before.addprevious(start)
        before.addnext(end)


def _source_positions(document):
    positions = {}
    for index, para in enumerate(_PARAGRAPHS(document)):
        offset = 0
        offsets = {}
        for node in _TEXT(para):
            offsets[node] = offset
            offset += len(node.text or "") if node.tag == f"{{{W}}}t" else 1
        positions[para] = (index, offsets)
    return positions


def _mark_paragraphs(document, positions):
    counter = [0]
    for para in _PARAGRAPHS(document):
        index, offsets = positions[para]
        # These are source offsets into _TEXT, also used to insert the final drawing.
        # Only split long text runs; bookmarks and cloned rPr add no visible characters.
        parts = _TEXT(para)
        last = -96
        after_break = True
        for item in parts:
            offset = offsets[item]
            if item.tag != f"{{{W}}}t":
                after_break = after_break or item.get(f"{{{W}}}type") in ("column", "page")
                continue
            value = item.text or ""
            run = item.getparent()
            if value and (after_break or offset - last >= 96 or len(value) > 96):
                prefix = deepcopy(run)
                for child in list(prefix):
                    if child.tag != f"{{{W}}}rPr":
                        prefix.remove(child)
                # Move leading inline contents (e.g. a page break) before this
                # marker, so a paragraph spanning several pages has distinct offsets.
                leading = deepcopy(prefix)
                for child in list(run):
                    if child is item:
                        break
                    if child.tag != f"{{{W}}}rPr":
                        leading.append(child)
                if len(leading) > len(prefix):
                    run.addprevious(leading)
                for start in range(0, len(value), 96):
                    fragment = deepcopy(prefix)
                    text = deepcopy(item)
                    chunk = value[start:start + 96]
                    mark_offset = offset + start
                    # Writer defers a hard break until the next visible glyph.
                    # An interior bookmark maps to the actual page in both engines.
                    if mark_offset and chunk:
                        head = deepcopy(prefix)
                        first = deepcopy(item)
                        first.text = chunk[0]
                        first.set(XML_SPACE, "preserve")
                        head.append(first)
                        run.addprevious(head)
                        chunk = chunk[1:]
                        mark_offset += 1
                    text.text = chunk
                    if chunk != chunk.strip():
                        text.set(XML_SPACE, "preserve")
                    fragment.append(text)
                    run.addprevious(fragment)
                    _bookmark(para, fragment, index, mark_offset, counter)
                    last = offset + start
                run.remove(item)
                if all(c.tag == f"{{{W}}}rPr" for c in run):
                    run.getparent().remove(run)
                after_break = False
        if not offsets:
            # Match an empty paragraph's start, including an image-only paragraph.
            first = next((node for node in para if node.tag != f"{{{W}}}pPr"), None)
            _bookmark(para, first, index, 0, counter)


def _raster(data, budget):
    with Image.open(BytesIO(data), formats=["JPEG", "PNG", "BMP", "GIF", "TIFF"]) as im:
        pixels = im.width * im.height
        budget[0] += pixels
        if pixels > 24_000_000 or budget[0] > 60_000_000:
            raise ValueError("文档内图片的像素过多，请缩小图片后预览。")
        out = BytesIO()
        # Do not forward metadata, attachments, secondary frames or arbitrary
        # vector formats to an office renderer with local filesystem access.
        if im.format == "JPEG":
            im.convert("RGB").save(out, format="JPEG", quality=93)
            return out.getvalue(), "image/jpeg"
        im.convert("RGBA").save(out, format="PNG")
        return out.getvalue(), "image/png"


def _clean_copy(data, path, *, max_input_bytes=32 << 20):
    if not 0 < len(data) <= max_input_bytes:
        raise ValueError(f"Word 文档为空或超过 {max_input_bytes >> 20} MB。")
    with ZipFile(BytesIO(data)) as src, ZipFile(path, "w", ZIP_DEFLATED) as out:
        entries = src.infolist()
        names = set(src.namelist())
        if (len(entries) > 4096 or len(names) != len(entries) or any(i.flag_bits & 1 for i in entries)
                or sum(i.file_size for i in entries) > 128 << 20):
            raise ValueError("Word 文档过大或已加密，无法预览。")
        types = _parse_xml(src.read("[Content_Types].xml"))
        overrides = {el.get("PartName"): el.get("ContentType") for el in types}
        if overrides.get("/" + MAIN) != _DOCX_TYPE:
            raise ValueError("请上传标准的 .docx 文档。")
        clean_types = ET.Element(f"{{{TYPES}}}Types", nsmap={None: TYPES})
        ET.SubElement(clean_types, f"{{{TYPES}}}Default", Extension="rels",
                      ContentType="application/vnd.openxmlformats-package.relationships+xml")
        budget = [0]
        allowed = set()
        images = {}
        for name in names:
            part = _PART.fullmatch(name)
            if part:
                root = _parse_xml(src.read(name))
                # Build Content Types from trusted part names, never user-controlled MIME.
                kind = re.sub(r"\d+$", "", part[1])
                mime = (_DOCX_TYPE if name == MAIN else
                        "application/vnd.openxmlformats-officedocument.theme+xml" if kind.startswith("theme/") else
                        "application/vnd.openxmlformats-officedocument.wordprocessingml." + kind + "+xml")
                positions = _source_positions(root) if name == MAIN else None
                _clean_tree(root, name == "word/settings.xml")
                images[name] = {node.get(f"{{{R}}}embed") for node in root.iter(f"{{{A}}}blip")}
                if name == MAIN:
                    if root.find("w:body", NS) is None:
                        raise ValueError("Word 正文结构无法识别。")
                    _mark_paragraphs(root, positions)
                content = _xml(root)
            elif _RASTER.fullmatch(name):
                content, mime = _raster(src.read(name), budget)
            else:
                continue
            ET.SubElement(clean_types, f"{{{TYPES}}}Override", PartName="/" + name, ContentType=mime)
            out.writestr(name, content)
            allowed.add(name)
        if MAIN not in allowed:
            raise ValueError("未找到 Word 正文。")
        out.writestr("[Content_Types].xml", _xml(clean_types))
        # Reconstruct relationships from an allowlist, keeping local, canonical
        # package parts only. No uploaded target or TargetMode is passed through.
        for part in allowed | {""}:
            directory, filename = posixpath.split(part)
            relpath = posixpath.join(directory, "_rels", filename + ".rels")
            rels = ET.Element(f"{{{RELS}}}Relationships", nsmap={None: RELS})
            if not part:
                ET.SubElement(rels, f"{{{RELS}}}Relationship", Id="rId1", Type=R + "/officeDocument", Target=MAIN)
            elif relpath in names and _PART.fullmatch(part):
                for rel in _parse_xml(src.read(relpath)):
                    target = rel.get("Target", "")
                    typ = rel.get("Type", "").removeprefix(R + "/")
                    if rel.get("TargetMode", "Internal") != "Internal" or typ not in _SAFE_REL:
                        continue
                    dest = posixpath.normpath(posixpath.join(directory, target)).lstrip("/")
                    if dest not in allowed or not re.fullmatch(r"[A-Za-z_][\w.-]*", rel.get("Id", "")):
                        continue
                    if typ == "image" and _RASTER.fullmatch(dest):
                        images[part].discard(rel.get("Id"))
                    ET.SubElement(rels, f"{{{RELS}}}Relationship", Id=rel.get("Id"), Type=R + "/" + typ,
                                  Target=posixpath.relpath(dest, directory))
            if images.get(part):
                raise ValueError("文档含外链或不支持的图片格式，请在 Word 中将其转换为内嵌 PNG 或 JPEG 图片。")
            if len(rels):
                out.writestr(relpath, _xml(rels))


_WINDOWS_EXPORT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$app = $null
$doc = $null
$owned = $false
try {
  try { $app = New-Object -ComObject KWPS.Application }
  catch { $app = New-Object -ComObject Word.Application }
  $owned = !$app.UserControl -and !$app.Visible -and $app.Documents.Count -eq 0
  if (!$owned) { throw 'A private Office automation session is required' }
  $app.DisplayAlerts = 0
  try { $app.AutomationSecurity = 3 } catch {}
  $doc = $app.Documents.Open((Join-Path $env:CUTOUT_WORD_JOB 'preview.docx'), $false, $true, $false)
  $doc.Repaginate()
  $pageCount = $doc.ComputeStatistics(2)
  if ($pageCount -gt 60) { throw 'TOO_MANY_PAGES' }
  $doc.ExportAsFixedFormat((Join-Path $env:CUTOUT_WORD_JOB 'preview.pdf'), 17)
  $pages = @{}
  $starts = @{}
  foreach ($b in $doc.Bookmarks) {
    if ($b.Name -notmatch '^CXp\d+o\d+$') { continue }
    $r = $b.Range.Duplicate
    $r.Collapse(1)
    $n = [string]$r.Information(3)
    if (!$pages.ContainsKey($n) -or (!$starts.ContainsKey($n) -and $b.Name.EndsWith('o0'))) { $pages[$n] = $b.Name }
    if ($b.Name.EndsWith('o0')) { $starts[$n] = $true }
    if ($starts.Count -eq $pageCount) { break }
  }
  [IO.File]::WriteAllText((Join-Path $env:CUTOUT_WORD_JOB 'anchors.json'),
      (ConvertTo-Json -Compress -InputObject $pages))
} finally {
  if ($null -ne $doc) { $doc.Close(0) }
  if ($owned -and $app.Documents.Count -eq 0) { $app.Quit() }
}
"""


def _convert(folder):
    soffice = os.environ.get("LIBREOFFICE_EXECUTABLE") or shutil.which("soffice")
    if soffice:
        filter_name = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
        args = [soffice, "-env:UserInstallation=" + (folder / "office-profile").as_uri(),
                "--headless", "--norestore", "--convert-to", filter_name,
                "--outdir", str(folder), str(folder / "preview.docx")]
    elif os.name == "nt":
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOWS_EXPORT]
    else:
        raise RuntimeError("分页预览需要安装 LibreOffice Writer。")
    try:
        run = subprocess.run(args, cwd=folder, env=external_environment(CUTOUT_WORD_JOB=str(folder)),
                             capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("文档分页超时，请缩小文档后重试。") from exc
    if b"TOO_MANY_PAGES" in run.stderr:
        raise ValueError(f"分页预览最多支持 {MAX_PAGES} 页，请拆分后上传。")
    if run.returncode or not (folder / "preview.pdf").is_file():
        raise RuntimeError("无法完成 Word 分页，请确认 WPS、Word 或 LibreOffice Writer 可用。")


@contextmanager
def paginated_pdf(document, *, generated=False):
    """Open the office-rendered PDF used for both the page picker and downloads."""
    import pymupdf

    with tempfile.TemporaryDirectory(prefix="cutout-pages-") as work:
        folder = Path(work)
        try:
            # An internally stamped copy includes the seal on top of the 32 MiB
            # already allowed for the upload. ZIP, XML and raster budgets still apply.
            _clean_copy(document, folder / "preview.docx", max_input_bytes=(40 if generated else 32) << 20)
        except (BadZipFile, EOFError, KeyError, ET.XMLSyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("无法读取 Word 文档，请检查文档及内嵌图片。") from exc
        _convert(folder)
        pdf_path = folder / "preview.pdf"
        if pdf_path.stat().st_size > MAX_PDF_BYTES:
            raise ValueError("文档预览过大，请压缩图片或拆分文档。")
        # Detach the PDF from its Windows file handle before MuPDF creates
        # any page, image or graft-map references that can outlive Document.close().
        pdf_bytes = pdf_path.read_bytes()
        windows = folder / "anchors.json"
        windows_anchors = json.loads(windows.read_text("utf-8-sig")) if windows.is_file() else None

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
        if not 1 <= len(pdf) <= MAX_PAGES:
            raise ValueError(f"分页预览最多支持 {MAX_PAGES} 页，请拆分后上传。")
        if windows_anchors is not None:
            anchors = {int(page) - 1: name for page, name in windows_anchors.items()}
        else:
            anchors = {}
            for name, destination in pdf.resolve_names().items():
                if _MARK.fullmatch(name):
                    page = destination.get("page")
                    if page not in anchors or (name.endswith("o0") and not anchors[page].endswith("o0")):
                        anchors[page] = name
        for page in pdf:
            rect = page.rect
            if rect.is_empty or not 1 <= min(rect.width, rect.height) <= max(rect.width, rect.height) <= 4800:
                raise ValueError("页面尺寸超出预览范围。")
        yield pdf, anchors


def render_docx_pages(document):
    """Return page images and the corresponding offsets in the source Word text."""
    import pymupdf

    with paginated_pdf(document) as (pdf, anchors):
        result = []
        total = 0
        for index, page in enumerate(pdf):
            rect = page.rect
            scale = min(1.8, 1350 / max(rect.width, rect.height))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            png = pix.tobytes("png")
            total += len(png)
            if total > MAX_RENDER_BYTES:
                raise ValueError("分页预览图片总量超过 24 MB，请拆分文档。")
            mark = _MARK.fullmatch(anchors.get(index, ""))
            result.append({"widthMm": rect.width * 25.4 / 72, "heightMm": rect.height * 25.4 / 72,
                           "paragraph": int(mark[1]) if mark else None, "offset": int(mark[2]) if mark else 0,
                           "png": png})
        return result
