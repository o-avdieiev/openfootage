import json
from pathlib import Path

import pytest

from openfootage import licenses as L
from openfootage.licenses import AttributionParts
from openfootage.models import Caveat, Confidence, License, RightsBasis

GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "common"
PARTS = AttributionParts(title="Moon Walk", author="Jane Doe", source_name="Example Archive", page_url="https://example.org/moon")
NO_AUTHOR = AttributionParts(title="Moon Walk", author=None, source_name="Example Archive", page_url="https://example.org/moon")


# --- from_cc_url -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://creativecommons.org/licenses/by/4.0/", ("CC-BY-4.0", "4.0")),
        ("http://creativecommons.org/licenses/by/4.0", ("CC-BY-4.0", "4.0")),
        ("https://creativecommons.org/licenses/by-sa/3.0/", ("CC-BY-SA-3.0", "3.0")),
        ("https://creativecommons.org/licenses/by-nc/2.0/", ("CC-BY-NC-2.0", "2.0")),
        ("http://creativecommons.org/licenses/by-nc-sa/4.0/", ("CC-BY-NC-SA-4.0", "4.0")),
        ("https://creativecommons.org/licenses/by-nd/4.0/", ("CC-BY-ND-4.0", "4.0")),
        ("https://creativecommons.org/licenses/by-nc-nd/3.0/", ("CC-BY-NC-ND-3.0", "3.0")),
        ("https://creativecommons.org/licenses/by/2.5/", ("CC-BY-2.5", "2.5")),
        ("https://creativecommons.org/licenses/by-sa/4.0/legalcode", ("CC-BY-SA-4.0", "4.0")),
        ("https://creativecommons.org/licenses/by-sa/4.0/deed.en", ("CC-BY-SA-4.0", "4.0")),
        ("HTTPS://www.CreativeCommons.org/licenses/BY/4.0/", ("CC-BY-4.0", "4.0")),
        ("https://creativecommons.org/licenses/by-sa/3.0/de/", ("CC-BY-SA-3.0", "3.0")),
        ("https://creativecommons.org/licenses/by/3.0/igo/", ("CC-BY-3.0-IGO", "3.0-IGO")),
        ("https://creativecommons.org/licenses/by-sa/3.0/igo", ("CC-BY-SA-3.0-IGO", "3.0-IGO")),
        ("http://creativecommons.org/licenses/publicdomain/", ("CC-PDDC", None)),
        ("https://creativecommons.org/licenses/publicdomain", ("CC-PDDC", None)),
        ("http://creativecommons.org/publicdomain/zero/1.0/", ("CC0-1.0", "1.0")),
        ("https://creativecommons.org/publicdomain/zero/1.0", ("CC0-1.0", "1.0")),
        ("http://creativecommons.org/licenses/publicdomain/zero/1.0/", ("CC0-1.0", "1.0")),
        ("https://creativecommons.org/publicdomain/mark/1.0/", (L.PD_MARK, "1.0")),
        ("  https://creativecommons.org/licenses/by/4.0/?ref=x#y  ", ("CC-BY-4.0", "4.0")),
    ],
)
def test_from_cc_url_known(url: str, expected: tuple[str, str | None]) -> None:
    assert L.from_cc_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/licenses/by/4.0/",
        "https://creativecommons.org/",
        "https://creativecommons.org/licenses/",
        "https://creativecommons.org/licenses/by/",
        "https://creativecommons.org/licenses/by/9.9/",
        "https://creativecommons.org/licenses/sampling/1.0/",
        "https://creativecommons.org/publicdomain/zero/2.0/",
        "https://creativecommons.org/publicdomain/mark/",
        "https://creativecommons.org/publicdomain/other/1.0/",
        "ftp://creativecommons.org/licenses/by/4.0/",
        "",
    ],
)
def test_from_cc_url_unknown(url: str) -> None:
    assert L.from_cc_url(url) is None


