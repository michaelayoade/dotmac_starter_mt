"""Which assets are written off: in use always, else each state's own switch."""

from uuid import uuid4

from dotmac_assets import books, settings


def test_standing_assets_are_written_off_unless_switched_off(monkeypatch):
    said = {}
    monkeypatch.setattr(
        books,
        "resolve",
        lambda db, spec, *, tenant_id: said.get(spec.key, spec.default),
    )
    assert books.written_off_states(None, uuid4()) == {
        "in_service",
        "in_store",
        "faulty",
        "under_repair",
        "out_of_service",
    }
    said[settings.WRITE_OFF_FAULTY.key] = False
    said[settings.WRITE_OFF_OUT_OF_SERVICE.key] = False
    assert books.written_off_states(None, uuid4()) == {
        "in_service",
        "in_store",
        "under_repair",
    }
