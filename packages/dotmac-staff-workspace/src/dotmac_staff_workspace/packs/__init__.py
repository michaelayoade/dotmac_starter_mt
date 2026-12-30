"""The rights pack Starter brings; an app may read one of its own instead."""

from __future__ import annotations

from importlib import resources

from dotmac_kernel.role_pack import RolePack, read_pack


def standard_pack() -> RolePack:
    return read_pack(
        resources.files(__name__).joinpath("standard.toml").read_text("utf-8")
    )
