"""Read another Dotmac application's change list through the integrator."""

from dotmac_connector_app_feed.client import (
    KEY_BINDING,
    FeedError,
    FeedNeedsPerson,
    FeedSourceUnfinished,
    FeedStop,
    FeedTryAgain,
)
from dotmac_connector_app_feed.plugin import (
    CAPABILITY,
    DELETED_EVENT,
    FILE_CAPABILITY,
    MANIFEST,
    PLUGIN,
    RECORD_EVENT,
    AppFeedPlugin,
)

__version__ = "0.1.0a2"

__all__ = [
    "CAPABILITY",
    "DELETED_EVENT",
    "FILE_CAPABILITY",
    "KEY_BINDING",
    "MANIFEST",
    "PLUGIN",
    "RECORD_EVENT",
    "AppFeedPlugin",
    "FeedError",
    "FeedNeedsPerson",
    "FeedSourceUnfinished",
    "FeedStop",
    "FeedTryAgain",
]
