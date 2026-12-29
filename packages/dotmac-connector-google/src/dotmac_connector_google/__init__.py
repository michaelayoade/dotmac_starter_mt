"""Public surface for the Google connectors."""

from dotmac_connector_google.ads import ADS, ADS_MANIFEST
from dotmac_connector_google.business import BUSINESS, BUSINESS_MANIFEST

__version__ = "0.1.0a1"

__all__ = ["ADS", "ADS_MANIFEST", "BUSINESS", "BUSINESS_MANIFEST", "__version__"]
