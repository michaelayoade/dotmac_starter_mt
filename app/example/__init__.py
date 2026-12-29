"""An example company with every module that can be loaded, so that a person
building a module sees its pages. It is not a product and is never released.

The reference assembly (``app.assembly``) stays small: what it must not compose
is held by checks. This one composes all the rest beside it::

    alembic -c app/example/alembic.ini upgrade heads
    python -m app.example.start uvicorn app.example.main:app
"""
