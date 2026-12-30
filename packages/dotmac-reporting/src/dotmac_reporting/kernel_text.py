"""The Kernel's cell rule, asked for in a way an older Kernel cannot answer.

The version number is the same before and after the rule changed, so a floor
cannot tell them apart. The older rule writes a negative amount as text.
"""

try:
    from dotmac_kernel.list_export import is_plain_number, safe_cell
except ImportError as exc:
    raise ImportError(
        "dotmac-reporting needs a newer dotmac-kernel build: "
        "dotmac_kernel.list_export has no is_plain_number. An older build with "
        "the same version number would write negative amounts as text."
    ) from exc

try:
    import dotmac_kernel.tabular  # noqa: F401
except ImportError as exc:
    raise ImportError(
        "dotmac-reporting needs a newer dotmac-kernel build: it has no "
        "dotmac_kernel.tabular, the CSV and Excel writer."
    ) from exc

__all__ = ["is_plain_number", "safe_cell"]
