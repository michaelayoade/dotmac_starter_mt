"""Deploying one app on one server: prepare, deploy, go back, try again, restore.

No authorization, no provenance, no lease: the server's own files say which
environments exist and which build signature is accepted, and everything else
about a release is read from inside its signed image.
"""
