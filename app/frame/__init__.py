"""What every application of Starter's modules shares: how a list of modules
becomes one application (``composition``), its version folders (``migrations``),
its three programs (``web``, ``jobs``, ``relay``, behind ``start``) and what its
image says of it (``description``).

An application is a folder of its own (``app/erp``) with

- ``application.py``: its name, its list and its labels; nothing else is chosen;
- ``assembly.py`` and ``main.py``, one line each: servers and checks load them;
- ``alembic.ini``, made: ``python -m app.frame.migrations app.erp``.
"""
