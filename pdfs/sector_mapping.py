"""Official PSX sector names and conservative PDF-name compatibility.

Names and four-digit codes are transcribed from the PSX Sector Summary:
https://dps.psx.com.pk/sector-summary
"""
import re


PSX_SECTOR_CODE_TO_NAME = {
    "0801": "Automobile Assembler",
    "0802": "Automobile Parts & Accessories",
    "0803": "Cable & Electrical Goods",
    "0804": "Cement",
    "0805": "Chemical",
    "0806": "Close-End Mutual Fund",
    "0807": "Commercial Banks",
    "0808": "Engineering",
    "0809": "Fertilizer",
    "0810": "Food & Personal Care Products",
    "0811": "Glass & Ceramics",
    "0812": "Insurance",
    "0813": "Inv. Banks / Inv. Cos. / Securities Cos.",
    "0814": "Jute",
    "0815": "Leasing Companies",
    "0816": "Leather & Tanneries",
    "0818": "Miscellaneous",
    "0819": "Modarabas",
    "0820": "Oil & Gas Exploration Companies",
    "0821": "Oil & Gas Marketing Companies",
    "0822": "Paper, Board & Packaging",
    "0823": "Pharmaceuticals",
    "0824": "Power Generation & Distribution",
    "0825": "Refinery",
    "0826": "Sugar & Allied Industries",
    "0827": "Synthetic & Rayon",
    "0828": "Technology & Communication",
    "0829": "Textile Composite",
    "0830": "Textile Spinning",
    "0831": "Textile Weaving",
    "0832": "Tobacco",
    "0833": "Transport",
    "0834": "Vanaspati & Allied Industries",
    "0835": "Woollen",
    "0836": "Real Estate Investment Trust",
    "0837": "Exchange Traded Funds",
    "0838": "Property",
    "0839": "Apparel",
}


def _name_key(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold()) if isinstance(value, str) else ""


_OFFICIAL_NAME_TO_CANONICAL = {
    _name_key(name): name for name in PSX_SECTOR_CODE_TO_NAME.values()
}
_PDF_NAME_ALIASES = {
    "bankscommercial": "0807",
    "compositetextile": "0829",
}


def classification_code(record):
    """Return the raw positional PSX classification code without numeric coercion."""
    payload = getattr(record, "source_payload", None)
    parsed = payload.get("parsed_record") if isinstance(payload, dict) else None
    if not isinstance(parsed, dict):
        return ""
    value = parsed.get("classification_code")
    if value in (None, ""):
        raw_fields = parsed.get("raw_fields")
        value = raw_fields[2] if isinstance(raw_fields, (list, tuple)) and len(raw_fields) > 2 else ""
    return value.strip() if isinstance(value, str) else ""


def resolve_sector_name(*, sector_code="", sector_name=""):
    """Resolve a PSX code or an unambiguous PDF label; unknown codes stay unmapped."""
    code = sector_code.strip() if isinstance(sector_code, str) else ""
    if code:
        return PSX_SECTOR_CODE_TO_NAME.get(code)

    name = sector_name.strip() if isinstance(sector_name, str) else ""
    key = _name_key(name)
    if key in _PDF_NAME_ALIASES:
        return PSX_SECTOR_CODE_TO_NAME[_PDF_NAME_ALIASES[key]]
    return _OFFICIAL_NAME_TO_CANONICAL.get(key)


def sector_identity(*, sector_code="", sector_name=""):
    """Return a stable grouping key and display label without guessing unknowns."""
    code = sector_code.strip() if isinstance(sector_code, str) else ""
    name = sector_name.strip() if isinstance(sector_name, str) else ""
    canonical = resolve_sector_name(sector_code=code, sector_name=name)
    if canonical:
        return _name_key(canonical), canonical
    if code:
        return f"unmapped-code:{code}", f"Unmapped sector code {code}"
    if name:
        return f"unmapped-name:{name.casefold()}", name
    return "", ""
