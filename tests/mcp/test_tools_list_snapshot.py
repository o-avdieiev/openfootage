# ruff: noqa: E501  (the inline snapshot holds long description strings verbatim)
from collections.abc import Iterator

from inline_snapshot import snapshot
from mcp.types import Tool
from pydantic import JsonValue

from mcp import Client
from tests.mcp.support import make_server


def dump(tool: Tool) -> dict[str, JsonValue]:
    dumped: dict[str, JsonValue] = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
    return dumped


def keys(value: JsonValue) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from keys(child)


async def list_tools() -> list[dict[str, JsonValue]]:
    async with Client(make_server()) as client:
        result = await client.list_tools()
    return [dump(tool) for tool in result.tools]


async def test_tools_list_snapshot() -> None:
    assert await list_tools() == snapshot(
        [
            {
                "name": "list_sources",
                "description": """\
List every source with whether it is enabled, why not if disabled, its media types and a summary of its license terms.

Use it to pick ids for the `sources` argument of search_footage, or after an unknown or disabled source error.\
""",
                "inputSchema": {"type": "object", "properties": {}},
                "outputSchema": {
                    "$defs": {
                        "ErrorCode": {
                            "enum": [
                                "invalid_argument",
                                "invalid_cursor",
                                "unknown_source",
                                "source_disabled",
                                "missing_api_key",
                                "api_key_rejected",
                                "clip_not_found",
                                "rendition_not_found",
                                "upstream_error",
                                "upstream_timeout",
                                "rate_limited",
                                "deadline_exceeded",
                                "deep_paging_limit",
                                "source_gave_up",
                                "host_not_allowed",
                                "download_too_large",
                                "download_bad_content",
                                "download_failed",
                                "provider_load_failed",
                                "license_flag_missing",
                                "internal",
                            ],
                            "title": "ErrorCode",
                            "type": "string",
                        },
                        "MediaType": {"enum": ["video", "image"], "title": "MediaType", "type": "string"},
                        "Origin": {"enum": ["builtin", "external"], "title": "Origin", "type": "string"},
                        "SourceInfo": {
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string"},
                                "name": {"type": "string"},
                                "enabled": {"type": "boolean"},
                                "disabled_reason": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                "origin": {"$ref": "#/$defs/Origin"},
                                "license_summary": {"type": "string"},
                                "homepage": {"type": "string"},
                                "terms_url": {"type": "string"},
                                "media_types": {"default": ["video"], "items": {"$ref": "#/$defs/MediaType"}, "type": "array"},
                            },
                            "required": ["id", "name", "enabled", "disabled_reason", "origin", "license_summary", "homepage", "terms_url"],
                            "title": "SourceInfo",
                            "type": "object",
                        },
                        "SourceWarning": {
                            "additionalProperties": False,
                            "properties": {
                                "code": {"$ref": "#/$defs/ErrorCode"},
                                "source": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                "message": {"type": "string"},
                            },
                            "required": ["code", "source", "message"],
                            "title": "SourceWarning",
                            "type": "object",
                        },
                    },
                    "additionalProperties": False,
                    "properties": {
                        "sources": {"items": {"$ref": "#/$defs/SourceInfo"}, "type": "array"},
                        "warnings": {"default": [], "items": {"$ref": "#/$defs/SourceWarning"}, "type": "array"},
                    },
                    "required": ["sources"],
                    "title": "SourcesResult",
                    "type": "object",
                },
                "annotations": {"readOnlyHint": True, "openWorldHint": False},
            },
            {
                "name": "search_footage",
                "description": """\
Search openly licensed and public-domain video and still images across sources; return one page of compact hits.

Video only unless `media_types` says otherwise; each hit has a `media_type`. Each hit's license has
`commercial_use`: true, false, or null meaning unknown. `hidden` counts the items that were filtered out, by
reason. `warnings` lists sources that failed or were cut short; the other sources still answer.
While `next_cursor` is not null, call again with the same arguments and that cursor to get more hits.
Licenses are reported as the sources state them: verify them yourself before use.\
""",
                "inputSchema": {
                    "type": "object",
                    "$defs": {
                        "Confidence": {
                            "description": "How much the license claim can be trusted. Declaration order is the trust order, highest first.",
                            "enum": [
                                "explicit-per-item",
                                "source-default",
                                "collection-default",
                                "uploader-asserted",
                                "inferred",
                                "unknown",
                            ],
                            "title": "Confidence",
                            "type": "string",
                        }
                    },
                    "properties": {
                        "query": {"description": "What the footage shows, in plain words (1-200 characters).", "type": "string"},
                        "media_types": {
                            "anyOf": [{"items": {"enum": ["video", "image"], "type": "string"}, "type": "array"}, {"type": "null"}],
                            "default": None,
                            "description": 'Kinds of item to return: ["video"] (the default), ["image"] for still images, or ["video","image"].',
                        },
                        "sources": {
                            "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
                            "default": None,
                            "description": "Source ids to search; omit to search every enabled source that has the media types.",
                        },
                        "commercial_only": {
                            "default": True,
                            "description": "Only return clips whose license allows commercial use. Set false to see every license.",
                            "type": "boolean",
                        },
                        "include_unknown": {
                            "default": False,
                            "description": "With commercial_only, also return clips whose commercial use is unknown (commercial_use=null).",
                            "type": "boolean",
                        },
                        "min_confidence": {
                            "$ref": "#/$defs/Confidence",
                            "default": "inferred",
                            "description": "Lowest license confidence to return; only applies with commercial_only=true.",
                        },
                        "min_height": {
                            "anyOf": [{"type": "integer"}, {"type": "null"}],
                            "default": None,
                            "description": "Minimum frame height in pixels, for example 1080.",
                        },
                        "min_width": {
                            "anyOf": [{"type": "integer"}, {"type": "null"}],
                            "default": None,
                            "description": "Minimum frame width in pixels, for example 1920.",
                        },
                        "orientation": {
                            "anyOf": [{"enum": ["landscape", "portrait", "square"], "type": "string"}, {"type": "null"}],
                            "default": None,
                            "description": "landscape, portrait or square (aspect ratio 0.9-1.1), from the item's size.",
                        },
                        "min_duration_s": {
                            "anyOf": [{"type": "number"}, {"type": "null"}],
                            "default": None,
                            "description": "Minimum duration in seconds (video only).",
                        },
                        "max_duration_s": {
                            "anyOf": [{"type": "number"}, {"type": "null"}],
                            "default": None,
                            "description": "Maximum duration in seconds (video only).",
                        },
                        "strict_filters": {
                            "default": False,
                            "description": "Hide items whose size or duration is unknown instead of returning them marked in unverified_filters.",
                            "type": "boolean",
                        },
                        "exclude_ai_generated": {
                            "default": True,
                            "description": "Hide items the source flags as made with generative AI. Set false to include them.",
                            "type": "boolean",
                        },
                        "limit": {"default": 10, "description": "Hits per page, 1-50.", "type": "integer"},
                        "cursor": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "default": None,
                            "description": "next_cursor from the previous page of the same search; omit for page one.",
                        },
                    },
                    "required": ["query"],
                },
                "outputSchema": {
                    "$defs": {
                        "Caveat": {
                            "enum": [
                                "trademark_insignia",
                                "no_endorsement",
                                "publicity_likeness",
                                "third_party_content",
                                "contractor_made",
                                "music_rights",
                                "ai_generated",
                            ],
                            "title": "Caveat",
                            "type": "string",
                        },
                        "Confidence": {
                            "description": "How much the license claim can be trusted. Declaration order is the trust order, highest first.",
                            "enum": [
                                "explicit-per-item",
                                "source-default",
                                "collection-default",
                                "uploader-asserted",
                                "inferred",
                                "unknown",
                            ],
                            "title": "Confidence",
                            "type": "string",
                        },
                        "ErrorCode": {
                            "enum": [
                                "invalid_argument",
                                "invalid_cursor",
                                "unknown_source",
                                "source_disabled",
                                "missing_api_key",
                                "api_key_rejected",
                                "clip_not_found",
                                "rendition_not_found",
                                "upstream_error",
                                "upstream_timeout",
                                "rate_limited",
                                "deadline_exceeded",
                                "deep_paging_limit",
                                "source_gave_up",
                                "host_not_allowed",
                                "download_too_large",
                                "download_bad_content",
                                "download_failed",
                                "provider_load_failed",
                                "license_flag_missing",
                                "internal",
                            ],
                            "title": "ErrorCode",
                            "type": "string",
                        },
                        "FilterName": {
                            "enum": ["min_height", "min_duration_s", "max_duration_s", "min_width", "orientation"],
                            "title": "FilterName",
                            "type": "string",
                        },
                        "HiddenCounts": {
                            "additionalProperties": False,
                            "properties": {
                                "non_commercial": {"default": 0, "type": "integer"},
                                "unknown_license": {"default": 0, "type": "integer"},
                                "low_confidence": {"default": 0, "type": "integer"},
                                "filtered": {"default": 0, "type": "integer"},
                                "unverified": {"default": 0, "type": "integer"},
                                "duplicates": {"default": 0, "type": "integer"},
                            },
                            "title": "HiddenCounts",
                            "type": "object",
                        },
                        "LicenseSummary": {
                            "additionalProperties": False,
                            "description": "Compact license for a search hit; get_clip_details returns the full license, attribution text included.",
                            "properties": {
                                "id": {"type": "string"},
                                "commercial_use": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "confidence": {"$ref": "#/$defs/Confidence"},
                                "caveats": {"default": [], "items": {"$ref": "#/$defs/Caveat"}, "type": "array"},
                            },
                            "required": ["id", "commercial_use", "confidence"],
                            "title": "LicenseSummary",
                            "type": "object",
                        },
                        "MediaType": {"enum": ["video", "image"], "title": "MediaType", "type": "string"},
                        "Origin": {"enum": ["builtin", "external"], "title": "Origin", "type": "string"},
                        "SearchHit": {
                            "additionalProperties": False,
                            "properties": {
                                "source": {"type": "string"},
                                "clip_id": {"type": "string"},
                                "media_type": {"$ref": "#/$defs/MediaType"},
                                "title": {"maxLength": 120, "type": "string"},
                                "duration_s": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                                "width": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                                "height": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                                "license": {"$ref": "#/$defs/LicenseSummary"},
                                "page_url": {"type": "string"},
                                "thumbnail_url": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                "origin": {"$ref": "#/$defs/Origin"},
                                "unverified_filters": {"default": [], "items": {"$ref": "#/$defs/FilterName"}, "type": "array"},
                            },
                            "required": [
                                "source",
                                "clip_id",
                                "media_type",
                                "title",
                                "duration_s",
                                "width",
                                "height",
                                "license",
                                "page_url",
                                "thumbnail_url",
                                "origin",
                            ],
                            "title": "SearchHit",
                            "type": "object",
                        },
                        "SourceWarning": {
                            "additionalProperties": False,
                            "properties": {
                                "code": {"$ref": "#/$defs/ErrorCode"},
                                "source": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                "message": {"type": "string"},
                            },
                            "required": ["code", "source", "message"],
                            "title": "SourceWarning",
                            "type": "object",
                        },
                    },
                    "additionalProperties": False,
                    "properties": {
                        "schema_version": {"default": "2", "type": "string"},
                        "hits": {"items": {"$ref": "#/$defs/SearchHit"}, "type": "array"},
                        "next_cursor": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "warnings": {"default": [], "items": {"$ref": "#/$defs/SourceWarning"}, "type": "array"},
                        "hidden": {
                            "$ref": "#/$defs/HiddenCounts",
                            "default": {
                                "non_commercial": 0,
                                "unknown_license": 0,
                                "low_confidence": 0,
                                "filtered": 0,
                                "unverified": 0,
                                "duplicates": 0,
                            },
                        },
                    },
                    "required": ["hits", "next_cursor"],
                    "title": "SearchResult",
                    "type": "object",
                },
                "annotations": {"readOnlyHint": True, "openWorldHint": True},
            },
            {
                "name": "get_clip_details",
                "description": """\
Get one item's full metadata, its full license (basis, confidence, caveats, attribution text) and its renditions.

Rendition ids from here can be passed to download_clip. Verify the license on the clip's page before use.\
""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "source": {"description": "Source id from list_sources, for example 'nasa'.", "type": "string"},
                        "clip_id": {"description": "Item id (clip_id) exactly as returned by search_footage.", "type": "string"},
                    },
                    "required": ["source", "clip_id"],
                },
                "outputSchema": {
                    "$defs": {
                        "Caveat": {
                            "enum": [
                                "trademark_insignia",
                                "no_endorsement",
                                "publicity_likeness",
                                "third_party_content",
                                "contractor_made",
                                "music_rights",
                                "ai_generated",
                            ],
                            "title": "Caveat",
                            "type": "string",
                        },
                        "Clip": {
                            "additionalProperties": False,
                            "description": "One item: a video clip or a still image. duration_s is null for images.",
                            "properties": {
                                "source": {"type": "string"},
                                "clip_id": {"type": "string"},
                                "media_type": {"$ref": "#/$defs/MediaType", "default": "video"},
                                "origin": {"$ref": "#/$defs/Origin", "default": "builtin"},
                                "unusable_reason": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "title": {"type": "string"},
                                "description": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "duration_s": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": None},
                                "width": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
                                "height": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
                                "thumbnail_url": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "page_url": {"type": "string"},
                                "creator": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "date": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "license": {"$ref": "#/$defs/License"},
                            },
                            "required": ["source", "clip_id", "title", "page_url", "license"],
                            "title": "Clip",
                            "type": "object",
                        },
                        "Confidence": {
                            "description": "How much the license claim can be trusted. Declaration order is the trust order, highest first.",
                            "enum": [
                                "explicit-per-item",
                                "source-default",
                                "collection-default",
                                "uploader-asserted",
                                "inferred",
                                "unknown",
                            ],
                            "title": "Confidence",
                            "type": "string",
                        },
                        "License": {
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string"},
                                "url": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "version": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "basis": {"$ref": "#/$defs/RightsBasis"},
                                "confidence": {"$ref": "#/$defs/Confidence"},
                                "commercial_use": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "derivatives_allowed": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "attribution_required": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "share_alike": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "jurisdiction_note": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "caveats": {"default": [], "items": {"$ref": "#/$defs/Caveat"}, "type": "array", "uniqueItems": True},
                                "attribution_text": {"type": "string"},
                                "alternatives": {"default": [], "items": {"$ref": "#/$defs/License"}, "type": "array"},
                                "source_statement": {"anyOf": [{"maxLength": 300, "type": "string"}, {"type": "null"}], "default": None},
                            },
                            "required": [
                                "id",
                                "basis",
                                "confidence",
                                "commercial_use",
                                "derivatives_allowed",
                                "attribution_required",
                                "share_alike",
                                "attribution_text",
                            ],
                            "title": "License",
                            "type": "object",
                        },
                        "MediaType": {"enum": ["video", "image"], "title": "MediaType", "type": "string"},
                        "Origin": {"enum": ["builtin", "external"], "title": "Origin", "type": "string"},
                        "Rendition": {
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string"},
                                "url": {"type": "string"},
                                "container": {"type": "string"},
                                "width": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
                                "height": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
                                "bytes": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
                                "checksum": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                            },
                            "required": ["id", "url", "container"],
                            "title": "Rendition",
                            "type": "object",
                        },
                        "RightsBasis": {
                            "enum": [
                                "us-gov-work",
                                "cc-license",
                                "cc0",
                                "pd-mark",
                                "pd-expired",
                                "pd-unspecified",
                                "rightsstatements",
                                "agency-policy",
                                "uploader-asserted",
                                "platform-license",
                                "unknown",
                            ],
                            "title": "RightsBasis",
                            "type": "string",
                        },
                    },
                    "additionalProperties": False,
                    "properties": {
                        "schema_version": {"default": "2", "type": "string"},
                        "clip": {"$ref": "#/$defs/Clip"},
                        "renditions": {"items": {"$ref": "#/$defs/Rendition"}, "type": "array"},
                    },
                    "required": ["clip", "renditions"],
                    "title": "ClipDetails",
                    "type": "object",
                },
                "annotations": {"readOnlyHint": True, "openWorldHint": True},
            },
            {
                "name": "download_clip",
                "description": """\
Download one rendition of a video or image into the download directory, with a `.license.json` sidecar next to it.

Downloading the same rendition again returns the existing file with already_present=true. The sidecar records the
license as reported by the source; verify it yourself before use.\
""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "source": {"description": "Source id from list_sources, for example 'nasa'.", "type": "string"},
                        "clip_id": {"description": "Item id (clip_id) exactly as returned by search_footage.", "type": "string"},
                        "rendition": {
                            "default": "best",
                            "description": "A rendition id from get_clip_details, or 'best' (largest) or 'smallest'. For images both pick web formats.",
                            "type": "string",
                        },
                    },
                    "required": ["source", "clip_id"],
                },
                "outputSchema": {
                    "$defs": {
                        "Caveat": {
                            "enum": [
                                "trademark_insignia",
                                "no_endorsement",
                                "publicity_likeness",
                                "third_party_content",
                                "contractor_made",
                                "music_rights",
                                "ai_generated",
                            ],
                            "title": "Caveat",
                            "type": "string",
                        },
                        "Confidence": {
                            "description": "How much the license claim can be trusted. Declaration order is the trust order, highest first.",
                            "enum": [
                                "explicit-per-item",
                                "source-default",
                                "collection-default",
                                "uploader-asserted",
                                "inferred",
                                "unknown",
                            ],
                            "title": "Confidence",
                            "type": "string",
                        },
                        "License": {
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string"},
                                "url": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "version": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "basis": {"$ref": "#/$defs/RightsBasis"},
                                "confidence": {"$ref": "#/$defs/Confidence"},
                                "commercial_use": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "derivatives_allowed": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "attribution_required": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "share_alike": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                                "jurisdiction_note": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                "caveats": {"default": [], "items": {"$ref": "#/$defs/Caveat"}, "type": "array", "uniqueItems": True},
                                "attribution_text": {"type": "string"},
                                "alternatives": {"default": [], "items": {"$ref": "#/$defs/License"}, "type": "array"},
                                "source_statement": {"anyOf": [{"maxLength": 300, "type": "string"}, {"type": "null"}], "default": None},
                            },
                            "required": [
                                "id",
                                "basis",
                                "confidence",
                                "commercial_use",
                                "derivatives_allowed",
                                "attribution_required",
                                "share_alike",
                                "attribution_text",
                            ],
                            "title": "License",
                            "type": "object",
                        },
                        "RightsBasis": {
                            "enum": [
                                "us-gov-work",
                                "cc-license",
                                "cc0",
                                "pd-mark",
                                "pd-expired",
                                "pd-unspecified",
                                "rightsstatements",
                                "agency-policy",
                                "uploader-asserted",
                                "platform-license",
                                "unknown",
                            ],
                            "title": "RightsBasis",
                            "type": "string",
                        },
                    },
                    "additionalProperties": False,
                    "properties": {
                        "path": {"type": "string"},
                        "sidecar_path": {"type": "string"},
                        "bytes": {"type": "integer"},
                        "sha256": {"type": "string"},
                        "rendition": {"type": "string"},
                        "already_present": {"type": "boolean"},
                        "license": {"$ref": "#/$defs/License"},
                    },
                    "required": ["path", "sidecar_path", "bytes", "sha256", "rendition", "already_present", "license"],
                    "title": "DownloadResult",
                    "type": "object",
                },
                "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
            },
        ]
    )


async def test_no_schema_key_uses_british_spelling() -> None:
    tools = await list_tools()
    offending = [key for tool in tools for key in keys(tool) if "licence" in key.lower()]
    assert offending == []
