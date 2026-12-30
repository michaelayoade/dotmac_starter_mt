"""An example control plane: the reference assembly plus the modules only the
vendor's control plane may load. It is not a product and is never released.

It stands outside ``app`` on purpose: the import contract "The assembly must not
install vendor-only modules" holds everything under ``app``::

    alembic -c example_control/alembic.ini upgrade heads
    python -m example_control.start uvicorn example_control.main:app
"""
