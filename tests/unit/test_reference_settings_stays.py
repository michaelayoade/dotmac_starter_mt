"""Reference settings holds the only page of the settings of sign-in and of extra
fields, so an installation can't switch it off (`D-2051`)."""

from dotmac_kernel import module_choice

from app import reference_settings


def test_reference_settings_cannot_be_switched_off() -> None:
    listed = (reference_settings.module,)
    assert module_choice.usable_off(listed, {reference_settings.OWNER}) == frozenset()
