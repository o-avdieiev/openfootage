"""License normalisation: ids, flags, the third-party downgrade, primary selection and attribution text.

Pure functions only (no I/O). Every provider maps its own rights fields onto these helpers so that the
same license always gets the same id, flags and attribution format.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final

from openfootage.models import Caveat, Confidence, License, RightsBasis


@dataclass(frozen=True)
class AttributionParts:
    title: str
    author: str | None
    source_name: str
    page_url: str


US_GOV_PD: Final = "LicenseRef-openfootage-us-gov-pd"
PD_MARK: Final = "LicenseRef-openfootage-pd-mark"
PD_UNSPECIFIED: Final = "LicenseRef-openfootage-pd-unspecified"
RS_NOC_US: Final = "LicenseRef-openfootage-rs-noc-us"
NO_KNOWN_RESTRICTIONS: Final = "LicenseRef-openfootage-no-known-restrictions"
# Media on a US government site that is credited to, or made by, someone other than the government: reuse follows the
# hosting agency's media policy and the credited party's rights, never "US government work".
GOV_HOSTED: Final = "LicenseRef-openfootage-gov-hosted"
NASA_MEDIA_GUIDELINES: Final = "LicenseRef-openfootage-nasa-media-guidelines"
# Stock-site licences that cover every upload: free commercial use and edits, no attribution required, but with
# site-specific restrictions (no resale of unaltered copies, people and trademarks) carried as caveats and the
# source statement.
PEXELS_LICENSE: Final = "LicenseRef-openfootage-pexels-license"
PIXABAY_LICENSE: Final = "LicenseRef-openfootage-pixabay-content-license"
UNSPLASH_LICENSE: Final = "LicenseRef-openfootage-unsplash-license"
# The Coverr License itself needs no credit, but Coverr's free API tier requires one credit link per post.
COVERR_LICENSE: Final = "LicenseRef-openfootage-coverr-license"
UNKNOWN: Final = "LicenseRef-openfootage-unknown"

US_GOV_NOTE: Final = "Public domain in the United States as a US government work (17 U.S.C. §105); status elsewhere may differ."
GOV_HOSTED_NOTE: Final = (
    "Hosted by a US government agency but credited to or made by another party; it may not be a US government work, "
    "and that party may hold rights."
)

# Curated organisations that hold their own rights in media hosted by US government agencies (NASA in particular):
# partner agencies, contractors, universities and wire services. Staff are credited by personal name
# ("NASA/Bill Ingalls"), so an open rule such as "any token that is not NASA" would flag every staff photographer.
NON_GOV_ORGS: Final = (
    "ESA",
    "JAXA",
    "CSA",
    "Roscosmos",
    "ISRO",
    "DLR",
    "CNES",
    "SpaceX",
    "Boeing",
    "Lockheed Martin",
    "Northrop Grumman",
    "Blue Origin",
    "Sierra Space",
    "Axiom",
    "ULA",
    "United Launch Alliance",
    "STScI",
    "Space Telescope Science Institute",
    "Rocket Lab",
    "Firefly",
    "Firefly Aerospace",
    "Intuitive Machines",
    "Astrobotic",
    "Bigelow",
    "Bigelow Aerospace",
    "Virgin Galactic",
    "Virgin Orbit",
    "Red Bull",
    "Rolls Royce",
    "Rolls-Royce",
    "Aerojet Rocketdyne",
    "Scaled Composites",
    "Ball Aerospace",
    "ASU",
    "MSSS",
    "SwRI",
    "APL",
    "JHUAPL",
    "University",
    "Getty",
    "AP",
    "Associated Press",
    "Reuters",
    "AFP",
)
CONTRACTOR_ORGS: Final = ("JPL", "JPL-Caltech", "Caltech", "Jet Propulsion Laboratory")

_CC_CODES: Final = frozenset({"by", "by-sa", "by-nc", "by-nc-sa", "by-nd", "by-nc-nd"})
_CC_VERSIONS: Final = frozenset({"1.0", "2.0", "2.5", "3.0", "4.0"})
_CC_ID_RE: Final = re.compile(r"^CC-(BY(?:-NC)?(?:-SA|-ND)?)-(\d\.\d)(-IGO)?$")
_COMMONS_CC_RE: Final = re.compile(r"^cc-(by(?:-nc)?(?:-sa|-nd)?)-(\d\.\d)(?:-(.+))?$")
_PD_FREE_IDS: Final = frozenset({"CC0-1.0", "CC-PDDC", PD_MARK, PD_UNSPECIFIED, US_GOV_PD})
_RS_IDS: Final = frozenset({RS_NOC_US, NO_KNOWN_RESTRICTIONS})
_PLATFORM_FREE_IDS: Final = frozenset({PEXELS_LICENSE, PIXABAY_LICENSE})
# The licence itself may not ask for credit, but the API through which openfootage gets the files does.
_PLATFORM_CREDIT_IDS: Final = frozenset({COVERR_LICENSE, UNSPLASH_LICENSE})
_DOWNGRADE_CAVEATS: Final = frozenset({Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE})
# Credit (not commercial-use) is all these licences establish: commercial use and derivatives depend on the credited party.
_CREDIT_ONLY_IDS: Final = frozenset({GOV_HOSTED, NASA_MEDIA_GUIDELINES})
_NON_GOV_RE: Final = re.compile(r"\b(?:" + "|".join(re.escape(org) for org in NON_GOV_ORGS) + r")\b", re.IGNORECASE)
_CONTRACTOR_RE: Final = re.compile(r"\b(?:" + "|".join(re.escape(org) for org in CONTRACTOR_ORGS) + r")\b", re.IGNORECASE)
_TOKEN_SPLIT_RE: Final = re.compile(r"\s*(?:/|,|;|&|\band\b|\bfor\b)\s*", re.IGNORECASE)
_COPYRIGHT_RE: Final = re.compile(r"©|\(c\)\s*\d{4}|\bcopyright(?:ed)?\b", re.IGNORECASE)
# Explicit limits that need no copyright symbol. Specific phrases only: prose such as "with permission to land" is common.
_RESTRICTION_RE: Final = re.compile(
    r"\ball rights reserved\b|\b(?:not for|no|non)[ -]commercial use\b|\bpermission (?:is )?(?:required|needed)\b"
    r"|\bused (?:with|by) permission\b|\beditorial use\b",
    re.IGNORECASE,
)
_NEGATION_RE: Final = re.compile(r"\b(?:not|no|without|non)\b[^.©]{0,40}$", re.IGNORECASE)

_SHORT_NAMES: Final = {
    "CC0-1.0": "CC0 1.0",
    "CC-PDDC": "Public Domain Dedication",
    PD_MARK: "Public Domain Mark 1.0",
    PD_UNSPECIFIED: "public domain",
    US_GOV_PD: "public domain, US government work",
    GOV_HOSTED: "hosted by a US government agency, not confirmed as a US government work",
    NASA_MEDIA_GUIDELINES: "NASA media guidelines; not confirmed as a US government work",
    RS_NOC_US: "No Copyright - United States",
    NO_KNOWN_RESTRICTIONS: "no known restrictions on publication",
    PEXELS_LICENSE: "Pexels License",
    PIXABAY_LICENSE: "Pixabay Content License",
    UNSPLASH_LICENSE: "Unsplash License",
    COVERR_LICENSE: "Coverr License",
}
_FIXED_URLS: Final = {
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC-PDDC": "https://creativecommons.org/licenses/publicdomain/",
    PD_MARK: "https://creativecommons.org/publicdomain/mark/1.0/",
    RS_NOC_US: "https://rightsstatements.org/vocab/NoC-US/1.0/",
    PEXELS_LICENSE: "https://www.pexels.com/license/",
    PIXABAY_LICENSE: "https://pixabay.com/service/license-summary/",
    UNSPLASH_LICENSE: "https://unsplash.com/license",
    COVERR_LICENSE: "https://coverr.co/license",
}


def _cc_id(code: str, version: str, igo: bool) -> tuple[str, str]:
    suffix = "-IGO" if igo else ""
    return f"CC-{code.upper()}-{version}{suffix}", f"{version}{suffix}"


def from_cc_url(url: str) -> tuple[str, str | None] | None:
    """Map a Creative Commons license or public-domain tool URL to ``(id, version)``; ``None`` when unrecognised."""
    text = url.strip().lower()
    match = re.match(r"^https?://(?:www\.)?creativecommons\.org/([^?#]*)", text)
    if match is None:
        return None
    parts = [p for p in match.group(1).split("/") if p and p != "legalcode" and not p.startswith("deed")]
    if parts == ["licenses", "publicdomain"]:
        return "CC-PDDC", None
    # The malformed "licenses/publicdomain/zero/1.0" variant occurs in Internet Archive metadata.
    if parts in (["publicdomain", "zero", "1.0"], ["licenses", "publicdomain", "zero", "1.0"]):
        return "CC0-1.0", "1.0"
    if parts == ["publicdomain", "mark", "1.0"]:
        return PD_MARK, "1.0"
    if len(parts) >= 3 and parts[0] == "licenses" and parts[1] in _CC_CODES and parts[2] in _CC_VERSIONS:
        # Jurisdiction ports (".../3.0/de/") share the flags of the unported license, so they map to its id.
        return _cc_id(parts[1], parts[2], igo=parts[3:4] == ["igo"])
    return None


def from_commons_code(code: str) -> tuple[str, RightsBasis, str | None] | None:
    """Map a Wikimedia Commons ``License`` extmetadata code to ``(id, basis, version)``."""
    text = code.strip().lower()
    if text in ("cc-zero", "cc0"):
        return "CC0-1.0", RightsBasis.CC0, "1.0"
    if text in ("cc-pd-mark", "pdm"):
        return PD_MARK, RightsBasis.PD_MARK, "1.0"
    match = _COMMONS_CC_RE.match(text)
    if match is not None:
        cc_code, version, suffix = match.groups()
        if version not in _CC_VERSIONS:
            return None
        license_id, full_version = _cc_id(cc_code, version, igo=suffix == "igo")
        return license_id, RightsBasis.CC_LICENSE, full_version
    if text.startswith("pd-usgov"):
        return US_GOV_PD, RightsBasis.US_GOV_WORK, None
    if text.startswith(("pd-old", "pd-art", "pd-us-expired")):
        return PD_UNSPECIFIED, RightsBasis.PD_EXPIRED, None
    if text == "pd" or text.startswith("pd-"):
        return PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, None
    return None


def flags_for(license_id: str, basis: RightsBasis) -> tuple[bool | None, bool | None, bool | None, bool | None]:
    """Return ``(commercial_use, derivatives_allowed, attribution_required, share_alike)``; ``None`` means unknown."""
    if basis is RightsBasis.UNKNOWN:
        return None, None, None, None
    if license_id in _PD_FREE_IDS:
        return True, True, False, False
    if license_id in _RS_IDS:
        return True, True, None, None
    if license_id in _PLATFORM_FREE_IDS:
        return True, True, False, False
    if license_id in _PLATFORM_CREDIT_IDS:
        return True, True, True, False
    if license_id in _CREDIT_ONLY_IDS:
        return None, None, True, None
    match = _CC_ID_RE.match(license_id)
    if match is None:
        return None, None, None, None
    code = match.group(1)
    return "-NC" not in code, "-ND" not in code, True, "-SA" in code


def _canonical_url(license_id: str) -> str | None:
    if license_id in _FIXED_URLS:
        return _FIXED_URLS[license_id]
    match = _CC_ID_RE.match(license_id)
    if match is None:
        return None
    code, version, igo = match.groups()
    return f"https://creativecommons.org/licenses/{code.lower()}/{version}/" + ("igo/" if igo else "")


def _short_name(license_id: str) -> str:
    if license_id in _SHORT_NAMES:
        return _SHORT_NAMES[license_id]
    match = _CC_ID_RE.match(license_id)
    if match is None:
        return license_id
    code, version, igo = match.groups()
    return f"CC {code} {version}" + (" IGO" if igo else "")


def _is_known(license_id: str, basis: RightsBasis) -> bool:
    return flags_for(license_id, basis) != (None, None, None, None)


def attribution_text(
    license_id: str, basis: RightsBasis, url: str | None, short_name: str, parts: AttributionParts, *, downgraded: bool = False
) -> str:
    """Ready-made credit line: TASL for CC licenses, a courtesy credit for public domain, a warning for unknown.

    A downgraded public-domain claim (third-party or contractor material) never reads "public domain".
    """
    title = f'"{parts.title}"'
    is_cc = license_id.startswith("CC-") and license_id != "CC-PDDC"
    if not is_cc and (license_id == UNKNOWN or not _is_known(license_id, basis)):
        return f"{title} — {parts.source_name}, {parts.page_url} (license unknown; verify before use)"
    if downgraded and license_id in _PD_FREE_IDS:
        short_name = "rights unconfirmed: may contain third-party material; verify before use"
    if license_id == UNSPLASH_LICENSE:
        by = f" by {parts.author}" if parts.author else ""
        return f"{title} — photo{by} on Unsplash ({short_name}). Source: {parts.page_url}"
    if license_id == COVERR_LICENSE:
        return f"{title} — video by Coverr (https://coverr.co) ({short_name}). Source: {parts.page_url}"
    if is_cc:
        by = f" by {parts.author}" if parts.author else ""
        link = f" ({url})" if url else ""
        return f"{title}{by} is licensed under {short_name}{link}. Source: {parts.page_url}"
    author = parts.author or parts.source_name
    via = "" if author == parts.source_name else f", via {parts.source_name}"
    return f"{title} — courtesy {author}{via} ({short_name}). Source: {parts.page_url}"


def apply_caveat_downgrade(license: License) -> License:
    """Third-party or contractor material makes the commercial-use claim unknown and caps confidence at ``inferred``."""
    if not license.caveats & _DOWNGRADE_CAVEATS:
        return license
    confidence = license.confidence if Confidence.INFERRED.at_least(license.confidence) else Confidence.INFERRED
    return license.model_copy(update={"commercial_use": None, "confidence": confidence})


def credit_parties(credit: str) -> list[str]:
    """The parties of a shared credit, split on ``/ , ; &`` and the words "and"/"for"."""
    return [token for token in _TOKEN_SPLIT_RE.split(credit) if token]


def is_contractor(party: str) -> bool:
    return _CONTRACTOR_RE.fullmatch(party.strip()) is not None


def credit_caveats(credits: Iterable[str | None]) -> frozenset[Caveat]:
    """Classify credit tokens: curated non-government organisations and JPL/Caltech; every other token is the agency's."""
    caveats: set[Caveat] = set()
    for credit in credits:
        for token in _TOKEN_SPLIT_RE.split(credit or ""):
            if _NON_GOV_RE.search(token):
                caveats.add(Caveat.THIRD_PARTY_CONTENT)
            if _CONTRACTOR_RE.search(token):
                caveats.add(Caveat.CONTRACTOR_MADE)
    return frozenset(caveats)


