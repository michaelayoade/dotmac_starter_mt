# dotmac-connector-map-tiles

Map background tiles (`map.tiles.v1`). On the connections page: the supplier,
style, credit line, the application's own https address and, for MapTiler and
Mapbox, a key the supplier has restricted to that address. Stadia needs no key:
the domain is registered with them. The browser fetches the tiles itself; the
application neither passes them on nor stores them, and holds no secret.

The hosts are fixed. The connection's test asks for one tile as a browser on
the given address would.

## Sources, read on 2026-12-26

| Supplier | Address form | Passing through an own server, storing |
|---|---|---|
| MapTiler | `docs.maptiler.com/cloud/api/maps/`: `/maps/{mapId}/256/{z}/{x}/{y}.png?key=`; key restricted by allowed origins (`docs.maptiler.com/guides/maps-apis/maps-platform/how-to-protect-your-map-key/`) | `maptiler.com/terms/cloud/` 6.1: end users request MapTiler directly; a proxy only with their approval and fees. 7.2: no server-side cache |
| Mapbox | `docs.mapbox.com/api/maps/static-tiles/`: `/styles/v1/{username}/{style_id}/tiles/256/{z}/{x}/{y}?access_token=`; URL-restricted public token (`docs.mapbox.com/accounts/guides/tokens/`) | `mapbox.com/legal/tos` says nothing on it; the Product Terms are a PDF that was NOT read. Treated as not allowed |
| Stadia | `docs.stadiamaps.com/raster/`: `/tiles/<style>/{z}/{x}/{y}.png`; domain sign-in by Origin/Referer (`docs.stadiamaps.com/authentication/`) | `stadiamaps.com/terms-of-service/` 8: proxying or caching "in any way" is prohibited |

Thunderforest was dropped: `thunderforest.com/terms/` forbids "caching proxies
or other redistribution methods", and no way to restrict a key was found, so it
could only work by giving the browser an unrestricted key.

A map with 512 pixel tiles or retina tiles is not offered.
