"""A password, key or token is hidden the one way, or the build is refused."""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.testing.secret_conformance import (
    column_faults_in,
    secret_faults,
    setting_faults_in,
)

ROOT = Path(__file__).resolve().parents[2]


def test_every_stored_secret_goes_by_the_standard() -> None:
    roots = [*sorted(ROOT.glob("packages/*/src")), ROOT / "app"]
    assert len(roots) > 1
    assert secret_faults(roots) == []


def test_the_check_turns_red_on_a_readable_secret() -> None:
    model = (
        "class Box(Base):\n"
        "    api_key: Mapped[str] = mapped_column(String(80))\n"
        "    hook: Mapped[str] = mapped_column('webhook_secret', Text)\n"
        "    spare = sa.Column('smtp_password', sa.Text())\n"
        "    psk: Mapped[str] = text('Key')\n"
    )
    assert len(column_faults_in(model, "made-up.py")) == 4
    spec = 'SettingSpec(domain=d, key="relay_password", value_type=T.string)\n'
    assert len(setting_faults_in(spec, "made-up.py")) == 1


def test_the_check_accepts_what_cannot_hold_one() -> None:
    model = (
        "class Box(Base):\n"
        "    token_hash: Mapped[str] = mapped_column(String(64))\n"
        "    token_expires_at: Mapped[datetime] = mapped_column(DateTime())\n"
        "    lease_token: Mapped[UUID | None] = mapped_column(Uuid())\n"
        "    sealed_value: Mapped[str] = mapped_column(Text)\n"
        "    api_key_secret_sealed: Mapped[Any] = mapped_column(Secret())\n"
    )
    assert column_faults_in(model, "made-up.py") == []
    spec = 'SettingSpec(domain=d, key="relay_password", is_secret=True)\n'
    assert setting_faults_in(spec, "made-up.py") == []