def has_copyright_notice(text: str | None) -> bool:
    """A ``©`` / ``(c) <year>`` / "copyright" notice that is not negated ("not protected by copyright")."""
    if not text:
        return False
    return any(_NEGATION_RE.search(text[max(0, m.start() - 60) : m.start()]) is None for m in _COPYRIGHT_RE.finditer(text))


def has_restriction_notice(text: str | None) -> bool:
    """An explicit use limit: "all rights reserved", "not for commercial use", "permission required", "editorial use"."""
    return bool(text) and _RESTRICTION_RE.search(text or "") is not None


def is_restrictive(license_id: str, basis: RightsBasis) -> bool:
    """The licence itself forbids commercial use or derivatives (NC or ND)."""
    commercial, derivatives, _attribution, _share_alike = flags_for(license_id, basis)
    return commercial is False or derivatives is False


def _permissiveness(license: License) -> tuple[int, int, int]:
    return (
        0 if license.commercial_use is True else 1,
        0 if license.share_alike is False else 1,
        0 if license.attribution_required is False else 1,
    )


def most_permissive(candidates: Sequence[License]) -> tuple[License, tuple[License, ...]]:
    """Pick the primary license (commercial use first, then no share-alike, then no attribution); ties keep input order."""
    if not candidates:
        raise ValueError("most_permissive needs at least one candidate")
    ordered = sorted(candidates, key=_permissiveness)
    return ordered[0], tuple(ordered[1:])