# --- from_commons_code -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("cc-by-sa-3.0", ("CC-BY-SA-3.0", RightsBasis.CC_LICENSE, "3.0")),
        ("cc-by-4.0", ("CC-BY-4.0", RightsBasis.CC_LICENSE, "4.0")),
        ("CC-BY-SA-4.0", ("CC-BY-SA-4.0", RightsBasis.CC_LICENSE, "4.0")),
        ("cc-by-nc-sa-2.0", ("CC-BY-NC-SA-2.0", RightsBasis.CC_LICENSE, "2.0")),
        ("cc-by-sa-3.0-de", ("CC-BY-SA-3.0", RightsBasis.CC_LICENSE, "3.0")),
        ("cc-by-sa-3.0-migrated", ("CC-BY-SA-3.0", RightsBasis.CC_LICENSE, "3.0")),
        ("cc-by-3.0-igo", ("CC-BY-3.0-IGO", RightsBasis.CC_LICENSE, "3.0-IGO")),
        ("cc-zero", ("CC0-1.0", RightsBasis.CC0, "1.0")),
        ("cc0", ("CC0-1.0", RightsBasis.CC0, "1.0")),
        ("cc-pd-mark", (L.PD_MARK, RightsBasis.PD_MARK, "1.0")),
        ("pdm", (L.PD_MARK, RightsBasis.PD_MARK, "1.0")),
        ("pd-usgov-nasa", (L.US_GOV_PD, RightsBasis.US_GOV_WORK, None)),
        ("pd-usgov", (L.US_GOV_PD, RightsBasis.US_GOV_WORK, None)),
        ("pd-old-70", (L.PD_UNSPECIFIED, RightsBasis.PD_EXPIRED, None)),
        ("pd-art", (L.PD_UNSPECIFIED, RightsBasis.PD_EXPIRED, None)),
        ("pd-us-expired", (L.PD_UNSPECIFIED, RightsBasis.PD_EXPIRED, None)),
        ("pd", (L.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, None)),
        ("pd-self", (L.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, None)),
    ],
)
def test_from_commons_code_known(code: str, expected: tuple[str, RightsBasis, str | None]) -> None:
    assert L.from_commons_code(code) == expected


@pytest.mark.parametrize("code", ["", "gfdl", "cc-by-sa", "cc-by-9.9", "copyrighted", "fal", "cc-sampling-1.0"])
def test_from_commons_code_unknown(code: str) -> None:
    assert L.from_commons_code(code) is None


# --- flags_for ---------------------------------------------------------------------------------------------------

T, F, N = True, False, None


@pytest.mark.parametrize(
    ("license_id", "basis", "flags"),
    [
        ("CC-BY-4.0", RightsBasis.CC_LICENSE, (T, T, T, F)),
        ("CC-BY-3.0-IGO", RightsBasis.CC_LICENSE, (T, T, T, F)),
        ("CC-BY-SA-3.0", RightsBasis.CC_LICENSE, (T, T, T, T)),
        ("CC-BY-NC-4.0", RightsBasis.CC_LICENSE, (F, T, T, F)),
        ("CC-BY-NC-SA-4.0", RightsBasis.CC_LICENSE, (F, T, T, T)),
        ("CC-BY-ND-4.0", RightsBasis.CC_LICENSE, (T, F, T, F)),
        ("CC-BY-NC-ND-4.0", RightsBasis.CC_LICENSE, (F, F, T, F)),
        ("CC0-1.0", RightsBasis.CC0, (T, T, F, F)),
        ("CC-PDDC", RightsBasis.PD_UNSPECIFIED, (T, T, F, F)),
        (L.PD_MARK, RightsBasis.PD_MARK, (T, T, F, F)),
        (L.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, (T, T, F, F)),
        (L.PD_UNSPECIFIED, RightsBasis.PD_EXPIRED, (T, T, F, F)),
        (L.US_GOV_PD, RightsBasis.US_GOV_WORK, (T, T, F, F)),
        (L.US_GOV_PD, RightsBasis.AGENCY_POLICY, (T, T, F, F)),
        (L.RS_NOC_US, RightsBasis.RIGHTSSTATEMENTS, (T, T, N, N)),
        (L.NO_KNOWN_RESTRICTIONS, RightsBasis.RIGHTSSTATEMENTS, (T, T, N, N)),
        (L.UNKNOWN, RightsBasis.UNKNOWN, (N, N, N, N)),
        ("GFDL-1.3", RightsBasis.UPLOADER_ASSERTED, (N, N, N, N)),
        ("CC-BY-4.0", RightsBasis.UNKNOWN, (N, N, N, N)),
    ],
)
def test_flags_for_table(license_id: str, basis: RightsBasis, flags: tuple[bool | None, ...]) -> None:
    assert L.flags_for(license_id, basis) == flags


# --- build_license and downgrade ---------------------------------------------------------------------------------


