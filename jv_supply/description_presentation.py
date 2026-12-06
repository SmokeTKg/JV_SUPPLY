"""Legibilidad mediante espacios y saltos de línea; nunca genera contenido."""

import re


LIST_ITEM = re.compile(r"^\s*(?:[-*•▪●]|\d+[.)])\s+\S")
EXISTING_HEADING = re.compile(r"^\s*(?:#{1,6}\s+\S|\*\*.+\*\*\s*$|[^:\n]{1,70}:)")
URL_LINE = re.compile(r"^\s*(?:https?://|tg://|t\.me/)\S+\s*$", re.IGNORECASE)


def format_description(original: str) -> str:
    """Conserva todos los caracteres no blancos y su orden, sin cortar enlaces.

    Solo organiza límites de líneas existentes. No divide frases, no interpreta
    HTML/Markdown, no traduce y no elimina duplicados. Conserva la sangría de listas.
    """
    lines, previous_list, previous_link = [], False, False
    for source in original.splitlines():
        line = source.rstrip()
        if not line.strip():
            if lines and lines[-1]:
                lines.append("")
            previous_list = previous_link = False
            continue
        is_list = bool(LIST_ITEM.match(line))
        is_link = bool(URL_LINE.fullmatch(line))
        is_heading = bool(EXISTING_HEADING.match(line)) and not is_list and not is_link
        separate = is_heading or is_list and not previous_list or is_link and not previous_link or previous_link and not is_link
        if separate and lines and lines[-1]:
            lines.append("")
        lines.append(line)
        previous_list, previous_link = is_list, is_link
    return "\n".join(lines).strip("\n")
