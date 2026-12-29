"""A person's extra field values need the party module (`D-2050`): the four
routes are a link's, so an application without that module starts. Rights are
as they were."""

from dotmac_kernel.modules import ModuleManifest, ModuleRegistry

from app.features.custom_fields.feature import feature
from app.features.custom_fields.link import module as link
from app.features.parties.feature import feature as parties

_PEOPLE = {
    ("/custom-fields/{entity_type}/{entity_id}/values", "GET"),
    ("/custom-fields/{entity_type}/{entity_id}/values", "PUT"),
    ("/admin/custom-fields/party/{party_id}/values-panel", "GET"),
    ("/admin/custom-fields/party/{party_id}/values-panel", "POST"),
}


def _routes(routers) -> set[tuple[str, str]]:
    return {(r.path, m) for router in routers for r in router.routes for m in r.methods}


def _codes(*listed: ModuleManifest) -> set[str]:
    return {m.code for m in ModuleRegistry._with_links(list(listed))}


def test_the_persons_routes_are_the_links_alone() -> None:
    assert _routes((*link.api_routers, *link.web_routers)) == _PEOPLE
    assert not _routes((*feature.routers, *feature.web_routers)) & _PEOPLE


def test_the_link_is_there_only_with_the_party_module() -> None:
    own, people = (ModuleManifest.from_feature(f) for f in (feature, parties))
    party = ModuleManifest(code="party", version="1")
    assert link.code not in _codes(own, people)
    assert link.code in _codes(own, people, party)