def test_build_license_cc_by_sa_with_author() -> None:
    lic = L.build_license(
        license_id="CC-BY-SA-3.0", version="3.0", basis=RightsBasis.CC_LICENSE, confidence=Confidence.EXPLICIT_PER_ITEM, parts=PARTS
    )
    assert lic.url == "https://creativecommons.org/licenses/by-sa/3.0/"
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (T, T, T, T)
    assert lic.attribution_text == (
        '"Moon Walk" by Jane Doe is licensed under CC BY-SA 3.0 (https://creativecommons.org/licenses/by-sa/3.0/). '
        "Source: https://example.org/moon"
    )


def test_build_license_cc_without_author_and_igo() -> None:
    lic = L.build_license(
        license_id="CC-BY-3.0-IGO",
        version="3.0-IGO",
        basis=RightsBasis.CC_LICENSE,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=NO_AUTHOR,
    )
    assert lic.url == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert lic.attribution_text == (
        '"Moon Walk" is licensed under CC BY 3.0 IGO (https://creativecommons.org/licenses/by/3.0/igo/). Source: https://example.org/moon'
    )


def test_build_license_cc_unknown_version_has_no_url() -> None:
    lic = L.build_license(license_id="CC-BY-4.0", basis=RightsBasis.CC_LICENSE, confidence=Confidence.INFERRED, parts=PARTS, url=None)
    assert lic.url == "https://creativecommons.org/licenses/by/4.0/"
    odd = L.build_license(license_id="CC-BY-SA", basis=RightsBasis.CC_LICENSE, confidence=Confidence.INFERRED, parts=PARTS)
    assert odd.url is None
    assert odd.commercial_use is None
    assert odd.attribution_text == '"Moon Walk" by Jane Doe is licensed under CC-BY-SA. Source: https://example.org/moon'


def test_build_license_upgrades_http_url() -> None:
    lic = L.build_license(
        license_id="CC0-1.0",
        basis=RightsBasis.CC0,
        confidence=Confidence.UPLOADER_ASSERTED,
        parts=PARTS,
        url="http://creativecommons.org/publicdomain/zero/1.0/",
        version="1.0",
    )
    assert lic.url == "https://creativecommons.org/publicdomain/zero/1.0/"
    other = L.build_license(
        license_id="GFDL-1.3", basis=RightsBasis.UPLOADER_ASSERTED, confidence=Confidence.INFERRED, parts=PARTS, url="http://x.example/l"
    )
    assert other.url == "http://x.example/l"


def test_courtesy_text_for_us_gov_and_pd() -> None:
    gov = L.build_license(
        license_id=L.US_GOV_PD,
        basis=RightsBasis.US_GOV_WORK,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=AttributionParts(
            title="Launch", author="NASA/Bill Ingalls", source_name="NASA", page_url="https://images.nasa.gov/details/x"
        ),
        jurisdiction_note=L.US_GOV_NOTE,
    )
    assert gov.attribution_required is False
    assert gov.jurisdiction_note == L.US_GOV_NOTE
    assert gov.url is None
    assert (
        gov.attribution_text
        == '"Launch" — courtesy NASA/Bill Ingalls, via NASA (public domain, US government work). Source: https://images.nasa.gov/details/x'
    )
    same = L.build_license(
        license_id=L.US_GOV_PD,
        basis=RightsBasis.US_GOV_WORK,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=AttributionParts(title="Launch", author="NASA", source_name="NASA", page_url="https://n.example/x"),
    )
    assert same.attribution_text == '"Launch" — courtesy NASA (public domain, US government work). Source: https://n.example/x'
    pd = L.build_license(license_id=L.PD_UNSPECIFIED, basis=RightsBasis.PD_UNSPECIFIED, confidence=Confidence.INFERRED, parts=NO_AUTHOR)
    assert pd.attribution_text == '"Moon Walk" — courtesy Example Archive (public domain). Source: https://example.org/moon'
    mark = L.build_license(license_id=L.PD_MARK, version="1.0", basis=RightsBasis.PD_MARK, confidence=Confidence.INFERRED, parts=PARTS)
    assert mark.url == "https://creativecommons.org/publicdomain/mark/1.0/"
    assert "Public Domain Mark 1.0" in mark.attribution_text
    pddc = L.build_license(license_id="CC-PDDC", basis=RightsBasis.PD_UNSPECIFIED, confidence=Confidence.INFERRED, parts=PARTS)
    assert pddc.url == "https://creativecommons.org/licenses/publicdomain/"
    assert "Public Domain Dedication" in pddc.attribution_text
    for lid, words in ((L.RS_NOC_US, "No Copyright - United States"), (L.NO_KNOWN_RESTRICTIONS, "no known restrictions")):
        rs = L.build_license(license_id=lid, basis=RightsBasis.RIGHTSSTATEMENTS, confidence=Confidence.INFERRED, parts=PARTS)
        assert words in rs.attribution_text
        assert rs.attribution_required is None


