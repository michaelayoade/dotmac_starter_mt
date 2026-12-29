"""Root of every test run: import this tree, not another checkout."""

import os

from tests.tree_paths import use_this_tree

use_this_tree()
# no git a test starts fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"
