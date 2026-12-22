# ADR 0003: Media types (video and still images)

Status: accepted (v0.3)

## Context

Video projects need still images as much as footage: photographs to pan across, backgrounds, diagrams, maps, portraits and thumbnail material. Many sources already searched for video (NASA, Commons, Pexels, Pixabay, Europeana, NARA, DVIDS, …) also serve images under the same licence rules, and several open-access museums and libraries serve only images. The core had to carry images without breaking v0.2 callers, cursors, sidecars or the four MCP tool names, and without making every new source edit shared files.

## Decision

- **One item model.** `MediaType` is `video` or `image` (audio later adds a member, a lane and a sniff table). `Clip` keeps its name and gains `media_type` (default video); `duration_s` is `null` for images. `SearchHit` gains `media_type` and `width`. `SourceInfo` lists each source's media types. Output schema `2`.
- **Default stays video.** `SearchQuery.media_types` defaults to `["video"]`, so existing callers (and a "b-roll" query) keep their meaning. Images are asked for explicitly: `["image"]` or `["video","image"]`. New filters: `min_width`, `orientation` (landscape, portrait, square = aspect within 0.9-1.1, computed from width and height) and `exclude_ai_generated` (default true). Duration filters apply to video only.
- **Lanes.** Protocol 2 adds `ProviderInfo.media_types`, `ProviderSearch.media_type` (one per request) and `ProviderSearch.commercial_only` (an upstream licence filter hint; the service re-applies its own). The service searches one lane per (source, media type) the query asks for and the provider supports, with its own native ranks, cursor position and deep-paging cap, fused by reciprocal-rank fusion. Lane key: the source id for video, `source:image` otherwise (`:` cannot occur in a source id), so v0.2 cursors stay valid. Fields added in v0.3 enter the query hash only when they differ from their defaults. A protocol-1 provider is loaded and searched as video-only.
- **Ids.** A provider's clip ids are unique across its media types; `details(clip_id)` infers the type from the id. Where native ids collide, image ids get a prefix (`photo-123`, `image-123`) and video ids stay unchanged, so v0.2 downloads and sidecars remain valid.
- **Renditions.** For images `best`/`smallest` choose among web-renderable containers (jpg, png, webp, gif, avif); TIFF and SVG are picked by explicit id only (Chromium cannot render TIFF; SVG is opt-in).
- **Downloads.** Content checks follow the clip's media type: an image clip never yields video bytes and a video clip never yields image bytes (GIF starts with the MPEG-TS sync byte, AVIF uses an `ftyp` box). SVG is accepted only as `image/svg+xml` and is never parsed. Images have their own size cap, `OPENFOOTAGE_MAX_IMAGE_BYTES`. Sidecars are `openfootage.sidecar/2` with `media_type`; `/1` sidecars are still recognised as video.
- **Dedupe** never merges across media types; images merge only on an identity (same source and id, or the same landing page in two sources), never on title and aspect ratio, which different photos share, and the higher licence confidence survives (a per-item Commons licence beats the same painting through an aggregator).
- **AI-generated items** carry the `ai_generated` caveat. It is a disclosure, not a rights limit: it never downgrades the licence, but such items are hidden by default (counted as `filtered`).
- **Discovered providers.** Built-in providers are found with `pkgutil.iter_modules`: each module except `base` and `_*` exports `PROVIDER: Final[ProviderFactory]`. A new source is one module plus its tests, fixtures and source page; shared settings and licence ids for the planned v0.3 sources were added once, up front.
- **Tool names stay** `list_sources`, `search_footage`, `get_clip_details`, `download_clip`: renaming would break every client config, and "footage" in the descriptions now covers stills.

## Consequences

- Image-only sources fit the same protocol; a provider's own image API caps go into the single `max_page_size`/`max_offset` (the tighter value wins).
- A mixed search makes up to two requests per provider (one per lane) and shares the provider's politeness bucket, so it is slower than a video-only search for sources with strict rate limits.
- The contract suite gains image hooks (`image_search_fixture`, `route_image_search`, `image_details_fixture`, `media_types`) and checks image lanes for every provider that declares them.