def test_unknown_license_text_and_flags() -> None:
    lic = L.unknown_license(PARTS, source_statement="<b>All rights</b> reserved", caveats=[Caveat.MUSIC_RIGHTS])
    assert lic.id == L.UNKNOWN
    assert lic.basis is RightsBasis.UNKNOWN
    assert lic.confidence is Confidence.UNKNOWN
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (N, N, N, N)
    assert lic.source_statement == "All rights reserved"
    assert lic.caveats == frozenset({Caveat.MUSIC_RIGHTS})
    assert lic.attribution_text == '"Moon Walk" — Example Archive, https://example.org/moon (license unknown; verify before use)'
    via_build = L.build_license(license_id="GFDL-1.3", basis=RightsBasis.UNKNOWN, confidence=Confidence.UNKNOWN, parts=PARTS)
    assert "license unknown" in via_build.attribution_text
    unrecognised = L.build_license(license_id="GFDL-1.3", basis=RightsBasis.UPLOADER_ASSERTED, confidence=Confidence.INFERRED, parts=PARTS)
    assert "license unknown" in unrecognised.attribution_text


@pytest.mark.parametrize("caveat", [Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE])
def test_downgrade_on_third_party_and_contractor(caveat: Caveat) -> None:
    lic = L.build_license(
        license_id=L.US_GOV_PD, basis=RightsBasis.US_GOV_WORK, confidence=Confidence.SOURCE_DEFAULT, parts=PARTS, caveats=[caveat]
    )
    assert lic.commercial_use is None
    assert lic.confidence is Confidence.INFERRED
    # Not a US government work any more: only the credit requirement is known.
    assert lic.id == L.GOV_HOSTED
    assert lic.derivatives_allowed is None
    assert lic.attribution_required is True
    assert lic.share_alike is None


def test_downgrade_keeps_lower_confidence() -> None:
    lic = L.build_license(
        license_id=L.US_GOV_PD, basis=RightsBasis.US_GOV_WORK, confidence=Confidence.UNKNOWN, parts=PARTS, caveats=[Caveat.CONTRACTOR_MADE]
    )
    assert lic.confidence is Confidence.UNKNOWN


@pytest.mark.parametrize("caveat", [Caveat.TRADEMARK_INSIGNIA, Caveat.MUSIC_RIGHTS, Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS])
def test_no_downgrade_for_other_caveats(caveat: Caveat) -> None:
    lic = L.build_license(
        license_id=L.US_GOV_PD, basis=RightsBasis.US_GOV_WORK, confidence=Confidence.SOURCE_DEFAULT, parts=PARTS, caveats=[caveat]
    )
    assert lic.commercial_use is True
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert lic.caveats == frozenset({caveat})


def test_apply_caveat_downgrade_is_idempotent() -> None:
    lic = L.unknown_license(PARTS)
    assert L.apply_caveat_downgrade(lic) == lic


def test_source_statement_is_stripped_and_truncated() -> None:
    lic = L.build_license(
        license_id="CC0-1.0",
        basis=RightsBasis.CC0,
        confidence=Confidence.INFERRED,
        parts=PARTS,
        source_statement="<p>" + "x" * 400 + "</p>",
    )
    assert lic.source_statement is not None
    assert len(lic.source_statement) == 300
    assert lic.source_statement.endswith("…")


# --- most_permissive and alternatives ----------------------------------------------------------------------------


def _lic(license_id: str, basis: RightsBasis = RightsBasis.CC_LICENSE) -> License:
    return L.build_license(license_id=license_id, basis=basis, confidence=Confidence.EXPLICIT_PER_ITEM, parts=PARTS)


def test_most_permissive_single_candidate() -> None:
    only = _lic("CC-BY-SA-4.0")
    assert L.most_permissive([only]) == (only, ())


def test_most_permissive_empty_raises() -> None:
    with pytest.raises(ValueError, match="at least one"):
        L.most_permissive([])


def test_most_permissive_ordering() -> None:
    nc, sa, by, cc0 = _lic("CC-BY-NC-4.0"), _lic("CC-BY-SA-4.0"), _lic("CC-BY-4.0"), _lic("CC0-1.0", RightsBasis.CC0)
    primary, rest = L.most_permissive([nc, sa, by, cc0])
    assert primary == cc0
    assert rest == (by, sa, nc)
    unknown = L.unknown_license(PARTS)
    assert L.most_permissive([unknown, nc])[0] == nc


