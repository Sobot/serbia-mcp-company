"""JSON Schemas for tool output, following the Serbia MCP Contract (company domain).

COMPANY_RESULT is the contract's company_get result item. Additions beyond the contract,
proposed to it: `legal_form_label`, `municipality_code`, `main_activity.classification` and
`match` (lookup only). `pib`, `short_name`, `registered_address.address_id` and `location` are
always null: APR open data does not carry them.
"""

from __future__ import annotations

LOCAL_TEXT = {
    "type": "object",
    "required": ["text", "script", "text_latin"],
    "properties": {
        "text": {"type": "string", "description": "As published."},
        "script": {"enum": ["latn", "cyrl"]},
        "text_latin": {"type": "string", "description": "Latin, diacritics kept."},
    },
}

REGISTRY_CITATION = {
    "type": "object",
    "required": ["kind", "register", "record_id", "source", "retrieved_at", "live", "caveat"],
    "properties": {
        "kind": {"const": "registry"},
        "register": {"enum": ["apr", "rgz_address", "ekatastar"]},
        "record_id": {"type": "string"},
        "record_uri": {"type": ["string", "null"]},
        "source": {"type": "string"},
        "retrieved_at": {"type": "string", "format": "date-time"},
        "live": {"type": "boolean"},
        "cache_age_s": {"type": ["integer", "null"]},
        "caveat": {"type": "string"},
    },
}

STATUS = {"enum": ["active", "in_liquidation", "in_bankruptcy", "deleted", "other"]}

COMPANY_RESULT = {
    "type": "object",
    "required": ["mb", "name", "legal_form", "status", "registered_address", "citation"],
    "properties": {
        "mb": {"type": "string", "description": "Matični broj, 8 digits."},
        "pib": {"type": ["string", "null"], "description": "Not in APR open data: null."},
        "name": LOCAL_TEXT,
        "short_name": {"type": ["string", "null"]},
        "legal_form": {"type": "string", "description": "DOO, AD, OD, KD, JP, ZADRUGA …"},
        "legal_form_label": {"type": "string"},
        "status": STATUS,
        "status_label": {"type": "string", "description": "APR's own label, verbatim."},
        "founded": {"type": ["string", "null"], "format": "date"},
        "registered_address": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "Municipality of the seat."},
                "address_id": {"type": ["string", "null"]},
                "municipality": {"type": ["string", "null"]},
            },
        },
        "municipality_code": {"type": "string", "description": "APR/RGZ municipality code."},
        "main_activity": {
            "type": ["object", "null"],
            "properties": {
                "code": {"type": "string", "description": "Šifra delatnosti (KD2025)."},
                "name": {"type": "string"},
                "classification": {"type": "string", "description": "KD2025 or KD2010."},
            },
        },
        "activities": {"type": "array", "items": {"type": "object"}},
        "location": {"type": ["object", "null"]},
        "match": {"enum": ["exact", "all_words", "partial", "filter"]},
        "citation": REGISTRY_CITATION,
    },
}

PAGE = {
    "type": "object",
    "required": ["total", "shown", "offset"],
    "properties": {
        "total": {"type": "integer"},
        "shown": {"type": "integer"},
        "offset": {"type": "integer"},
        "next_offset": {"type": ["integer", "null"]},
    },
}

ENVELOPE = {
    "type": "object",
    "required": ["summary", "results", "caveats", "coverage_gaps"],
    "properties": {
        "summary": {"type": "string"},
        "results": {"type": "array", "items": COMPANY_RESULT},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "coverage_gaps": {"type": "array", "items": {"type": "string"}},
        "page": PAGE,
        "as_of_date": {"type": "string", "format": "date"},
        "redacted": {"type": "array", "items": {"type": "string"}},
    },
}

BATCH = {
    "type": "object",
    "required": ["summary", "items", "matched", "unmatched", "by_status"],
    "properties": {
        "summary": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["index", "query", "result"],
                "properties": {
                    "index": {"type": "integer"},
                    "query": {"type": "string"},
                    "result": {"anyOf": [COMPANY_RESULT, {"type": "null"}]},
                    "candidates": {"type": "integer"},
                    "caveats": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "matched": {"type": "integer"},
        "unmatched": {"type": "integer"},
        "by_status": {"type": "object", "additionalProperties": {"type": "integer"}},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "coverage_gaps": {"type": "array", "items": {"type": "string"}},
        "as_of_date": {"type": "string", "format": "date"},
    },
}

ABOUT = {
    "type": "object",
    "required": ["summary", "profile", "contract_version", "domains"],
    "properties": {
        "summary": {"type": "string"},
        "profile": {"type": "string"},
        "contract_version": {"type": "string"},
        "domains": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["domain", "tools", "sources", "gaps"],
                "properties": {
                    "domain": {"type": "string"},
                    "tools": {"type": "array", "items": {"type": "string"}},
                    "sources": {"type": "array", "items": {"type": "object"}},
                    "gaps": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}