def build_license(
    *,
    license_id: str,
    basis: RightsBasis,
    confidence: Confidence,
    parts: AttributionParts,
    url: str | None = None,
    version: str | None = None,
    caveats: Iterable[Caveat] = (),
    jurisdiction_note: str | None = None,
    source_statement: str | None = None,
    alternatives: Sequence[License] = (),
) -> License:
    caveat_set = frozenset(caveats)
    downgraded = bool(caveat_set & _DOWNGRADE_CAVEATS)
    if downgraded and license_id == US_GOV_PD:
        # Third-party or contractor material on a government site is not a US government work.
        license_id = GOV_HOSTED
        basis = RightsBasis.AGENCY_POLICY if basis is RightsBasis.US_GOV_WORK else basis
        if jurisdiction_note in (None, US_GOV_NOTE):
            jurisdiction_note = GOV_HOSTED_NOTE
    commercial, derivatives, attribution, share_alike = flags_for(license_id, basis)
    if url is None:
        url = _canonical_url(license_id)
    elif url.startswith("http://creativecommons.org/"):
        url = "https://" + url.removeprefix("http://")
    license = License(
        id=license_id,
        url=url,
        version=version,
        basis=basis,
        confidence=confidence,
        commercial_use=commercial,
        derivatives_allowed=derivatives,
        attribution_required=attribution,
        share_alike=share_alike,
        jurisdiction_note=jurisdiction_note,
        caveats=caveat_set,
        attribution_text=attribution_text(license_id, basis, url, _short_name(license_id), parts, downgraded=downgraded),
        source_statement=strip_html(source_statement, max_len=300) if source_statement else None,
    )
    license = apply_caveat_downgrade(license)
    if not alternatives:
        return license
    # Caveats describe the material, not one licence: every candidate carries them, so no alternative can undo a downgrade.
    flat = [license]
    for alt in alternatives:
        merged = alt.model_copy(update={"alternatives": (), "caveats": alt.caveats | caveat_set})
        flat.append(apply_caveat_downgrade(merged))
    primary, rest = most_permissive(flat)
    return primary.model_copy(update={"alternatives": rest})


def unknown_license(parts: AttributionParts, *, source_statement: str | None = None, caveats: Iterable[Caveat] = ()) -> License:
    return build_license(
        license_id=UNKNOWN,
        basis=RightsBasis.UNKNOWN,
        confidence=Confidence.UNKNOWN,
        parts=parts,
        caveats=caveats,
        source_statement=source_statement,
    )


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip_depth += 1
        elif tag in ("br", "p", "div", "li"):
            self.chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.chunks.append(data)


def strip_html(value: str, *, max_len: int | None = None) -> str:
    """Return the text content of an HTML fragment with entities decoded and whitespace collapsed."""
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    text = " ".join("".join(parser.chunks).split())
    if max_len is not None and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text