def test_most_permissive_ties_keep_input_order() -> None:
    a, b = _lic("CC-BY-4.0"), _lic("CC-BY-3.0")
    assert L.most_permissive([a, b]) == (a, (b,))
    assert L.most_permissive([b, a]) == (b, (a,))


def test_build_license_selects_primary_among_alternatives() -> None:
    gfdl_like = _lic("CC-BY-SA-3.0")
    lic = L.build_license(
        license_id="CC-BY-NC-4.0",
        basis=RightsBasis.CC_LICENSE,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=PARTS,
        alternatives=[gfdl_like],
    )
    assert lic.id == "CC-BY-SA-3.0"
    assert [alt.id for alt in lic.alternatives] == ["CC-BY-NC-4.0"]
    assert all(alt.alternatives == () for alt in lic.alternatives)


# --- strip_html --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('<a href="//commons.wikimedia.org/wiki/User:Foo" title="User:Foo">Foo</a>', "Foo"),
        ('<bdi><a href="https://www.wikidata.org/wiki/Q23548">NASA</a></bdi>', "NASA"),
        ("NASA/JPL-Caltech &amp; ESA &#8211; &quot;team&quot;", 'NASA/JPL-Caltech & ESA \u2013 "team"'),
        ("  line one\n\n<br/>  line\ttwo  ", "line one line two"),
        ("<span>Ann</span><span>Bob</span>", "AnnBob"),
        ("<script>alert(1)</script>Text<style>p{}</style>", "Text"),
        ("plain", "plain"),
        ("", ""),
    ],
)
def test_strip_html(raw: str, expected: str) -> None:
    assert L.strip_html(raw) == expected


def test_strip_html_truncation() -> None:
    assert L.strip_html("<b>abcdef</b>", max_len=4) == "abc…"
    assert L.strip_html("abcd", max_len=4) == "abcd"


# --- cross-source goldens ----------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert len(_golden_cases()) >= 4


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_common_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    given = case["input"]
    parts = AttributionParts(**given.pop("parts"))
    alternatives = [
        L.build_license(
            license_id=alt["license_id"],
            basis=RightsBasis(alt["basis"]),
            confidence=Confidence(alt["confidence"]),
            version=alt.get("version"),
            parts=parts,
        )
        for alt in given.pop("alternatives", [])
    ]
    lic = L.build_license(
        license_id=given.pop("license_id"),
        basis=RightsBasis(given.pop("basis")),
        confidence=Confidence(given.pop("confidence")),
        parts=parts,
        caveats=[Caveat(c) for c in given.pop("caveats", [])],
        alternatives=alternatives,
        **given,
    )
    assert lic == License.model_validate_json(json.dumps(case["expected"]))


# --- v0.2: platform licences (stock sites) -------------------------------------------------------------------------

PLATFORM_CASES = [
    (L.PEXELS_LICENSE, "https://www.pexels.com/license/", "Pexels License", "Pexels"),
    (L.PIXABAY_LICENSE, "https://pixabay.com/service/license-summary/", "Pixabay Content License", "Pixabay"),
]


def test_platform_license_ids_and_basis() -> None:
    assert L.PEXELS_LICENSE == "LicenseRef-openfootage-pexels-license"
    assert L.PIXABAY_LICENSE == "LicenseRef-openfootage-pixabay-content-license"
    assert RightsBasis.PLATFORM_LICENSE.value == "platform-license"


@pytest.mark.parametrize(("license_id", "url", "short", "site"), PLATFORM_CASES)
def test_platform_license_flags_url_and_courtesy_text(license_id: str, url: str, short: str, site: str) -> None:
    assert L.flags_for(license_id, RightsBasis.PLATFORM_LICENSE) == (True, True, False, False)
    assert L.flags_for(license_id, RightsBasis.UNKNOWN) == (None, None, None, None)
    assert L._canonical_url(license_id) == url
    assert not L.is_restrictive(license_id, RightsBasis.PLATFORM_LICENSE)
    parts = AttributionParts(title="Ocean waves", author="Jane Doe", source_name=site, page_url="https://example.org/v/1")
    text = L.attribution_text(license_id, RightsBasis.PLATFORM_LICENSE, url, short, parts)
    assert text == f'"Ocean waves" — courtesy Jane Doe, via {site} ({short}). Source: https://example.org/v/1'
    lic = L.build_license(license_id=license_id, basis=RightsBasis.PLATFORM_LICENSE, confidence=Confidence.SOURCE_DEFAULT, parts=parts)
    assert lic.url == url
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (True, True, False, False)
    assert lic.attribution_text == text


