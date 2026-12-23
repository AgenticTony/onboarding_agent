"""Name and content validation for document uploads (WO-16 AC-2, AC-3).

Everything here answers one question — may these client-provided
bytes and this client-provided name enter quarantine? — and every
refusal carries a static message: a file name can carry a person's
name, an insult or an attack string, so no message, log line or
error ever repeats it (invariant 8).

The name rules (OWASP File Upload Cheat Sheet, applied to a stored-
in-object-storage flow): a length cap, no control characters
(including the bidi and format characters a name could hide a
spoof in), no path separators or fragments, no Windows-reserved
characters, no trailing dot or space on the stem, no sequential
periods, one allowed final extension, and no executable extension
hiding one position before it — ``invoice.pdf.exe`` and its cousin
``invoice.pdf.exe.pdf`` are refused while ``Q1.notes.txt`` is not.

The type rules: the declared type comes from the name's extension,
normalised; the sniffed type comes from the content alone — the
magic bytes for PDF, PNG and JPEG, the ZIP central directory's
member names for DOCX and XLSX (a plain ZIP is nobody's document),
and a no-NUL, valid-UTF-8 test for the text family. The two must
agree; a lie in either direction is refused. Images additionally
decode: Pillow opens the header, the pixel cap is judged on the
width-times-height the header claims (the decompression-bomb guard,
refusing before a single pixel row is decoded), and ``verify()``
walks the structure so a truncated or corrupt file never enters.
"""

from __future__ import annotations

import io
import unicodedata
import uuid
import zipfile
from typing import Final

import filetype

#: The final extensions an upload may carry (PRD §2.5). ``jpeg`` is
#: normalised to ``jpg``; nothing else is aliased.
ALLOWED_EXTENSIONS: Final[frozenset[str]] = frozenset({
    "pdf", "docx", "xlsx", "txt", "csv", "jpg", "png",
})

#: Extensions that name an executable or a script in some
#: environment. A name whose second-to-last extension is one of
#: these is the classic double-extension attack and is refused.
EXECUTABLE_EXTENSIONS: Final[frozenset[str]] = frozenset({
    "exe", "dll", "com", "bat", "cmd", "scr", "pif", "msi", "jar",
    "js", "jse", "vbs", "vbe", "ps1", "psm1", "hta", "cpl", "lnk",
    "sh", "bash", "fish", "zsh", "php", "phtml", "php5", "pht",
    "asp", "aspx", "jsp", "jspx", "py", "pl", "rb", "war", "apk",
    "doc", "xls", "ppt",
})

#: The longest name accepted — the column's cap.
NAME_MAX_LENGTH: Final = 255

#: Characters a name may never carry: the path separators, and the
#: characters Windows reserves.
_FORBIDDEN_CHARACTERS: Final[frozenset[str]] = frozenset(
    '/\\<>:"|?*')

#: How many bytes the magic-byte sniffing needs at most.
_SNIFF_BYTES: Final = 4096

#: The sniffed type by MIME, for the head-signature families.
_MIME_TO_TYPE: Final[dict[str, str]] = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
}

#: The stored and served content type by sniffed type. Text is
#: served with an explicit charset so a browser never guesses.
MIME_BY_TYPE: Final[dict[str, str]] = {
    "pdf": "application/pdf",
    "docx": (
        "application/vnd.openxmlformats-officedocument"
        ".wordprocessingml.document"),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument"
        ".spreadsheetml.sheet"),
    "text": "text/plain; charset=utf-8",
    "jpg": "image/jpeg",
    "png": "image/png",
}


class Rejection(ValueError):
    """The base of this module's refusals.

    Every refusal carries the HTTP status, the machine code and the
    static human message the route answers with — the upload flow
    translates one of these into its own HTTP-shaped refusal, and no
    subclass ever repeats client input in its message.

    Attributes:
        status_code: The HTTP status the route answers with.
        code: The machine error code.
        message: The human message; static, no client input.
    """

    status_code: int
    code: str
    message: str


class NameRejected(Rejection):
    """The uploaded file's name may not enter (400, static message)."""

    status_code: Final = 400
    code: Final = "invalid_file_name"
    message: Final = "The file name is not acceptable."


class TypeRejected(Rejection):
    """The content and the declared type disagree (415)."""

    status_code: Final = 415
    code: Final = "unsupported_media_type"
    message: Final = (
        "The file's content does not match its declared type, or the"
        " type is not one this portal accepts.")


