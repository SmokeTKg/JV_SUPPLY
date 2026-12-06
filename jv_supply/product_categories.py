"""Agrupación comercial conservadora sobre una copia interna del nombre."""

import re
import unicodedata


CATEGORIES = (
    ("chatgpt", "ChatGPT", r"chat\s?gpt|openai|codex"), ("grok", "Grok", r"grok"),
    ("netflix", "Netflix", r"netflix"), ("spotify", "Spotify", r"spotify"), ("canva", "Canva", r"canva"),
    ("gemini", "Gemini", r"gemini"),
    ("veo3", "Veo 3", r"veo[\s._-]*3(?:[._-]\d+)?(?:[\s._-]*(?:fast|pro))?"),
    ("sora", "Sora", r"sora(?:[\s._-]*2)?"),
    ("flow", "Google Flow", r"google[\s._-]*flow"),
    ("nanobanana", "Nano Banana", r"nano[\s._-]*banana"),
    ("kling", "Kling AI", r"kling"),
    ("runway", "Runway", r"runway"),
    ("midjourney", "Midjourney", r"midjourney"),
    ("suno", "Suno", r"suno"),
    ("elevenlabs", "ElevenLabs", r"eleven[\s._-]*labs"),
    ("heygen", "HeyGen", r"hey[\s._-]*gen"),
    ("higgsfield", "Higgsfield", r"higgsfield"),
    ("pika", "Pika", r"pika"),
    ("leonardo", "Leonardo AI", r"leonardo"),
    ("luma", "Luma", r"luma"),
    ("hailuo", "Hailuo", r"hailuo"),
    ("seedance", "Seedance", r"seedance"),
    ("gamma", "Gamma", r"gamma"),
    ("invideo", "InVideo", r"invideo"),
    ("telegram", "Telegram", r"telegram"),
    ("vpn", "VPN", r"vpn|nordvpn|surfshark|expressvpn|protonvpn|windscribe"),
    ("youtube", "YouTube", r"youtube"), ("microsoft", "Microsoft", r"microsoft|office\s?365|ms\s?365"),
    ("discord", "Discord", r"discord"), ("claude", "Claude", r"claude|anthropic"),
    ("adobe", "Adobe", r"adobe|photoshop|illustrator"), ("apple", "Apple / iCloud", r"icloud|apple\s?(?:music|tv)"),
    ("capcut", "CapCut", r"capcut"), ("perplexity", "Perplexity", r"perplexity"),
    ("google", "Google / Gmail", r"gmail|googlemail|google\s?one"), ("github", "GitHub", r"github"),
    ("duolingo", "Duolingo", r"duolingo"), ("crunchyroll", "Crunchyroll", r"crunchyroll"),
    ("facebook", "Facebook", r"facebook"), ("instagram", "Instagram", r"instagram"), ("tiktok", "TikTok", r"tiktok"),
    ("kiro", "Kiro", r"kiro"), ("cursor", "Cursor", r"cursor"), ("windsurf", "Windsurf", r"windsurf"),
    ("qoder", "Qoder", r"qoder"), ("qwen", "Qwen", r"qwen"), ("trae", "Trae", r"trae"),
    ("notion", "Notion", r"notion"), ("figma", "Figma", r"figma"), ("linkedin", "LinkedIn", r"linkedin"),
    ("grammarly", "Grammarly", r"grammarly"), ("freepik", "Freepik", r"freepik"), ("zoom", "Zoom", r"zoom"),
    ("lovable", "Lovable", r"lovable"), ("replit", "Replit", r"replit"),
)
LABELS = {key: label for key, label, _ in CATEGORIES} | {"other": "Otros"}
PATTERNS = tuple((key, re.compile(r"(?<!\w)(?:" + pattern + r")(?!\w)")) for key, _, pattern in CATEGORIES)


def category_for(product):
    # NFKC convierte ™ en letras TM; separarlo antes evita perder la marca real.
    normalized = unicodedata.normalize("NFKC", re.sub("[™®℠]", " ", product.name)).casefold()
    matches = {key for key, pattern in PATTERNS if pattern.search(normalized)}
    return next(iter(matches)) if len(matches) == 1 else "other"


def grouped(items):
    """Cada producto aparece en todas las familias de su nombre, una vez por grupo.

    No altera los productos originales, el stock, los precios ni su identificador.
    Las familias vacías no se muestran en Telegram.
    """
    result = {}
    for item in items:
        name = unicodedata.normalize(
            "NFKC", re.sub("[™®℠]", " ", item.product.name)
        ).casefold()
        matches = [key for key, pattern in PATTERNS if pattern.search(name)]
        for key in matches or ["other"]:
            result.setdefault(key, []).append(item)
    return {key: tuple(result[key]) for key in LABELS if key in result}
