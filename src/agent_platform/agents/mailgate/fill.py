"""Writing the values into Oracle's blank form, in the gate and nowhere else (decision B348)."""

from __future__ import annotations

import io
from pathlib import Path

from agent_platform.agents.mailgate.rules import Refused
from agent_platform.pages import notice


def filled(folder: Path, values: dict[str, str]) -> bytes:
    """Oracle's form with every value in it. Refused if the form isn't the one the values are for."""
    from pypdf import (  # only the gate's container and the tests need it
        PdfReader,
        PdfWriter,
    )

    path = folder / notice.BLANK
    if path.stat().st_size > notice.MOST_FORM:
        raise Refused("Oracle's blank form is too big to send")
    try:
        reader = PdfReader(path)
        if set(values) - set(reader.get_fields() or {}):
            raise Refused("Oracle's form doesn't have the fields expected: it may have changed")
        writer = PdfWriter()
        writer.append(reader)
        for page in writer.pages:
            if "/Annots" in page:
                writer.update_page_form_field_values(page, values)
        out = io.BytesIO()
        writer.write(out)
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - a damaged file can raise nearly anything, and its words may quote it
        raise Refused(f"Oracle's form couldn't be filled in ({type(exc).__name__})") from None
    return out.getvalue()
