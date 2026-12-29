"""The self-composed reference app: every non-vendor module together.

For tests only and never published. No business code lives here. Importing it
registers every module's tables on the shared metadata, so tests run it in a
subprocess (``python -m tests.reference_app``) and never import it directly.
"""
