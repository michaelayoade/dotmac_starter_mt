from dotmac_kernel.features import FeatureManifest
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec

feature = FeatureManifest(
    stays_on="the people everything else refers to",
    name="parties",
    # The pages show everybody, which the party module gives the right to see:
    # they are there only with it.
    links=[LinkRef("app.features.parties.link:module", ("parties", "party"))],
    job_package="app.features.parties",
    permissions=(
        PermissionSpec(
            code="parties.party.change",
            description="Add and change persons and companies.",
        ),
        PermissionSpec(
            code="parties.party.delete",
            description="Delete persons and companies.",
        ),
    ),
)
