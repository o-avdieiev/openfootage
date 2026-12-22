"""Review fixes: a downgraded licence never keeps public-domain semantics, and alternatives cannot undo a downgrade."""

import pytest

from openfootage import licenses as L
from openfootage.licenses import AttributionParts
from openfootage.models import Caveat, Confidence, RightsBasis

PARTS = AttributionParts(title="Mars", author="NASA/ESA", source_name="NASA", page_url="https://images.nasa.gov/details/x")


@pytest.mark.parametrize("caveat", [Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE])
def test_us_gov_pd_with_downgrade_caveat_switches_to_gov_hosted(caveat: Caveat) -> None:
    lic = L.build_license(
        license_id=L.US_GOV_PD,
        basis=RightsBasis.US_GOV_WORK,
        confidence=Confidence.COLLECTION_DEFAULT,
        parts=PARTS,
        caveats=[caveat],
        jurisdiction_note=L.US_GOV_NOTE,
    )
    assert lic.id == L.GOV_HOSTED
    assert lic.basis is RightsBasis.AGENCY_POLICY
    assert lic.jurisdiction_note == L.GOV_HOSTED_NOTE
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (None, None, True, None)
    assert lic.confidence is Confidence.INFERRED
    assert "public domain" not in lic.attribution_text.lower()


def test_nasa_media_guidelines_flags_and_text() -> None:
    lic = L.build_license(
        license_id=L.NASA_MEDIA_GUIDELINES,
        basis=RightsBasis.AGENCY_POLICY,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=PARTS,
        caveats=[Caveat.CONTRACTOR_MADE],
    )
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (None, None, True, None)
    assert "public domain" not in lic.attribution_text.lower()
    assert "NASA media guidelines" in lic.attribution_text
    assert lic.attribution_text.endswith(PARTS.page_url)


@pytest.mark.parametrize("license_id", ["CC0-1.0", L.PD_MARK, L.PD_UNSPECIFIED, "CC-PDDC"])
def test_downgraded_public_domain_claim_does_not_say_public_domain(license_id: str) -> None:
    lic = L.build_license(
        license_id=license_id,
        basis=RightsBasis.PD_UNSPECIFIED,
        confidence=Confidence.UPLOADER_ASSERTED,
        parts=PARTS,
        caveats=[Caveat.THIRD_PARTY_CONTENT],
    )
    assert lic.commercial_use is None
    assert "public domain" not in lic.attribution_text.lower()
    assert "verify before use" in lic.attribution_text


def test_alternative_cannot_drop_caveats_or_undo_downgrade() -> None:
    alternative = L.build_license(
        license_id="CC-BY-4.0", basis=RightsBasis.CC_LICENSE, confidence=Confidence.EXPLICIT_PER_ITEM, parts=PARTS
    )
    lic = L.build_license(
        license_id="CC-BY-NC-4.0",
        basis=RightsBasis.CC_LICENSE,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=PARTS,
        caveats=[Caveat.THIRD_PARTY_CONTENT],
        alternatives=[alternative],
    )
    assert lic.commercial_use is None
    assert Caveat.THIRD_PARTY_CONTENT in lic.caveats
    assert lic.confidence is Confidence.INFERRED
    assert all(Caveat.THIRD_PARTY_CONTENT in alt.caveats and alt.commercial_use is not True for alt in lic.alternatives)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Copyright SpaceX", True),
        ("© 2019 ESA", True),
        ("(c) 2001 Getty Images", True),
        ("Copyright 1962 Encyclopaedia Britannica Films", True),
        ("Copyrighted material", True),
        ("NASA material is not protected by copyright unless noted.", False),
        ("Not subject to copyright in the USA.", False),
        ("No known copyright restrictions", False),
        ("Public Domain", False),
        ("", False),
        (None, False),
    ],
)
def test_copyright_notice(text: str | None, expected: bool) -> None:
    assert L.has_copyright_notice(text) is expected


@pytest.mark.parametrize(
    ("credits", "expected"),
    [
        (["NASA/Bill Ingalls"], set()),
        (["ESA / NASA"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Lockheed Martin for NASA"], {Caveat.THIRD_PARTY_CONTENT}),
        (["NASA, SpaceX"], {Caveat.THIRD_PARTY_CONTENT}),
        (["NASA/JPL-Caltech"], {Caveat.CONTRACTOR_MADE}),
        (["ULA"], {Caveat.THIRD_PARTY_CONTENT}),
        (["United Launch Alliance"], {Caveat.THIRD_PARTY_CONTENT}),
        (["NASA/STScI"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Rocket Lab"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Intuitive Machines"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Firefly Aerospace"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Astrobotic"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Bigelow Aerospace"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Virgin Galactic"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Ball Aerospace"], {Caveat.THIRD_PARTY_CONTENT}),
    ],
)
def test_shared_credit_caveats(credits: list[str], expected: set[Caveat]) -> None:
    assert L.credit_caveats(credits) == expected


def test_gov_hosted_keeps_a_provider_specific_note() -> None:
    lic = L.build_license(
        license_id=L.US_GOV_PD,
        basis=RightsBasis.US_GOV_WORK,
        confidence=Confidence.COLLECTION_DEFAULT,
        parts=PARTS,
        caveats=[Caveat.THIRD_PARTY_CONTENT],
        jurisdiction_note="Custom note.",
    )
    assert lic.id == L.GOV_HOSTED
    assert lic.jurisdiction_note == "Custom note."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("All rights reserved.", True),
        ("Not for commercial use", True),
        ("Permission is required", True),
        ("Used with permission.", True),
        ("Editorial use only", True),
        ("NASA/Bill Ingalls", False),
        ("The crew asked for permission to land.", False),
        ("", False),
        (None, False),
    ],
)
def test_restriction_notice(text: str | None, expected: bool) -> None:
    assert L.has_restriction_notice(text) is expected