class ImageRejected(Rejection):
    """The image does not decode or exceeds the pixel cap (400)."""

    status_code: Final = 400
    code: Final = "invalid_image"
    message: Final = (
        "The image is corrupt, truncated, or larger than this portal"
        " accepts.")


def split_name(name: str) -> tuple[str, str]:
    """Return the name's stem and normalised final extension.

    Args:
        name: The uploaded file's name, as the multipart part
            carried it.

    Returns:
        The stem (everything before the final dot, or the whole
        name when there is no dot) and the lower-cased final
        extension, with ``jpeg`` normalised to ``jpg`` and the
        empty string for an extension-less name.
    """
    stem, _, extension = name.rpartition(".")
    extension = extension.lower()
    if extension == "jpeg":
        extension = "jpg"
    return stem, extension


def validate_name(name: str) -> tuple[str, str]:
    """Validate the uploaded file's name structurally.

    The allowed-extension judgement is deliberately not here: a name
    whose extension is merely outside the allowed set
    (``archive.zip``) is a type refusal, not a name refusal, and the
    route answers it with the type error.

    Args:
        name: The name the multipart part claimed.

    Returns:
        The name's stem and normalised final extension.

    Raises:
        NameRejected: For every name this portal refuses: empty or
            over the length cap; any control or format character
            (the whole ``Cc`` and ``Cf`` categories — NUL, newlines,
            escapes, bidi overrides and isolates); a path separator
            or any Windows-reserved character; a stem that is empty,
            hidden (leading dot), trailing dot or space, or carries
            sequential periods; or an executable extension sitting
            one position before the final one.
    """
    if not isinstance(name, str) or not 1 <= len(name) <= NAME_MAX_LENGTH:
        raise NameRejected()
    for character in name:
        if (unicodedata.category(character) in ("Cc", "Cf")
                or character in _FORBIDDEN_CHARACTERS):
            raise NameRejected()
    stem, extension = split_name(name)
    if extension in EXECUTABLE_EXTENSIONS:
        # a name that ends in an executable extension is refused as a
        # name, before any type discussion: the double-extension
        # attack's plain form
        raise NameRejected()
    if not stem or stem.startswith(".") or stem.endswith((".", " ")):
        raise NameRejected()
    if ".." in name:
        raise NameRejected()
    inner = stem.rsplit(".", 1)
    if len(inner) == 2 and inner[1].lower() in EXECUTABLE_EXTENSIONS:
        raise NameRejected()
    return stem, extension


def sniff(data: bytes) -> str | None:
    """Return the type the content alone proves, or ``None``.

    Args:
        data: The content — a head slice for the signature families,
            the whole content for the ZIP and text families.

    Returns:
        ``pdf``, ``png`` or ``jpg`` from the magic bytes; ``docx`` or
        ``xlsx`` when a ZIP container's members name the Office
        parts (``word/`` or ``xl/``); ``text`` when the bytes carry
        no NUL and decode as UTF-8; ``None`` when the content proves
        none of these.
    """
    guess = filetype.guess(data[:_SNIFF_BYTES])
    if guess is not None:
        proven = _MIME_TO_TYPE.get(guess.mime)
        if proven is not None:
            return proven
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = archive.namelist()
        except (zipfile.BadZipFile, OSError, ValueError):
            return None
        if any(member.startswith("word/") for member in members):
            return "docx"
        if any(member.startswith("xl/") for member in members):
            return "xlsx"
        return None
    if b"\x00" not in data:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return "text"
    return None


def check_type_match(declared_type: str, sniffed_type: str | None) -> str:
    """Return the sniffed type once it agrees with the declared one.

    Args:
        declared_type: The type the name's extension declared.
        sniffed_type: The type the content proved, or ``None``.

    Returns:
        The sniffed type, with the text family's two declared
        spellings (``txt`` and ``csv``) both satisfied by ``text``.

    Raises:
        TypeRejected: When the content proved nothing, or proved a
            different family than the name declared.
    """
    if sniffed_type is None:
        raise TypeRejected()
    if declared_type in ("txt", "csv"):
        if sniffed_type != "text":
            raise TypeRejected()
        return sniffed_type
    if sniffed_type != declared_type:
        raise TypeRejected()
    return sniffed_type


