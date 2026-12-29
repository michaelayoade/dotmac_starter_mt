"""A bank file line's number may not be empty, so a test copy gets a fixed word
in its place (`detach-copy`). Never done to a live database."""

from __future__ import annotations

from dotmac_kernel.app_keys import register_copy_eraser

register_copy_eraser("mod_banking.bank_file_lines", "account_secret_sealed")
