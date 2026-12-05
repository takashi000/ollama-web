"""Classify stored attachments independently of the uploader's declared MIME."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from struct import error as StructError

from PIL import Image

from .config import settings

TEXT_EXTENSIONS = frozenset(
    """
    txt text log md markdown rst adoc org rtf csv tsv json jsonl ndjson jsonc yaml yml toml
    ini cfg conf properties xml xsd xsl
""".split()
)
TEXT_NAMES = {"requirements.txt", ".gitignore", ".gitattributes", ".editorconfig"}
SOURCE_EXTENSIONS = frozenset(
    """
    py pyw pyi pyx pxd pxi js jsx mjs cjs ts tsx mts cts d.ts d.mts d.cts
    html htm xhtml css scss sass less vue svelte astro jinja jinja2 j2 twig erb hbs
    c h cc cpp cxx c++ hh hpp hxx h++ inl ipp tpp ixx cppm m mm cu cuh
    java kt kts scala sc groovy gradle cs csx fs fsi fsx vb
    go rs swift dart zig rb rake gemspec php phtml pl pm lua
    sh bash zsh fish ps1 psm1 psd1 bat cmd sql graphql gql proto
    r jl f for f90 f95 f03 f08 hs lhs ml mli ex exs erl hrl clj cljs cljc lisp el scm rkt
    asm s v vh sv svh vhd vhdl cmake mk ninja tf tfvars hcl bzl bazel
""".split()
)
SOURCE_NAMES = {
    "makefile",
    "gnumakefile",
    "cmakelists.txt",
    "dockerfile",
    "containerfile",
    "jenkinsfile",
    "gemfile",
    "rakefile",
    "justfile",
    "build",
    "workspace",
    "module.bazel",
}
IMAGE_FORMATS = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "WEBP": "image/webp",
    "TIFF": "image/tiff",
}
_BINARY_EXTENSIONS = {
    "zip",
    "gz",
    "7z",
    "exe",
    "dll",
    "wasm",
    "docx",
    "xlsx",
    "pptx",
    "mp4",
    "webm",
    "svg",
}
_BINARY_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"\x00asm")
_IMAGE_SIGNATURES = (b"\x89PNG", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM", b"II*\0", b"MM\0*")
_MP4_TRACK = re.compile(rb"hdlr.{8}(soun|vide)", re.DOTALL)
_CONTROL_CHARACTERS = re.compile(r"[\x01-\x08\x0e-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class FileFormat:
    kind: str
    mime: str

    @property
    def category(self) -> str:
        if self.kind in {"text", "source", "pdf"}:
            return "document"
        if self.kind in {"image", "audio"}:
            return "multimedia"
        return "binary"


def decode_text(data: bytes, *, legacy_encoding: bool = True) -> str | None:
    encodings = ("utf-8-sig", "cp932") if legacy_encoding else ("utf-8-sig",)
    for encoding in encodings:
        try:
            decoded = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in decoded:
            continue
        if not _CONTROL_CHARACTERS.search(decoded):
            return decoded
        if legacy_encoding and len(_CONTROL_CHARACTERS.findall(decoded)) * 50 <= len(decoded):
            return decoded
    return None


def _media_format(data: bytes) -> FileFormat | None:
    if data.startswith(_IMAGE_SIGNATURES) or data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        try:
            with Image.open(io.BytesIO(data)) as image:
                mime = IMAGE_FORMATS.get(image.format or "")
                if mime and image.width * image.height <= settings.max_image_pixels:
                    image.verify()
                    return FileFormat("image", mime)
        except OSError, ValueError, SyntaxError, StructError, Image.DecompressionBombError:
            pass
        # Some short image signatures overlap ordinary text (for example "BM").
        if not data.startswith(b"BM") or b"\x00" in data[:32]:
            return FileFormat("binary", "application/octet-stream")
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return FileFormat("audio", "audio/wav")
    if data.startswith(b"OggS") and len(data) >= 27:
        packet_start = 27 + data[26]
        if data[packet_start : packet_start + 8].startswith(
            (b"OpusHead", b"\x01vorbis", b"\x7fFLAC", b"Speex   ")
        ):
            return FileFormat("audio", "audio/ogg")
    if len(data) >= 8 and data.startswith(b"fLaC") and data[4] & 0x7F == 0:
        return FileFormat("audio", "audio/flac")
    mpeg_offset = 0
    if len(data) >= 10 and data.startswith(b"ID3") and data[3] in (2, 3, 4):
        tag_size = int.from_bytes(data[6:10], "big")
        if tag_size & 0x80808080 == 0:
            for byte in data[6:10]:
                mpeg_offset = (mpeg_offset << 7) | byte
            mpeg_offset += 10 + (10 if data[3] == 4 and data[5] & 0x10 else 0)
    frame = data[mpeg_offset : mpeg_offset + 4]
    if (
        len(frame) == 4
        and frame[0] == 0xFF
        and frame[1] & 0xE6 == 0xE2
        and frame[2] & 0xF0 not in (0, 0xF0)
        and frame[2] & 0x0C != 0x0C
    ):
        return FileFormat("audio", "audio/mpeg")
    if data[4:8] == b"ftyp":
        tracks = set(_MP4_TRACK.findall(data))
        if tracks == {b"soun"}:
            return FileFormat("audio", "audio/mp4")
        return FileFormat("binary", "application/octet-stream")
    return None


def _is_transport_stream(data: bytes) -> bool:
    # MPEG-TS has a sync byte at the start of each packet. M2TS adds a prefix.
    for offset, stride in ((0, 188), (4, 192), (0, 204)):
        if len(data) >= offset + 2 * stride + 4 and all(
            data[start] == 0x47 and data[start + 3] & 0x30
            for start in range(offset, offset + 3 * stride, stride)
        ):
            return True
    return False


def classify_file(name: str, data: bytes) -> FileFormat:
    basename = PurePosixPath(name.replace("\\", "/")).name.lower()
    extension = next(
        (suffix for suffix in ("d.ts", "d.mts", "d.cts") if basename.endswith("." + suffix)),
        PurePosixPath(basename).suffix.lstrip("."),
    )
    if data.startswith(b"%PDF-") or (extension == "pdf" and data.startswith(b"%PDF")):
        return FileFormat("pdf", "application/pdf")
    if media := _media_format(data):
        return media
    if (
        extension in _BINARY_EXTENSIONS
        or data.startswith(_BINARY_SIGNATURES)
        or _is_transport_stream(data)
    ):
        return FileFormat("binary", "application/octet-stream")
    source = extension in SOURCE_EXTENSIONS or basename in SOURCE_NAMES
    known_text = source or extension in TEXT_EXTENSIONS or basename in TEXT_NAMES
    if decode_text(data, legacy_encoding=known_text) is None:
        return FileFormat("binary", "application/octet-stream")
    mime = {
        "csv": "text/csv",
        "tsv": "text/tab-separated-values",
        "json": "application/json",
        "html": "text/html",
        "htm": "text/html",
        "xml": "application/xml",
        "css": "text/css",
        "md": "text/markdown",
        "markdown": "text/markdown",
    }.get(extension, "text/plain")
    return FileFormat("source" if source else "text", mime)