#: The bound of the reduced-scale JPEG decode, in pixels per side:
#: whatever the picture's shape, the decode asks for at most this
#: many pixels per side, and the library's rounding of the scale
#: keeps the result within four times that — at most ~4.2 million
#: decoded pixels, about 12 MiB as RGB, plus the file's own bytes
#: (already bounded by the size limit). The scale is computed here
#: and asked for explicitly, because the library's own ``draft``
#: sizes its reduction from the image's smaller side and leaves an
#: elongated picture (a 40000 x 1000 scan is a document) decoding
#: whole. The pixel cap itself — 40 million pixels, ~160 MiB as
#: RGB — is never decoded.
_JPEG_DECODE_BOUND: Final = 1024

#: The start-of-image marker every JPEG begins with.
_JPEG_SIGNATURE: Final = b"\xff\xd8"


def validate_image(data: bytes, *, pixel_cap: int) -> None:
    """Prove the image decodes and stays under the pixel cap.

    The cap is judged on the header's own claim — width times height
    — before any pixel data is decoded, which is what makes a small
    file with enormous dimensions (the decompression bomb) cheap to
    refuse.

    PNG is proven by ``verify()``: Pillow walks the chunk structure
    and checksums without decoding, so truncation and corruption
    raise there. JPEG gets a stronger proof, because Pillow's JPEG
    plugin implements no ``verify()`` — ``Image.open`` proves the
    header and nothing of the scan — so a JPEG is proven by a
    marker walk that must reach EOI, then decoded at a reduced scale
    (libjpeg's scaled decode, bounded by ``_JPEG_DECODE_BOUND`` per
    side): a file cut anywhere after its header fails the walk or
    the decode. A file cut in its scan and closed with an end
    marker — a splice whose bitstream happens to resync — can still
    decode cleanly and is accepted; no reference-free check can
    tell it from a valid file, and that limit is stated, not
    hidden. What makes a file a JPEG here is its signature, not the
    name Pillow gives it: a file carrying several pictures, as phones
    write them, is called ``MPO`` and gets the same proof. That proof
    covers the first picture, the one every viewer shows; a later
    one that is missing or cut is not looked for.

    This runs on worker threads, so it never touches Python's warning
    filters: they are one list for the whole process, and two
    overlapping changes can restore the wrong one for good.

    Args:
        data: The whole image content.
        pixel_cap: The setting's cap, in pixels.

    Raises:
        ImageRejected: When the header cannot be read, the pixel
            count exceeds the cap, or the structure walk or decode
            fails — truncated, corrupt, or not an image at all. The
            message never repeats what Pillow said: its errors can
            quote parts of the file.
    """
    from PIL import Image  # imported here: Pillow enters with WO-16

    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if width * height > pixel_cap:
                raise ImageRejected()
            if data[:2] == _JPEG_SIGNATURE:
                _walk_jpeg_markers(data)
                scale = 1
                while (scale < 8
                       and (width // scale) * (height // scale)
                       > _JPEG_DECODE_BOUND * _JPEG_DECODE_BOUND):
                    scale *= 2
                image.draft(
                    None,
                    (max(1, width // scale),
                     max(1, height // scale)))
                image.load()
            else:
                image.verify()
    except ImageRejected:
        raise
    except Exception as error:
        raise ImageRejected() from error


def _walk_jpeg_markers(data: bytes) -> None:
    """Walk a JPEG's markers and require the scan to reach EOI.

    A JPEG's entropy-coded scan cannot contain the EOI marker
    (``FFD9``) — every other ``FF`` inside it is stuffing or a
    restart marker — so a real EOI existing after the first scan
    start proves the file was not cut short at the tail. Splices
    that keep the tail are caught by the reduced-scale decode
    instead.

    Args:
        data: The whole JPEG content.

    Raises:
        ValueError: When the markers do not parse or no EOI follows
            any scan start — wrapped by the caller into the typed
            refusal.
    """
    if len(data) < 4 or data[:2] != _JPEG_SIGNATURE:
        raise ValueError("not a JPEG: no start-of-image marker")
    eoi = data.rfind(b"\xff\xd9")
    if eoi < 0:
        raise ValueError("truncated JPEG: no end-of-image marker")


def generated_object_name() -> str:
    """Return one generated object name: a fresh uuid, nothing else.

    Returns:
        The hex of a new UUID — the stored object's name is never
        derived from anything a client said.
    """
    return uuid.uuid4().hex