@pytest.mark.parametrize(("license_id", "url", "short", "site"), PLATFORM_CASES)
def test_platform_license_without_user_credits_the_site(license_id: str, url: str, short: str, site: str) -> None:
    parts = AttributionParts(title="Clip", author=None, source_name=site, page_url="https://example.org/v/2")
    lic = L.build_license(license_id=license_id, basis=RightsBasis.PLATFORM_LICENSE, confidence=Confidence.SOURCE_DEFAULT, parts=parts)
    assert lic.attribution_text == f'"Clip" — courtesy {site} ({short}). Source: https://example.org/v/2'


@pytest.mark.parametrize(("license_id", "url", "short", "site"), PLATFORM_CASES)
def test_platform_license_downgraded_by_third_party_caveat(license_id: str, url: str, short: str, site: str) -> None:
    parts = AttributionParts(title="Clip", author="X", source_name=site, page_url="https://example.org/v/3")
    lic = L.build_license(
        license_id=license_id,
        basis=RightsBasis.PLATFORM_LICENSE,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=parts,
        caveats={Caveat.THIRD_PARTY_CONTENT},
    )
    assert lic.commercial_use is None
    assert lic.confidence is Confidence.INFERRED


# --- v0.3: Unsplash and Coverr, the AI-generated disclosure ----------------------------------------------------------


def test_v03_platform_license_ids() -> None:
    assert L.UNSPLASH_LICENSE == "LicenseRef-openfootage-unsplash-license"
    assert L.COVERR_LICENSE == "LicenseRef-openfootage-coverr-license"
    assert L._canonical_url(L.UNSPLASH_LICENSE) == "https://unsplash.com/license"
    assert L._canonical_url(L.COVERR_LICENSE) == "https://coverr.co/license"


def test_unsplash_license_flags_and_attribution() -> None:
    assert L.flags_for(L.UNSPLASH_LICENSE, RightsBasis.PLATFORM_LICENSE) == (True, True, False, False)
    parts = AttributionParts(title="Desert road", author="Jane Doe", source_name="Unsplash", page_url="https://unsplash.com/photos/abc")
    lic = L.build_license(
        license_id=L.UNSPLASH_LICENSE, basis=RightsBasis.PLATFORM_LICENSE, confidence=Confidence.SOURCE_DEFAULT, parts=parts
    )
    assert lic.url == "https://unsplash.com/license"
    assert (
        lic.attribution_text == '"Desert road" — photo by Jane Doe on Unsplash (Unsplash License). Source: https://unsplash.com/photos/abc'
    )
    anonymous = L.build_license(
        license_id=L.UNSPLASH_LICENSE,
        basis=RightsBasis.PLATFORM_LICENSE,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=AttributionParts(title="Road", author=None, source_name="Unsplash", page_url="https://unsplash.com/photos/x"),
    )
    assert anonymous.attribution_text == '"Road" — photo on Unsplash (Unsplash License). Source: https://unsplash.com/photos/x'


def test_coverr_license_requires_attribution() -> None:
    assert L.flags_for(L.COVERR_LICENSE, RightsBasis.PLATFORM_LICENSE) == (True, True, True, False)
    parts = AttributionParts(title="City night", author="Someone", source_name="Coverr", page_url="https://coverr.co/videos/city")
    lic = L.build_license(
        license_id=L.COVERR_LICENSE, basis=RightsBasis.PLATFORM_LICENSE, confidence=Confidence.SOURCE_DEFAULT, parts=parts
    )
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (True, True, True, False)
    assert (
        lic.attribution_text == '"City night" — video by Coverr (https://coverr.co) (Coverr License). Source: https://coverr.co/videos/city'
    )


def test_ai_generated_caveat_is_a_disclosure_not_a_downgrade() -> None:
    lic = L.build_license(
        license_id=L.PIXABAY_LICENSE,
        basis=RightsBasis.PLATFORM_LICENSE,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=PARTS,
        caveats=[Caveat.AI_GENERATED],
    )
    assert Caveat.AI_GENERATED.value == "ai_generated"
    assert lic.commercial_use is True
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert lic.caveats == frozenset({Caveat.AI_GENERATED})
