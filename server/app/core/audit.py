"""Compatibility shim for retired database audit events.

Operational actions are now captured by the per-session plaintext logs.
"""


def create_audit_log(db, **event):
    return None
