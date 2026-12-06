"""Separa solo límites reconocibles del texto original, sin reescribir contenido."""

import re
import unicodedata
from dataclasses import dataclass


LABELS = {"description": "Descripción", "instructions": "Instrucciones", "links": "Enlaces",
          "terms": "Condiciones", "warranty": "Garantía"}
HEADINGS = (
    ("description", r"descripci[oó]n|description|overview"),
    ("instructions", r"instrucciones(?: de (?:uso|activaci[oó]n|instalaci[oó]n))?|activaci[oó]n|instalaci[oó]n|"
                     r"c[oó]mo (?:usar|activar|instalar)|instructions|activation|installation|how to (?:use|activate|install)"),
    ("links", r"enlaces?|links?|urls?|recursos|resources"),
    ("terms", r"condiciones(?: de uso)?|t[eé]rminos(?: y condiciones)?|terms(?: and conditions)?|conditions|"
              r"restricciones|restrictions|advertencias?|warnings?|notas(?: importantes)?|important notes|notes"),
    ("warranty", r"garant[ií]as?|warrant(?:y|ies)|guarantees?"),
)
PATTERNS = tuple((kind, re.compile(r"^(?:" + names + r")(?:\s*[*_#]*\s*[:：\-–—]|\s*[*_#]*\s*$)"))
                 for kind, names in HEADINGS)
URL_LINE = re.compile(r"^\s*(?:[-*•]\s*)?(?:https?://|tg://|t\.me/)\S+\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class DescriptionSection:
    kind: str
    text: str


def description_sections(text: str) -> tuple[DescriptionSection, ...]:
    """Todo carácter se conserva, en su orden. Sin límites fiables, un solo bloque.

    Los encabezados se reconocen sobre una copia interna. No se traducen ni se
    corrigen los originales; los enlaces dentro de instrucciones/garantías se
    quedan junto a su contexto. Repeticiones ambiguas conservan el bloque completo.
    """
    sections, current, lines = [], "description", []
    for line in text.splitlines(keepends=True):
        normalized = unicodedata.normalize("NFKC", line).casefold().strip()
        normalized = re.sub(r"^[\W_]+", "", normalized)
        kind = next((kind for kind, pattern in PATTERNS if pattern.match(normalized)), None)
        if kind is None and current in ("description", "links") and URL_LINE.fullmatch(line):
            kind = "links"
        if kind is not None and kind != current:
            if "".join(lines).strip():
                sections.append(DescriptionSection(current, "".join(lines)))
                lines = []
            current = kind
        lines.append(line)
    if lines or not sections:
        sections.append(DescriptionSection(current, "".join(lines)))
    kinds = [section.kind for section in sections]
    if len(kinds) != len(set(kinds)):
        return (DescriptionSection("description", text),)
    return tuple(sections)
